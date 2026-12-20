"""The hosted runtime: `HarnessRuntime.invoke()` (spec `agent-harness-runtime`; design.md D1, D10, D14, D16).

One instance lives on `app.state.harness`. `invoke` resolves the revision to run (the active one, or the staged one
in test mode), rejects what must not run with a distinct code (paused, not hosted, no revision, no gateway, no
scoped key, session busy, concurrency limit), opens a run-ledger row, applies the `input` policies, records
`turn.start`, runs the driver under the wall-clock budget with cancellation, applies the `output` policies, records
`turn.end` and closes the ledger row. Live turns are recorded through the shared ingest function, so they are
sampled, evaluated, streamed and monitored exactly like an external agent's; test and gate runs never create
`agent_turn` rows and live only in the ledger.

Hand-offs are in-process child invocations of the target hosted agent (under its own identity, revision, scoped key,
policies and budgets, in a new session) linked to the parent run.

Everything here is written against `RunContext` plus this one entry point, so the runtime can later move behind a
queue into a worker process without touching drivers, specs or the API (design.md D1).
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import repo
from app.config import Settings
from app.core import tracing
from app.core.events import EventHub, agent_channel
from app.core.gateway_sync import (
    agent_slug,
    candidate_fallback_group_name,
    candidate_group_name,
    custom_kind_endpoint,
    fallback_group_name,
    model_group_name,
    staged_candidate_models,
)
from app.core.ingest_apply import apply_ingest_events
from app.harness import connectors as connector_mod
from app.harness import telemetry as T
from app.harness.budgets import BudgetExceeded, BudgetMeter, effective_limits
from app.harness.context import DriverError, HandoffFailed, HandoffResult, RunContext, SlotRoute
from app.harness.drivers import DRIVERS
from app.harness.history import compose_system_prompt, prior_exchanges
from app.harness.model_client import GatewayError, GatewayModelClient
from app.harness.policies import Decision, PolicyDenied, PolicyEngine
from app.harness.policies.builtin import SchemaTarget
from app.harness.recorder import TurnRecorder
from app.harness.spec import TIERS, AgentSpec, RouterDriver, tier_key
from app.harness.tiering.difficulty import estimate_difficulty
from app.harness.tiering.selection import HISTORY_WINDOW, effective_ceiling
from app.models import Agent, AgentSpecRevision, ControlDecision, HarnessRun, utcnow
from app.schemas import declared_model_fallback_ref, declared_model_ref

log = logging.getLogger(__name__)

REJECT_HTTP_STATUS = {
    "not_found": 404,
    "agent_paused": 403,
    "session_busy": 409,
    "no_active_revision": 409,
    "no_staged_revision": 409,
    "not_hosted": 422,
    "concurrency_limit": 429,
    "gateway_not_configured": 503,
    "no_scoped_key": 503,
    "forced_tier_live": 422,
    "invalid_tier": 422,
    "instructions_live": 422,
    "unknown_skill": 422,
}


class InvokeRejected(Exception):
    """The invocation never started a turn (nothing was called or recorded)."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = REJECT_HTTP_STATUS[code]


@dataclass
class InvokeResult:
    status: str  # ok | error | denied | budget_exceeded | timeout
    output: str
    error: str | None
    run_id: str
    turn_id: int | None
    turn_external_id: str
    session_id: str
    revision: int
    spec_hash: str
    traffic: str
    usage: dict = field(default_factory=dict)
    decisions: list = field(default_factory=list)
    child_run_ids: list[str] = field(default_factory=list)
    # add-tiered-model-routing: the difficulty this run measured - a router's emitted signal, or an estimator's
    # score - as {"difficulty", "source"}; read by tier sweeps (design.md D7). Not part of the API response.
    difficulty_signal: dict | None = None
    # every model that wrote this run's answer, its hand-off targets' included (the turn's `models`). Not part of the
    # API response.
    models: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "output": self.output,
            "error": self.error,
            "run_id": self.run_id,
            "turn_id": self.turn_id,
            "turn_external_id": self.turn_external_id,
            "session_id": self.session_id,
            "revision": self.revision,
            "spec_hash": self.spec_hash,
            "traffic": self.traffic,
            "usage": self.usage,
            "decisions": self.decisions,
            "child_run_ids": self.child_run_ids,
        }


@dataclass
class _Plan:
    """Everything a run needs, detached from the DB session that loaded it."""

    agent_id: int
    agent_name: str
    agent_kind: str
    key_ciphertext: bytes
    revision_id: int
    revision_number: int
    spec_hash: str
    spec: AgentSpec
    org: Any
    limits: dict
    routes: dict[str, SlotRoute]
    classifier_endpoints: dict[str, dict]
    connectors: dict[str, connector_mod.ConnectorTarget]
    skill_instructions: list[str]
    missing_skills: list[str]
    handoff_targets: dict[str, tuple[int, str]]
    ceiling: float | None = None
    tier_history: dict[str, list[dict]] = field(default_factory=dict)
    catalog: Any = None
    catalog_meta: dict | None = None
    provider_tags: dict[str, set] = field(default_factory=dict)
    baseline_version: int | None = None
    instructions_override: bool = False


def slot_routes(session: Session, agent_name: str, spec: AgentSpec, *, candidate_slots: set[str]) -> tuple[dict, dict]:
    slug = agent_slug(agent_name)
    routes: dict[str, SlotRoute] = {}
    endpoints: dict[str, dict] = {}
    # Keyed by `declared_models` key: an untiered slot as itself, each tier as `<slot>__<tier>` (design.md D2, D4).
    for _path, slot, entry in spec.model_entries():
        ref = declared_model_ref(entry)
        endpoint = custom_kind_endpoint(session, ref)
        if endpoint is not None:
            endpoints[slot] = endpoint
            continue
        has_fallback = declared_model_fallback_ref(entry) is not None
        if slot in candidate_slots:
            group = candidate_group_name(slug, slot)
            fallback = candidate_fallback_group_name(slug, slot) if has_fallback else None
        else:
            group = model_group_name(slug, slot)
            fallback = fallback_group_name(slug, slot) if has_fallback else None
        routes[slot] = SlotRoute(group, fallback)
    return routes, endpoints


def tier_history(session: Session, agent_id: int, *, window: int = HISTORY_WINDOW) -> dict[str, list[dict]]:
    """The agent's most recent recorded tiered calls per `<slot>__<tier>` (newest first, at most `window` runs),
    which the cost-ceiling estimate prices from once there are enough of them (design.md D5)."""
    rows = session.scalars(
        select(HarnessRun.tier_choices)
        .where(HarnessRun.agent_id == agent_id, HarnessRun.tier_choices.is_not(None))
        .order_by(HarnessRun.started_at.desc())
        .limit(window)
    )
    out: dict[str, list[dict]] = {}
    for choices in rows:
        for c in choices or []:
            out.setdefault(tier_key(c["slot"], c["used"]), []).append(c)
    return out


def _provider_tags(session: Session, spec: AgentSpec) -> dict[str, set]:
    """add-classification-aware-model-routing (design.md D2): the provider tags of every declared key, and of each
    key's gateway fallback under `<key>#fallback`, for per-call allowance checks."""
    from app.harness.validate import provider_tags

    out: dict[str, set] = {}
    for _path, key, entry in spec.model_entries():
        out[key] = provider_tags(session, declared_model_ref(entry))[0]
        fb = declared_model_fallback_ref(entry)
        if fb is not None:
            out[f"{key}#fallback"] = provider_tags(session, fb)[0]
    return out


def _pipeline_uses_history(spec) -> bool:
    """add-human-handoff-ledger: whether a pipeline `llm` step's prompt reads `{history}`."""
    from app.harness import templating
    from app.harness.spec import LlmStep, PipelineDriver

    driver = spec.driver
    return isinstance(driver, PipelineDriver) and any(
        isinstance(step, LlmStep) and templating.uses_history(step.prompt) for step in driver.steps)


def active_revision(session: Session, agent_id: int) -> AgentSpecRevision | None:
    return session.scalar(
        select(AgentSpecRevision).where(AgentSpecRevision.agent_id == agent_id, AgentSpecRevision.status == "active")
    )


def staged_revision(session: Session, agent_id: int) -> AgentSpecRevision | None:
    return session.scalar(
        select(AgentSpecRevision).where(AgentSpecRevision.agent_id == agent_id, AgentSpecRevision.status == "staged")
    )


class HarnessRuntime:
    def __init__(
        self,
        session_factory,
        hub: EventHub,
        settings: Settings,
        *,
        gateway_transport: httpx.AsyncBaseTransport | None = None,
        classifier_transport: httpx.AsyncBaseTransport | None = None,
        tracer_provider=None,
        is_measuring=None,
    ):
        self.sf = session_factory
        self.hub = hub
        self.settings = settings
        self.gateway_transport = gateway_transport
        self.classifier_transport = classifier_transport
        self._tracer_override = tracer_provider
        self.is_measuring = is_measuring or (lambda: False)
        self._busy_sessions: set[tuple[int, str]] = set()
        self._agent_inflight: dict[int, int] = {}
        self._global_inflight = 0
        self.background: set[asyncio.Task] = set()
        self._loop: asyncio.AbstractEventLoop | None = None
        # Observers of every recorded turn event, as (agent_id, traffic, event) - the parity suite's capture seam.
        self.event_listeners: list = []

    # ---------------------------------------------------------------- helpers
    def tracer_provider(self):
        return self._tracer_override if self._tracer_override is not None else tracing._provider

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        """Called at app startup: background work (evaluation gates) requested from a sync endpoint - which runs in
        a worker thread with no event loop of its own - is scheduled onto this loop."""
        self._loop = loop

    def _track(self, coro) -> asyncio.Task:
        task = asyncio.get_running_loop().create_task(coro)
        self.background.add(task)
        task.add_done_callback(self.background.discard)
        return task

    def spawn(self, coro) -> None:
        """Runs `coro` in the background on the app's event loop, from either async or worker-thread code."""
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            loop = getattr(self, "_loop", None)
            if loop is None:
                coro.close()
                raise RuntimeError("the harness runtime is not started (no event loop bound)") from None
            loop.call_soon_threadsafe(self._track, coro)
            return
        self._track(coro)

    async def aclose(self) -> None:
        for task in list(self.background):
            task.cancel()
        if self.background:
            await asyncio.gather(*self.background, return_exceptions=True)

    def _plan(self, agent_id: int, *, mode: str, instructions: dict | None = None) -> _Plan:
        with self.sf() as session:
            agent = session.get(Agent, agent_id)
            if agent is None:
                raise InvokeRejected("not_found", f"agent {agent_id} not found")
            if (agent.runtime or "external") != "hosted":
                raise InvokeRejected(
                    "not_hosted", f"'{agent.name}' is an external agent; only hosted agents run on the platform"
                )
            from app.control.service import INACTIVE_CODE, inactive_reason

            if (reason := inactive_reason(agent)) is not None:
                raise InvokeRejected(INACTIVE_CODE, reason)
            active = active_revision(session, agent.id)
            if mode == "test":
                rev = staged_revision(session, agent.id)
                if rev is None:
                    raise InvokeRejected("no_staged_revision", f"agent '{agent.name}' has no staged revision to test")
                candidate_slots = set(staged_candidate_models(session, agent))
            else:
                rev = active
                if rev is None:
                    raise InvokeRejected("no_active_revision", f"agent '{agent.name}' has no active revision")
                candidate_slots = set()
            if not self.settings.gateway_url:
                raise InvokeRejected("gateway_not_configured", "no gateway is configured (EVAL_GATEWAY_URL is unset)")
            if not self.settings.playground_secret_key or agent.playground_gateway_key_enc is None:
                raise InvokeRejected(
                    "no_scoped_key",
                    f"agent '{agent.name}' has no usable scoped gateway key (is EVAL_SECRET_KEY set and was a key "
                    "minted?) - rotate its credentials once the gateway is reachable",
                )
            spec = AgentSpec.model_validate(rev.spec)
            if instructions is not None:
                # a Test console try-out of another system prompt / skills on this revision (never live traffic)
                spec = spec.model_copy(update={"instructions": spec.instructions.model_copy(update=instructions)})
                unknown = [n for n in spec.instructions.skills if repo.get_skill_by_name(session, n) is None]
                if unknown:
                    raise InvokeRejected("unknown_skill", f"no skill named {', '.join(map(repr, unknown))} exists")
            from app.harness.org_policy import current as current_org

            org, org_row = current_org(session)
            session.commit()  # the baseline may have just been seeded
            routes, endpoints = slot_routes(session, agent.name, spec, candidate_slots=candidate_slots)
            connectors: dict[str, connector_mod.ConnectorTarget] = {}
            names = {c.name for c in spec.connectors}
            for name in names:
                row = connector_mod.get_by_name(session, name)
                if row is not None:
                    connectors[name] = connector_mod.ConnectorTarget.from_row(row)
            skills, missing = [], []
            for name in spec.instructions.skills:
                skill = repo.get_skill_by_name(session, name)
                if skill is None:
                    missing.append(name)
                else:
                    skills.append(skill.instructions)
            targets: dict[str, tuple[int, str]] = {}
            catalog, catalog_meta = None, None
            if isinstance(spec.driver, RouterDriver):
                for name in spec.driver.handoff_targets:
                    target = repo.get_agent_by_name(session, name)
                    # a router hands off by whatever kind the catalog resolves to
                    if target is not None:
                        targets.setdefault(target.kind, (target.id, target.name))
                from app.harness.catalog.store import CatalogNotFound
                from app.harness.catalog.store import current as current_catalog

                try:
                    catalog, row = current_catalog(session, spec.driver.rules.catalog)
                    catalog_meta = {"name": row.name, "version": row.version, "hash": row.hash}
                    session.commit()  # the catalog may have just been seeded
                except CatalogNotFound:
                    catalog = None
            limits = effective_limits(spec.budgets, org.budget_caps)
            return _Plan(
                agent_id=agent.id,
                agent_name=agent.name,
                agent_kind=agent.kind,
                key_ciphertext=agent.playground_gateway_key_enc,
                revision_id=rev.id,
                revision_number=rev.number,
                spec_hash=rev.spec_hash,
                spec=spec,
                org=org,
                limits=limits,
                routes=routes,
                classifier_endpoints=endpoints,
                connectors=connectors,
                skill_instructions=skills,
                missing_skills=missing,
                handoff_targets=targets,
                ceiling=effective_ceiling(spec, org.budget_caps, limits) if spec.tiered_slots() else None,
                tier_history=tier_history(session, agent.id) if spec.tiered_slots() else {},
                catalog=catalog,
                catalog_meta=catalog_meta,
                provider_tags=_provider_tags(session, spec),
                baseline_version=org_row.version,
                instructions_override=instructions is not None,
            )

    # ---------------------------------------------------------------- entry point
    async def invoke(
        self,
        agent_id: int,
        input: str,
        *,
        session_id: str | None = None,
        reference: str | None = None,
        mode: str = "live",
        traffic: str | None = None,
        parent_run_id: str | None = None,
        depth: int = 0,
        difficulty: float | None = None,
        force_tier: str | None = None,
        force_difficulty: float | None = None,
        difficulty_only: bool = False,
        route_intent: str | None = None,
        route_domain: str | None = None,
        data_classification: str | None = None,
        parent_classification: str | None = None,
        trace_parent=None,
        instructions: dict | None = None,
        customer: dict | None = None,
    ) -> InvokeResult:
        """Runs one turn. `mode` picks the revision (`live`: active, `test`: staged); `traffic` how it is recorded
        (`live` through ingest; `test`/`gate` in the ledger only) - it defaults from `mode`.

        `difficulty` is the signal a difficulty-emitting router passes on a hand-off; `force_tier` /
        `force_difficulty` override tier selection and are accepted only for non-live traffic (design.md D4).
        `difficulty_only` (non-live only) stops a router after its routing call, or a tiered agent after its estimator,
        and reports the measured difficulty in `difficulty_signal` - how a tier sweep rates each case (D7).
        `trace_parent`: the OTel context of a router's hand-off span; the turn's spans are nested inside it.
        `instructions`: `{system_prompt?, skills?}` replacing the revision's own for this run - non-live traffic only,
        so a live turn always runs (and is evaluated as) exactly its revision.
        `customer` (internal, add-human-handoff-ledger D3): `{raw_input, history, session_id}` of the customer-facing turn, which a
        router passes to its target in memory - for the target's hand-off payload, and as the conversation of a
        target whose history is on (its own session is new). Never stored, never accepted from an API."""
        traffic = traffic or ("test" if mode == "test" else "live")
        if instructions is not None and traffic == "live":
            raise InvokeRejected("instructions_live", "a system prompt or skills override is accepted only as test "
                                 "traffic")
        if traffic == "live" and (force_tier is not None or force_difficulty is not None or difficulty_only):
            raise InvokeRejected("forced_tier_live", "a forced tier or difficulty is accepted only in test mode")
        if force_tier is not None and force_tier not in TIERS:
            raise InvokeRejected("invalid_tier", f"unknown tier '{force_tier}' (tiers: {', '.join(TIERS)})")
        if force_difficulty is not None and not 0 <= force_difficulty <= 1:
            raise InvokeRejected("invalid_tier", "a forced difficulty must lie in [0, 1]")
        plan = self._plan(agent_id, mode=mode, instructions=instructions)
        sid = session_id or uuid.uuid4().hex
        key = (agent_id, sid)
        if key in self._busy_sessions:
            raise InvokeRejected("session_busy", f"session '{sid}' already has a turn in flight")
        per_agent = plan.limits.get("max_concurrent_turns")
        if per_agent is not None and self._agent_inflight.get(agent_id, 0) >= per_agent:
            raise InvokeRejected("concurrency_limit", f"agent '{plan.agent_name}' already runs {per_agent} turn(s)")
        counts_globally = depth == 0
        if counts_globally and self._global_inflight >= self.settings.harness_max_concurrency:
            raise InvokeRejected(
                "concurrency_limit", f"the platform already runs {self.settings.harness_max_concurrency} hosted turn(s)"
            )
        self._busy_sessions.add(key)
        self._agent_inflight[agent_id] = self._agent_inflight.get(agent_id, 0) + 1
        if counts_globally:
            self._global_inflight += 1
        try:
            signal = {"difficulty": difficulty, "force_tier": force_tier, "force_difficulty": force_difficulty,
                      "difficulty_only": difficulty_only, "route_intent": route_intent, "route_domain": route_domain,
                      "data_classification": data_classification, "parent_classification": parent_classification,
                      "trace_parent": trace_parent, "customer": customer}
            return await self._run(plan, input, sid, reference, traffic, parent_run_id, depth, signal)
        finally:
            self._busy_sessions.discard(key)
            self._agent_inflight[agent_id] -= 1
            if counts_globally:
                self._global_inflight -= 1

    # ---------------------------------------------------------------- one turn
    def _emitter(self, agent_id: int, sink: dict, traffic: str):
        def emit(event: dict) -> None:
            for listener in self.event_listeners:
                listener(agent_id, traffic, event)
            if traffic != "live":
                return  # test and gate runs never reach ingest (design.md D15)
            with self.sf() as session:
                agent = session.get(Agent, agent_id)
                outcome = apply_ingest_events(session, self.hub, agent, [event])
                session.commit()
                if outcome.turns:
                    sink["turn_id"] = outcome.turns[0].id

        return emit

    async def _run(
        self, plan: _Plan, input: str, sid: str, reference: str | None, traffic: str, parent_run_id: str | None,
        depth: int, signal: dict | None = None,
    ) -> InvokeResult:
        spec = plan.spec
        run_id, turn_ext = uuid.uuid4().hex, uuid.uuid4().hex
        with self.sf() as session:
            session.add(
                HarnessRun(
                    id=run_id, agent_id=plan.agent_id, revision_id=plan.revision_id,
                    revision_number=plan.revision_number, spec_hash=plan.spec_hash, traffic=traffic,
                    turn_external_id=turn_ext, session_external_id=sid, parent_run_id=parent_run_id, depth=depth,
                    status="running", input=input, reference=reference,
                )
            )
            session.commit()

        engine = PolicyEngine(
            plan.org.policies, spec.policies,
            target=SchemaTarget(
                labels=tuple(spec.output.labels) if spec.output.labels else None, json_schema=spec.output.json_schema
            ),
        )
        meter = BudgetMeter(plan.limits)
        # add-classification-aware-model-routing (design.md D1): decided first, on the raw input, from local
        # information only - before any policy redacts it and before any model is called.
        from app.harness.classification import classify_request

        request_class = classify_request(spec, plan.org, input, declared=(signal or {}).get("data_classification"),
                                         parent=(signal or {}).get("parent_classification"))
        input_hook = engine.run("input", input)
        recorded_input = (
            input_hook.text if input_hook.denied is None
            else f"[input withheld: denied by policy '{input_hook.denied.policy_id}']"
        )
        system_prompt = compose_system_prompt(spec.instructions.system_prompt, plan.skill_instructions)
        sink: dict = {}
        recorder = TurnRecorder(
            session_id=sid, turn_id=turn_ext, input_text=recorded_input, reference=reference,
            system_prompt=system_prompt, agent_name=plan.agent_name,
            agent_id=str(plan.agent_id), agent_description=spec.description or None,
            parent_context=(signal or {}).get("trace_parent"),
            workflow_name=getattr(spec.driver, "workflow_name", None),
            emit=self._emitter(plan.agent_id, sink, traffic),
            tracer_provider=self.tracer_provider(),
            harness_attributes={
                T.HARNESS_RUN_ID: run_id, T.HARNESS_REVISION: plan.revision_number,
                T.HARNESS_SPEC_HASH: plan.spec_hash, T.HARNESS_TRAFFIC: traffic,
                **({T.HARNESS_INSTRUCTIONS_OVERRIDE: True} if plan.instructions_override else {}),
                **request_class.trace_attributes(),
            },
        )
        history: list[dict] = []
        hist_cfg = spec.history()
        if hist_cfg.enabled:
            with self.sf() as session:
                history = prior_exchanges(
                    session, agent_id=plan.agent_id, session_external_id=sid, max_turns=hist_cfg.max_turns,
                    traffic=traffic,
                )
        # add-human-handoff-ledger (D3): the customer-facing conversation. A routed target receives it from its
        # router; a root run is the customer-facing turn itself, and a router loads its session's conversation for
        # its targets even though it reads no history itself.
        # A pipeline whose `llm` prompt uses `{history}` reads the conversation too (D10, "Pipelines see it too").
        reads_history = hist_cfg.enabled or _pipeline_uses_history(spec)
        customer = (signal or {}).get("customer")
        if customer is not None:
            if reads_history:
                history = list(customer["history"])[-2 * hist_cfg.max_turns:]
        else:
            conversation = history
            if (plan.handoff_targets or reads_history) and not hist_cfg.enabled:
                with self.sf() as session:
                    conversation = prior_exchanges(
                        session, agent_id=plan.agent_id, session_external_id=sid, max_turns=hist_cfg.max_turns,
                        traffic=traffic,
                    )
                if reads_history:
                    history = conversation
            customer = {"raw_input": input, "history": conversation, "session_id": sid}
        model_client = GatewayModelClient(
            self.settings.gateway_url, plan.key_ciphertext, secret_key=self.settings.playground_secret_key,
            timeout_s=float(plan.limits.get("timeout_s") or 600), transport=self.gateway_transport,
        )

        async def handoff_fn(kind: str, text: str, signal: dict | None = None, trace_parent=None) -> HandoffResult:
            target = plan.handoff_targets.get(kind)
            if target is None:
                raise HandoffFailed(f"this router has no hosted hand-off target of kind '{kind}'")
            target_id, target_name = target
            try:
                child = await self.invoke(
                    target_id, text, mode="live", traffic=traffic, parent_run_id=run_id, depth=depth + 1,
                    difficulty=(signal or {}).get("difficulty"),
                    route_intent=(signal or {}).get("intent"), route_domain=(signal or {}).get("domain"),
                    parent_classification=request_class.level, trace_parent=trace_parent, customer=customer,
                )
            except InvokeRejected as exc:
                err = HandoffFailed(f"hand-off target '{target_name}' could not run: {exc.message}")
                err.target_name = target_name  # type: ignore[attr-defined]
                raise err from None
            if child.status != "ok":
                err = HandoffFailed(
                    f"hand-off target '{target_name}' ended with status {child.status}: {child.error or ''}".rstrip(": ")
                )
                err.target_name = target_name  # type: ignore[attr-defined]
                raise err
            return HandoffResult(target_name, child.output, child.run_id, child.status, models=list(child.models))

        ctx = RunContext(
            spec=spec, agent_id=plan.agent_id, agent_name=plan.agent_name, run_id=run_id, input=input_hook.text,
            system_prompt=system_prompt, history=history, depth=depth, traffic=traffic, recorder=recorder,
            engine=engine, meter=meter, model_client=model_client, org=plan.org, routes=plan.routes,
            connectors=plan.connectors, classifier_endpoints=plan.classifier_endpoints, handoff_fn=handoff_fn,
            handoff_targets={kind: name for kind, (_, name) in plan.handoff_targets.items()},
            classifier_transport=self.classifier_transport,
            ceiling=plan.ceiling, tier_history=plan.tier_history,
            catalog=plan.catalog, catalog_meta=plan.catalog_meta,
            data_classification=request_class.level, provider_tags=plan.provider_tags,
            baseline_version=plan.baseline_version,
        )
        # add-human-handoff-ledger: a hand-off to a person is decided by the control plane and delivered by the
        # runtime; the raw input stays in memory for its payload only (what is stored is `recorded_input`).
        from app.harness.escalation import Escalator

        ctx.escalate_fn = Escalator(
            runtime=self, agent_id=plan.agent_id, spec=spec, engine=engine, recorder=recorder,
            request_class=request_class, history=customer["history"], raw_input=customer["raw_input"], turn=turn_ext,
            session_id=sid, customer_session_id=customer["session_id"],
            run_id=run_id, traffic=traffic, revision=plan.revision_number, handoffs=ctx.handoffs)
        signal = signal or {}
        if signal.get("force_difficulty") is not None:
            ctx.difficulty, ctx.difficulty_source = float(signal["force_difficulty"]), "forced"
        elif signal.get("difficulty") is not None:
            ctx.difficulty, ctx.difficulty_source = float(signal["difficulty"]), "router"
        ctx.force_tier = signal.get("force_tier")
        ctx.difficulty_only = bool(signal.get("difficulty_only"))

        status, output, error = "ok", "", None
        timeout_s = plan.limits.get("timeout_s")
        t0 = time.monotonic()
        try:
            if input_hook.denied is not None:
                raise PolicyDenied(input_hook.denied)
            if plan.missing_skills:
                raise DriverError(f"skill(s) no longer exist: {', '.join(plan.missing_skills)}")

            async def body() -> str:
                if ctx.difficulty is None and spec.tiering is not None and spec.tiering.estimator is not None:
                    ctx.difficulty = await estimate_difficulty(ctx, spec.tiering.estimator.model)
                    if ctx.difficulty is not None:
                        ctx.difficulty_source = "estimator"
                if ctx.difficulty_only and not isinstance(spec.driver, RouterDriver):
                    return ""
                out = await DRIVERS[spec.driver.type](ctx)
                return engine.check("output", out)

            output = await asyncio.wait_for(body(), timeout=timeout_s) if timeout_s else await body()
        except PolicyDenied as exc:
            status, error = "denied", str(exc)
        except BudgetExceeded as exc:
            status, error = "budget_exceeded", str(exc)
            engine.record(Decision("budget", exc.budget, "budget", "budget_stop", str(exc),
                                   meta={"limit": exc.limit, "used": exc.used}))
        except TimeoutError:
            status, error = "timeout", f"the turn exceeded its wall-clock budget of {timeout_s:g}s and was cancelled"
        except (DriverError, GatewayError, connector_mod.ConnectorError) as exc:
            status, error = "error", str(exc)
        except Exception as exc:  # noqa: BLE001 - an unexpected bug fails this turn visibly, never the platform
            log.exception("hosted turn %s of agent %s failed unexpectedly", turn_ext, plan.agent_name)
            status, error = "error", f"internal error: {exc}"
        finally:
            await model_client.aclose()
        if status != "ok":
            output = ""
        recorder.finish(output=output, error=error)
        meter.usage.duration_ms = (time.monotonic() - t0) * 1000
        usage = meter.usage.as_dict()
        usage["cost"] = usage["cost"]
        decisions = [d.as_dict() for d in engine.decisions]
        usage["policies_evaluated"] = engine.evaluated

        with self.sf() as session:
            row = session.get(HarnessRun, run_id)
            row.status = status
            row.error = error
            row.output = output
            row.decisions = decisions
            row.usage = usage
            row.spans = recorder.spans
            row.difficulty = ctx.difficulty
            row.difficulty_source = ctx.difficulty_source
            row.tier_choices = list(ctx.tier_choices) or None
            row.routing_signal = ctx.routing_record
            row.route_intent = signal.get("route_intent")
            row.route_domain = signal.get("route_domain")
            row.data_classification = request_class.level
            row.classification_reasons = request_class.as_dict()
            row.ended_at = utcnow()
            # add-shared-control-plane (design.md D2, D9): this run's decisions, in the ledger external calls use
            for entry in ctx.control_log:
                session.add(ControlDecision(
                    agent_id=plan.agent_id, runtime="hosted", kind="model", turn_external_id=turn_ext,
                    session_external_id=sid, group=entry["group"], model=entry["model"], decision=entry["decision"],
                    mode="harness", code=entry["code"], reason=entry["reason"],
                    classification=request_class.level, reasons=request_class.as_dict(),
                    policies=entry["records"], baseline_version=plan.baseline_version, ts=utcnow()))
            session.commit()
        self.hub.publish(
            agent_channel(plan.agent_id),
            "harness_run_finished",
            {"run_id": run_id, "status": status, "turn_id": sink.get("turn_id"), "traffic": traffic},
        )
        return InvokeResult(
            status=status, output=output, error=error, run_id=run_id, turn_id=sink.get("turn_id"),
            turn_external_id=turn_ext, session_id=sid, revision=plan.revision_number, spec_hash=plan.spec_hash,
            traffic=traffic, usage=usage, decisions=decisions, child_run_ids=list(ctx.child_run_ids),
            difficulty_signal=(
                dict(ctx.route_signal) if ctx.route_signal
                else {"difficulty": ctx.difficulty, "source": ctx.difficulty_source} if ctx.difficulty is not None
                else None
            ),
            models=recorder.models,
        )
