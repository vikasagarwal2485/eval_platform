"""Shared task-catalog routing for external routers (add-shared-control-plane D8, spec `agent-control-plane`).

`route_external` runs the hosted catalog router's own classify, complete and resolve steps
(`drivers/catalog_router.run_catalog` with `difficulty_only`) for an external router-kind agent:
- with its own declared `classification` / `routing` models, called through the gateway with its platform-held
  control key, and decided by the same control-plane rules as any of its calls (classification, allowed providers,
  policy fallbacks, org policies);
- against the same shared catalog version hosted catalog routers use.

It returns the decision and the request's data classification, and writes a `kind: route` ledger row (whose id is
the `route_id` the router passes to its child) plus one `kind: model` row per routing call. It never hands off:
the external router does that itself.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

import httpx
from sqlalchemy.orm import Session

from app import repo
from app.control.classification import classify_level
from app.core.gateway_sync import effective_declared_models
from app.harness.budgets import BudgetExceeded, BudgetMeter, effective_limits
from app.harness.context import DriverError, RunContext
from app.harness.model_client import GatewayError, GatewayModelClient
from app.harness.policies import PolicyDenied, PolicyEngine
from app.harness.recorder import TurnRecorder
from app.harness.spec import AgentSpec, Budgets
from app.models import Agent, ControlDecision, HarnessRun, utcnow

DEFAULT_KIND_MAP = {"qa": "chatbot", "generation": "chatbot", "classification": "chatbot"}


class RouteRejected(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code = status, code


@dataclass
class RouteResult:
    route_id: int
    action: str
    target_kind: str | None
    target_agent: str | None
    intent: str | None
    domain: str | None
    difficulty: float | None
    data_classification: str
    response: str | None
    catalog: dict | None
    reason: str | None = None
    redactions: list | None = None  # add-external-agent-policy-specs D7: counts, never text
    governance_revision: int | None = None

    def as_dict(self) -> dict[str, Any]:
        return {k: getattr(self, k) for k in self.__dataclass_fields__}


def router_spec(agent: Agent, kind_map: dict[str, str] | None = None) -> AgentSpec:
    """A catalog-router spec standing for `agent`: its declared models and hand-off targets, the shared catalog."""
    models = effective_declared_models(agent)
    if "classification" not in models:
        raise RouteRejected(422, "invalid_settings", f"agent '{agent.name}' declares no 'classification' model")
    slots = {k: v for k, v in models.items() if k in ("classification", "routing")}
    slots.setdefault("routing", slots["classification"])
    policy = {k[: -len("__policy")]: v for k, v in models.items() if k.endswith("__policy")}
    for slot in ("classification", "routing"):
        ref = policy.get(slot)
        if ref is not None:
            base = slots[slot]
            slots[slot] = {**(base if isinstance(base, dict) else {"model": base}), "policy_fallback": ref}
    return AgentSpec.model_validate({
        "apiVersion": "harness/v1", "kind": "AgentSpec", "name": agent.name, "profile": "router", "models": slots,
        "driver": {"type": "router", "classifier": "classification", "routing_model": "routing",
                   "rules": {"catalog": "tasks"}, "handoff_targets": list(agent.handoff_agent_names or []),
                   "kind_map": kind_map or DEFAULT_KIND_MAP},
        "governance": {"data_classification": agent.data_classification or "internal"},
    })


async def route_external(session: Session, agent: Agent, text: str, *, settings, turn: str | None = None,
                         session_id: str | None = None, declared: str | None = None,
                         gateway_transport: httpx.AsyncBaseTransport | None = None,
                         classifier_transport: httpx.AsyncBaseTransport | None = None,
                         test_grant: str | None = None) -> RouteResult:
    from app.control.service import INACTIVE_CODE, inactive_reason
    from app.harness.catalog.store import CatalogNotFound
    from app.harness.catalog.store import current as current_catalog
    from app.harness.org_policy import current as current_org
    from app.harness.runtime import _provider_tags, slot_routes

    if (agent.runtime or "external") != "external" or agent.kind != "router":
        raise RouteRejected(422, "not_an_external_router", f"'{agent.name}' is not an external router-kind agent")
    if (reason := inactive_reason(agent)) is not None:
        raise RouteRejected(403, INACTIVE_CODE, reason)
    if agent.control_key_enc is None or not settings.playground_secret_key:
        raise RouteRejected(409, "no_control_key", f"agent '{agent.name}' has no control key; rotate its control key "
                            "once the gateway is reachable")
    # A catalog kind the router has a hand-off target of its own for is routed to that target as it is; only a kind
    # it has no target for falls back through the default map (e.g. `qa` -> the chatbot when there is no qa agent).
    own_kinds = {t.kind for t in (repo.get_agent_by_name(session, n) for n in agent.handoff_agent_names or []) if t}
    spec = router_spec(agent, {k: v for k, v in DEFAULT_KIND_MAP.items() if k not in own_kinds})
    org, org_row = current_org(session)
    # add-external-agent-policy-specs: the router's governance revision (staged only under a valid test grant)
    from app.control import governance_spec
    from app.control.governance import mode_with_floor
    from app.control.service import redactions as redactions_of

    resolved = governance_spec.resolve(session, agent, test_grant)
    gov = resolved.spec
    mode = mode_with_floor(gov.enforcement_mode, org)
    spec = spec.model_copy(update={"governance": spec.governance.model_copy(
        update={"data_classification": gov.data_classification})})
    try:
        catalog, cat_row = current_catalog(session, "tasks")
    except CatalogNotFound:
        raise RouteRejected(409, "no_catalog", "the shared task catalog 'tasks' does not exist") from None
    catalog_meta = {"name": cat_row.name, "version": cat_row.version, "hash": cat_row.hash}
    routes, endpoints = slot_routes(session, agent.name, spec, candidate_slots=set())
    targets: dict[str, str] = {}
    for name in spec.driver.handoff_targets:
        target = repo.get_agent_by_name(session, name)
        if target is not None:
            targets.setdefault(target.kind, target.name)

    original_text = text
    request_class = classify_level(spec.governance.data_classification, org.policies, text, declared=declared)
    engine = PolicyEngine(org.policies, list(gov.policies))
    turn = turn or uuid.uuid4().hex
    # the org's `input` policies, then the router's, before anything is classified or routed: a deny refuses the
    # route (no model is called), a redact routes the redacted text
    input_hook = engine.run("input", text)
    if input_hook.denied is not None:
        records = [d.as_dict() for d in engine.decisions]
        row = ControlDecision(
            agent_id=agent.id, runtime="external", kind="route", turn_external_id=turn, session_external_id=session_id,
            group=f"catalog:{catalog_meta['name']}@v{catalog_meta['version']}", decision="deny", mode=mode,
            code="policy", reason=input_hook.denied.reason, classification=request_class.level,
            reasons=request_class.as_dict(), policies=records, baseline_version=org_row.version,
            governance_revision=resolved.revision, test_grant=resolved.grant, ts=utcnow())
        session.add(row)
        session.flush()
        raise RouteRejected(403, "route_denied", f"denied by policy '{input_hook.denied.policy_id}' "
                            f"({input_hook.denied.source}): {input_hook.denied.reason}")
    text = input_hook.text
    recorder = TurnRecorder(session_id=session_id or turn, turn_id=turn, input_text=text, reference=None,
                            system_prompt=None, agent_name=agent.name)
    model_client = GatewayModelClient(settings.gateway_url, agent.control_key_enc,
                                      secret_key=settings.playground_secret_key, transport=gateway_transport)
    ctx = RunContext(
        spec=spec, agent_id=agent.id, agent_name=agent.name, run_id=turn, input=text, system_prompt=None, history=[],
        depth=0, traffic="control", recorder=recorder, engine=engine,
        meter=BudgetMeter(effective_limits(Budgets(), org.budget_caps)), model_client=model_client, org=org,
        routes=routes, connectors={}, classifier_endpoints=endpoints, handoff_targets=targets,
        classifier_transport=classifier_transport, catalog=catalog, catalog_meta=catalog_meta,
        data_classification=request_class.level, provider_tags=_provider_tags(session, spec),
        baseline_version=org_row.version, difficulty_only=True)

    from app.harness.drivers.catalog_router import run_catalog

    error: tuple[str, str] | None = None
    started_at = utcnow()
    try:
        await run_catalog(ctx)
    except PolicyDenied as exc:
        error = ("denied", str(exc))
    except BudgetExceeded as exc:
        error = ("budget_exceeded", str(exc))
    except (DriverError, GatewayError) as exc:
        error = ("error", str(exc))
    finally:
        await model_client.aclose()

    for entry in ctx.control_log:
        session.add(ControlDecision(
            agent_id=agent.id, runtime="external", kind="model", turn_external_id=turn,
            session_external_id=session_id, group=entry["group"], model=entry["model"], decision=entry["decision"],
            mode=mode, code=entry["code"], reason=entry["reason"],
            classification=request_class.level, reasons=request_class.as_dict(), policies=entry["records"],
            baseline_version=org_row.version, governance_revision=resolved.revision, test_grant=resolved.grant,
            ts=utcnow()))
    decision = (ctx.routing_record or {}).get("decision") or {}
    signal = ctx.route_signal or {}
    row = ControlDecision(
        agent_id=agent.id, runtime="external", kind="route", turn_external_id=turn, session_external_id=session_id,
        group=f"catalog:{catalog_meta['name']}@v{catalog_meta['version']}", model=None, provider=None,
        decision="deny" if error else ("redact" if input_hook.text != original_text else "allow"), mode=mode,
        code=error[0] if error else None,
        reason=error[1] if error else f"{decision.get('action')} -> {decision.get('routed_kind') or '-'}",
        classification=request_class.level, reasons=request_class.as_dict(),
        policies=[{"decision": decision, "signal": (ctx.routing_record or {}).get("signal"), "catalog": catalog_meta},
                  *[d.as_dict() for d in engine.decisions if d.hook == "input"]],
        baseline_version=org_row.version, governance_revision=resolved.revision, test_grant=resolved.grant,
        ts=utcnow())
    session.add(row)
    # The route as a run of the router - the classifier's own answer included (`routing_signal`) - so the improvement
    # loop's labeller checks an external router's routing decisions exactly as a hosted router's (its "Routing
    # decision" on the turn's page). Never a hosted run: no revision, and its spans are only the route's model calls.
    # The text stays on the turn the router reports (the loop reads it there), as for the control decisions.
    session.add(HarnessRun(
        id=uuid.uuid4().hex, agent_id=agent.id, traffic="test" if resolved.test else "live", turn_external_id=turn,
        session_external_id=session_id or turn, depth=0, status=error[0] if error else "ok", started_at=started_at,
        error=error[1] if error else None, input="", output="", decisions=[], usage={}, spans=list(recorder.spans),
        difficulty=ctx.difficulty, difficulty_source=ctx.difficulty_source, routing_signal=ctx.routing_record,
        data_classification=request_class.level, classification_reasons=request_class.as_dict(), ended_at=utcnow()))
    session.flush()
    if error:
        raise RouteRejected(403 if error[0] == "denied" else 502, f"route_{error[0]}", error[1])
    return RouteResult(
        route_id=row.id, action=decision.get("action", "error"), target_kind=decision.get("routed_kind"),
        target_agent=decision.get("target_agent"), intent=decision.get("intent"), domain=decision.get("domain"),
        difficulty=signal.get("difficulty"), data_classification=request_class.level,
        response=decision.get("response"), catalog=catalog_meta, reason=decision.get("reason"),
        redactions=redactions_of([d for d in engine.decisions if d.hook == "input"]),
        governance_revision=resolved.revision)
