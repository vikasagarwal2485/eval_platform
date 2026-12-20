"""Background worker that turns pending turn evaluations into judgements (design D7, spec `live-evaluation`).

One tick: sweep abandoned turns, apply the backlog cap, then - only when no benchmark run is measuring - evaluate
whatever has cleared its quiet period, one evaluator call at a time, grouped by evaluator so each is loaded once.
Every judgement is committed as it completes; aggregates are rebuilt in a `finally` so a crash or cancellation
mid-tick keeps whatever was already judged (mirrors `judge_run` for benchmark runs).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from sqlalchemy.orm import Session, sessionmaker

from app import repo
from app.core.eval_context import build_judge_call
from app.core.eval_resolution import resolve_evaluators
from app.core.model_discovery import ModelDiscovery
from app.core.scoring.judge import run_judge
from app.models import AgentTurn
from app.ollama.client import OllamaUnreachable
from app.providers.backend import ModelRouter
from app.providers.errors import ModelBackendError
from app.providers.refs import is_cloud_ref

log = logging.getLogger(__name__)

IsMeasuring = Callable[[], bool]


@dataclass
class TickStats:
    evaluated: int = 0
    skipped: int = 0
    backlog_skipped: int = 0
    abandoned: int = 0
    deferred_measuring: bool = False


@dataclass
class _Task:
    evaluation_id: int
    turn_id: int
    judge_model: str
    classification: str | None = None  # the turn's level its evaluators were checked against (ledger record)


GATEWAY_NOT_CONFIGURED = "gateway_not_configured"


class EvaluationWorker:
    def __init__(
        self,
        session_factory: sessionmaker[Session],
        router: ModelRouter,
        discovery: ModelDiscovery,
        *,
        is_measuring: IsMeasuring = lambda: False,
        tick_interval_s: float = 2.0,
        batch_limit: int = 50,
        backlog_cap: int = 500,
        on_event: Callable[[int, str, dict], Awaitable[None]] | None = None,
        settings=None,
        gateway_transport=None,
    ):
        # route-live-evaluation-through-gateway: judge calls go only through the gateway (`settings` names it and
        # holds EVAL_SECRET_KEY); `router` is kept for evaluator resolution and unloading a local model, which are
        # model-server management, not model calls. `gateway_transport` is a test seam.
        self.settings = settings
        self.gateway_transport = gateway_transport
        self.sf = session_factory
        self.router = router
        self.discovery = discovery
        self.is_measuring = is_measuring
        self.tick_interval_s = tick_interval_s
        self.batch_limit = batch_limit
        self.backlog_cap = backlog_cap
        self.on_event = on_event
        self._task: asyncio.Task | None = None
        self._pending_events: list[tuple[int, str, dict]] = []
        self._stop = asyncio.Event()

    # ------------------------------------------------------------------ lifecycle
    async def start(self) -> None:
        with self.sf() as session:
            repo.reset_running_evaluations(session)  # an evaluation interrupted mid-run retries, not stuck
            session.commit()
        self._stop.clear()
        self._task = asyncio.create_task(self._loop(), name="eval-worker")

    async def stop(self) -> None:
        self._stop.set()
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass

    async def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception:  # never let one bad tick kill the worker
                log.exception("evaluation tick failed")
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self.tick_interval_s)
            except TimeoutError:
                pass

    # ------------------------------------------------------------------ one tick (public: tests call it directly)
    async def tick(self) -> TickStats:
        stats = TickStats()
        self._pending_events: list[tuple[int, str, dict]] = []
        with self.sf() as session:
            stats.abandoned = len(repo.sweep_abandoned_turns(session))
            session.commit()

        if self.is_measuring():
            stats.deferred_measuring = True
            return stats

        with self.sf() as session:
            stats.backlog_skipped = repo.apply_evaluation_backlog_cap(session, cap=self.backlog_cap)
            session.commit()
            ready = repo.list_ready_pending_evaluations(session, limit=self.batch_limit)
            if not ready:
                return stats
            if self._skip_without_gateway(session, ready, stats):
                session.commit()
            else:
                installed, digests, thinking = await self._model_facts()
                tasks, touched_ids, order = self._plan(session, ready, stats, installed=installed, digests=digests)
                await self._run_tasks(session, order, tasks, thinking, stats)
                self._finalize(session, touched_ids)
                session.commit()
        if self.on_event:
            for agent_id, type_, data in self._pending_events:
                await self.on_event(agent_id, type_, data)
        return stats

    def _skip_without_gateway(self, session, ready, stats) -> bool:
        """No gateway, admin credential or secret key: every ready evaluation is skipped with
        `gateway_not_configured` - never judged directly (design.md D6). Returns whether it skipped."""
        from app.control.evaluator import EvaluatorUnavailable, _require_config

        try:
            if self.settings is None:
                raise EvaluatorUnavailable("live evaluation judges only through the gateway; no settings given")
            _require_config(self.settings)
            return False
        except EvaluatorUnavailable as exc:
            log.warning("live evaluation skipped: %s", exc)
        for ev in ready:
            repo.set_evaluation_status(session, ev.id, "skipped", skip_reason=GATEWAY_NOT_CONFIGURED)
            stats.skipped += 1
            self._pending_events.append(
                (ev.turn.agent_id, "evaluation_finished", {"turn_id": ev.turn.id, "status": "skipped"}))
        return True

    async def _model_facts(self) -> tuple[set[str], dict[str, str], dict[str, bool]]:
        try:
            infos = await self.discovery.list_models()
        except Exception:  # Ollama unreachable: local evaluators become unavailable this tick, not fatal
            infos = []
        return ({m.name for m in infos}, {m.name: m.digest for m in infos}, {m.name: m.thinking for m in infos})

    def _plan(self, session, ready, stats, *, installed, digests):
        tasks: list[_Task] = []
        touched_ids: list[int] = []
        order: list[str] = []
        local_providers = repo.ollama_provider_names(session)
        for ev in ready:
            turn = ev.turn
            repo.set_evaluation_status(session, ev.id, "running")
            evaluators, level = self._allowed_evaluators(session, ev, turn)
            if not evaluators:
                repo.set_evaluation_status(session, ev.id, "skipped", skip_reason="provider_not_allowed")
                stats.skipped += 1
                self._pending_events.append(
                    (turn.agent_id, "evaluation_finished", {"turn_id": turn.id, "status": "skipped"})
                )
                continue
            resolved = resolve_evaluators(
                self.router,
                evaluators,
                self._turn_models(session, turn),
                models_unknown=turn.models_unknown,
                digest_of=digests.get,
                installed_local=installed,
                local_providers=local_providers,
            )
            if resolved.skip_reason:
                repo.set_evaluation_status(session, ev.id, "skipped", skip_reason=resolved.skip_reason)
                stats.skipped += 1
                self._pending_events.append(
                    (turn.agent_id, "evaluation_finished", {"turn_id": turn.id, "status": "skipped"})
                )
                continue
            touched_ids.append(ev.id)
            for name in resolved.available:
                tasks.append(_Task(ev.id, turn.id, name, level))
                if name not in order:
                    order.append(name)
        session.commit()
        return tasks, touched_ids, order

    @staticmethod
    def _turn_models(session, turn) -> list[str]:
        """The models that produced a turn, for the rule that an evaluator never judges a turn its own model helped
        produce. Normally what the turn reported. An external router's turn reports none of its own: the platform
        routes it (`POST /api/control/v1/route`) and the agent it hands off to answers in a turn of its own. For such
        a turn this is every model the control plane recorded for it (the classifier and any routing model) plus the
        declared models of each agent the route handed off to - so the turn can be evaluated, by an evaluator that is
        none of them. A turn with nothing recorded anywhere still counts as `agent_model_unknown`."""
        if turn.models or turn.models_unknown or (getattr(turn.agent, "runtime", None) or "external") == "hosted":
            return list(turn.models or [])
        from sqlalchemy import select

        from app.models import ControlDecision

        rows = session.scalars(select(ControlDecision).where(
            ControlDecision.agent_id == turn.agent_id, ControlDecision.turn_external_id == turn.external_id,
            ControlDecision.runtime != "evaluation")).all()
        models: list[str] = []
        for row in rows:
            if row.kind == "model" and row.model:
                models.append(row.model)
            elif row.kind == "route":
                for policy in row.policies or []:
                    target = ((policy or {}).get("decision") or {}).get("target_agent")
                    agent = repo.get_agent_by_name(session, target) if target else None
                    if agent is not None:
                        models += repo._declared_model_refs(agent.declared_models or {})
        return list(dict.fromkeys(models))

    def _allowed_evaluators(self, session, ev, turn) -> tuple[list[str], str]:
        """add-classification-aware-model-routing (design.md D7), extended to external agents by
        add-shared-control-plane (D9): a turn's evaluators, minus those on a provider the org baseline does not allow
        for that turn's data classification - each recorded as a `skipped` judgement with the reason
        `provider_not_allowed`, never sent the turn.

        The turn's level: for a hosted turn, its run's classification (else the active spec's); for an external
        turn, the strictest classification the control plane recorded for its calls (else the agent's own)."""
        from sqlalchemy import select

        from app.control.classification import strictest, tags_allowed
        from app.harness.org_policy import current_baseline
        from app.harness.validate import provider_tags
        from app.models import AgentSpecRevision, ControlDecision, HarnessRun

        agent = turn.agent
        if (getattr(agent, "runtime", None) or "external") == "hosted":
            run = session.scalar(select(HarnessRun).where(HarnessRun.agent_id == agent.id,
                                                          HarnessRun.turn_external_id == turn.external_id))
            level = run.data_classification if run is not None else None
            if level is None:
                rev = session.scalar(select(AgentSpecRevision).where(AgentSpecRevision.agent_id == agent.id,
                                                                     AgentSpecRevision.status == "active"))
                level = (((rev.spec or {}).get("governance") or {}).get("data_classification", "internal")
                         if rev else "internal")
        else:
            recorded = session.scalars(select(ControlDecision.classification).where(
                ControlDecision.agent_id == agent.id, ControlDecision.turn_external_id == turn.external_id,
                ControlDecision.runtime != "evaluation")).all()
            level = strictest(*recorded) if any(recorded) else (agent.data_classification or "internal")
        org = current_baseline(session)
        allowed = []
        for ref in ev.evaluators:
            if tags_allowed(org, level, provider_tags(session, ref)[0]):
                allowed.append(ref)
            else:
                repo.add_turn_judgement(session, ev.id, judge_model=ref, value=None, outcome="skipped",
                                        detail={"reason": "provider_not_allowed", "classification": level})
        return allowed, level

    async def _run_tasks(
        self, session: Session, order: list[str], tasks: list[_Task], thinking: dict, stats: TickStats
    ):
        by_model: dict[str, list[_Task]] = {}
        for t in tasks:
            by_model.setdefault(t.judge_model, []).append(t)

        from app.control.evaluator import EvaluatorUnavailable, prepare
        from app.core.scoring.gateway_judge import GatewayJudgeClient

        client: GatewayJudgeClient | None = None
        client_key: str | None = None
        previous: str | None = None
        try:
            for name in order:
                if self._stop.is_set():
                    break
                try:
                    group, key = prepare(session, self.settings, name)  # its evaluator group, and the platform key
                    session.commit()
                except EvaluatorUnavailable as exc:
                    log.warning("evaluator %s cannot judge through the gateway: %s", name, exc)
                    for t in by_model.get(name, []):
                        repo.add_turn_judgement(session, t.evaluation_id, judge_model=name, value=None,
                                                outcome="error", detail={"error": str(exc),
                                                                         "reason": GATEWAY_NOT_CONFIGURED})
                    session.commit()
                    continue
                if client is None or key != client_key:
                    if client is not None:
                        await client.aclose()
                    redactor = getattr(self.router, "redactor", None)
                    client, client_key = GatewayJudgeClient(
                        self.settings.gateway_url, key, transport=self.gateway_transport,
                        redact=redactor.redact if redactor is not None else None), key
                if previous is not None:
                    await self._unload_quietly(previous)
                previous = name
                think = None if is_cloud_ref(name) else (False if thinking.get(name) else None)
                for t in by_model.get(name, []):
                    if self._stop.is_set():
                        break
                    try:
                        await self._run_one(session, t, name, think, client, group)
                    except OllamaUnreachable as exc:
                        log.warning("evaluator %s unreachable through the gateway, pausing until next tick: %s",
                                    name, exc)
                        return
                    stats.evaluated += 1
        finally:
            if client is not None:
                await client.aclose()

    async def _run_one(self, session: Session, t: _Task, judge_model: str, think: bool | None, client,
                       group: str) -> None:
        ev = repo.get_evaluation(session, t.evaluation_id)
        turn: AgentTurn = repo.get_turn(session, t.turn_id)
        agent = turn.agent
        context_turns = int((agent.eval_config or {}).get("context_turns", 4))
        prior = repo.list_prior_turns(session, turn, limit=context_turns)
        if ev.target == "handoff":  # add-human-handoff-ledger: the `handoff_v1` judge, on a redacted view
            from app.core import handoff_eval

            if ev.status != "running":
                return  # already skipped by an earlier evaluator's task this tick
            try:
                call = handoff_eval.build_call(session, turn, prior, context_turns=context_turns)
            except handoff_eval.Unjudgeable as exc:
                log.warning("hand-off of turn %s not judged: %s", turn.id, exc)
                repo.set_evaluation_status(session, ev.id, "skipped", skip_reason="pii_detection_failed")
                session.commit()
                return
        else:
            call = build_judge_call(turn, prior, ev.rubric, context_turns=context_turns)
        judge = client.bind(group, turn_id=turn.external_id, session_id=turn.session.external_id)
        score, metrics = await run_judge(judge, judge_model, call, think=think)
        score.detail["judge_metrics"] = metrics
        self._record(session, t, turn, judge_model, group, judge.last, score.outcome)
        repo.add_turn_judgement(
            session,
            t.evaluation_id,
            judge_model=judge_model,
            value=score.value,
            outcome=score.outcome,
            detail=score.detail,
        )
        session.commit()
        if self.on_event:
            await self.on_event(
                turn.agent_id,
                "evaluation_progress",
                {"turn_id": turn.id, "evaluation_id": ev.id, "judge_model": judge_model},
            )

    def _record(self, session: Session, t: _Task, turn, ref: str, group: str, last: dict, outcome: str) -> None:
        """One `runtime: evaluation` ledger row per judge call (design.md D5): the judged agent and turn, the evaluator
        model, the turn's classification. Never the turn's text."""
        from app.models import ControlDecision
        from app.providers.refs import is_cloud_ref as _cloud
        from app.providers.refs import parse_ref

        tokens = sum(v for v in (last.get("prompt_tokens"), last.get("completion_tokens")) if v) or None
        session.add(ControlDecision(
            agent_id=turn.agent_id, runtime="evaluation", kind="model", turn_external_id=turn.external_id,
            session_external_id=turn.session.external_id, group=group, model=last.get("model") or ref,
            provider=parse_ref(ref).provider if _cloud(ref) else "local", decision="allow", mode="platform",
            code=None if outcome == "judged" else outcome, reason="", classification=t.classification,
            reasons={"evaluator": ref}, policies=[], tokens=tokens))
        session.flush()

    def _finalize(self, session: Session, touched_ids: list[int]) -> None:
        """Rebuilds the aggregate for every evaluation that got at least one judgement this tick; an evaluation
        that made no progress at all (e.g. an unreachable evaluator on its very first task) goes back to pending
        so the next tick retries it, rather than being stranded as `running` (design D7)."""
        for eid in touched_ids:
            ev = repo.get_evaluation(session, eid)
            if ev.status != "running":
                continue
            if repo.list_turn_judgements(session, eid):
                ev = repo.rebuild_evaluation_aggregate(session, eid)
                if ev.target == "handoff":
                    # its own event, so a listener updating the turn's answer badge never takes this score
                    self._pending_events.append((ev.turn.agent_id, "handoff_evaluation_finished",
                                                 {"turn_id": ev.turn_id, "status": ev.status, "value": ev.value}))
                    continue
                self._pending_events.append(
                    (
                        ev.turn.agent_id,
                        "evaluation_finished",
                        {"turn_id": ev.turn_id, "status": ev.status, "value": ev.value},
                    )
                )
                # add-human-handoff-ledger: the turn's hand-off is judged after its answer, in the same queue
                from app.core import handoff_eval

                handoff_eval.maybe_queue(session, ev)
            else:
                repo.set_evaluation_status(session, eid, "pending")

    async def _unload_quietly(self, name: str) -> None:
        try:
            await self.router.unload(name)
        except ModelBackendError as exc:
            log.warning("could not unload evaluator %s: %s", name, exc)
