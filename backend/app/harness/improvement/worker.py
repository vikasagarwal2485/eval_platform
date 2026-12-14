"""The improvement loop's background worker (design.md D3, D4): every tick it labels and compares each enabled
router's new live routed runs with the router's labeller - one of its evaluators, asked through the gateway like the
evaluation worker's judges - and produces the reports that are due. Started in the app lifespan, like
`EvaluationWorker`; one router's failure is logged and never stops the others or the worker."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.eligibility import same_model
from app.harness.catalog.model import TaskCatalog
from app.harness.catalog.store import CatalogNotFound, current
from app.harness.improvement import compare, health
from app.harness.improvement import label as label_mod
from app.harness.improvement.router import router_models
from app.models import Agent, HarnessImprovementConfig, utcnow

# (session, agent, cfg, catalog) -> (the router's labeller this tick or None, a closer for what it opened)
LabellerFactory = Callable[[Session, Agent, HarnessImprovementConfig, TaskCatalog],
                           Awaitable[tuple["compare.Labeller | None", Callable[[], Awaitable[None]]]]]


async def _nothing() -> None:
    return None

log = logging.getLogger(__name__)


@dataclass
class TickStats:
    routers: int = 0
    runs: int = 0
    labelled: int = 0
    reports: int = 0
    errors: dict[int, str] = field(default_factory=dict)


class ImprovementWorker:
    def __init__(self, session_factory, *, settings=None, tick_interval_s: float = 300.0,
                 clock: Callable[[], datetime] = utcnow, gateway_transport: httpx.AsyncBaseTransport | None = None,
                 redact: Callable[[str], str] | None = None, labeller_factory: LabellerFactory | None = None):
        self.sf = session_factory
        self.settings = settings
        self.tick_interval_s = tick_interval_s
        self.clock = clock
        self.gateway_transport = gateway_transport
        self.redact = redact
        self.labeller_factory = labeller_factory or self.gateway_labeller
        self._task: asyncio.Task | None = None
        self._stop = asyncio.Event()

    async def start(self) -> None:
        self._stop.clear()
        self._task = asyncio.create_task(self._loop(), name="improvement-worker")

    async def stop(self) -> None:
        self._stop.set()
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass

    async def _loop(self) -> None:
        # the first tick waits one interval: nothing is urgent at start-up, and the app's start is kept light
        while not self._stop.is_set():
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self.tick_interval_s)
                return  # stopped
            except TimeoutError:
                pass
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception:  # never let one bad tick kill the worker
                log.exception("improvement tick failed")

    async def gateway_labeller(self, session: Session, agent: Agent, cfg: HarnessImprovementConfig,
                               cat: TaskCatalog):
        """The router's labeller through the gateway (design.md D3, D13): None when the loop's labeller is no longer
        one of the router's evaluators. Raises `LabellerUnreachable` when the platform cannot use the gateway."""
        from app.control.classification import tags_allowed
        from app.control.evaluator import EvaluatorUnavailable, prepare
        from app.core.scoring.gateway_judge import GatewayJudgeClient
        from app.harness.org_policy import current_baseline
        from app.harness.validate import provider_tags
        from app.repo import ollama_provider_names

        evaluators = list((agent.eval_config or {}).get("evaluators") or [])
        local = ollama_provider_names(session)
        # the evaluator as configured (e.g. `@ollama-main/gemma4:e4b` for a labeller recorded as `gemma4:e4b`), so the
        # labeller uses the same gateway group and provider tags as live judging
        ref = next((e for e in evaluators if cfg.labeller and same_model(cfg.labeller, e, local_providers=local)), None)
        if ref is None:
            return None, _nothing
        try:
            group, key = prepare(session, self.settings, ref)
            session.commit()
        except EvaluatorUnavailable as exc:
            raise label_mod.LabellerUnreachable(str(exc)) from None
        client = GatewayJudgeClient(self.settings.gateway_url, key, timeout_s=120.0,
                                    transport=self.gateway_transport, redact=self.redact)
        ask = label_mod.gateway_ask(client.bind(group))
        org, tags = current_baseline(session), provider_tags(session, ref)[0]

        async def do_label(text: str) -> label_mod.Label:
            return await label_mod.label(ask, cat, text, ref)

        labeller = compare.Labeller(model=ref, allowed=lambda level: tags_allowed(org, level, tags), label=do_label)
        return labeller, client.aclose

    async def tick(self) -> TickStats:
        """One pass over every enabled router (public: tests call it directly)."""
        stats = TickStats()
        now = self.clock()
        with self.sf() as session:
            ids = list(session.scalars(select(HarnessImprovementConfig.agent_id)
                                       .where(HarnessImprovementConfig.enabled.is_(True))))
        for agent_id in ids:
            stats.routers += 1
            try:
                with self.sf() as session:
                    cfg = session.get(HarnessImprovementConfig, agent_id)
                    agent = session.get(Agent, agent_id)
                    if cfg is None or agent is None or not cfg.enabled:
                        continue
                    models = router_models(session, agent)
                    cat = current(session, models.spec.driver.rules.catalog)[0] if models is not None else None
                    if cat is not None:
                        try:
                            labeller, close = await self.labeller_factory(session, agent, cfg, cat)
                        except label_mod.LabellerUnreachable as exc:
                            log.warning("improvement loop of agent %s waits for its labeller: %s", agent_id, exc)
                            stats.errors[agent_id] = str(exc)
                            labeller, close = None, None
                        if close is not None:
                            try:
                                out = await compare.collect(session, cfg, labeller)
                            finally:
                                await close()
                            stats.runs += out.runs
                            stats.labelled += out.labelled
                            if out.stopped:
                                log.warning("improvement loop of agent %s stopped: %s", agent_id, out.stopped)
                                stats.errors[agent_id] = out.stopped
                    if cat is not None and health.due(cfg, now):
                        health.produce(session, cfg, cat, trigger="schedule", actor="improvement-worker", now=now)
                        stats.reports += 1
                    session.commit()
            except (CatalogNotFound, Exception) as exc:  # noqa: BLE001 - one router never stops the others
                log.exception("improvement loop failed for agent %s", agent_id)
                stats.errors[agent_id] = str(exc)
        return stats
