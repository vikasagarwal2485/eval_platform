"""Registered connectors for external agents (add-shared-control-plane D10, spec `agent-control-plane`).

An external agent calls a tool of a registered connector through the platform, which applies the same checks a
hosted agent's `RunContext.tool` does: the agent's own connector allowlist (instead of a spec's declared
connectors), the org's `allowed_connectors`, the connector's own tool allowlist and enabled flag, and the org's
`pre_tool` / `post_tool` policies. The connector's credentials are resolved by the platform and never reach the
agent. Every call, allowed or refused, is a `kind: tool` ledger row. A refused call never contacts the connector.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sqlalchemy.orm import Session

from app.harness import connectors as connector_mod
from app.harness.policies import PolicyDenied, PolicyEngine
from app.models import Agent, ControlDecision, utcnow


@dataclass
class ToolOutcome:
    ok: bool
    code: str | None
    reason: str
    result: str | None
    decision_id: int
    decision: str = "deny"


def _ledger(session: Session, agent: Agent, *, connector: str, tool: str, turn: str | None, decision: str,
            code: str | None, reason: str, records: list, baseline_version: int | None) -> ControlDecision:
    row = ControlDecision(
        agent_id=agent.id, runtime=agent.runtime or "external", kind="tool", turn_external_id=turn,
        group=f"{connector}.{tool}", model=None, provider=connector, decision=decision,
        mode=agent.enforcement_mode or "enforce", code=code, reason=reason,
        classification=agent.data_classification or "internal", reasons={}, policies=records,
        baseline_version=baseline_version, ts=utcnow())
    session.add(row)
    session.flush()
    return row


async def call_external_tool(session: Session, agent: Agent, connector: str, tool: str, arguments: dict[str, Any],
                             *, turn: str | None = None) -> ToolOutcome:
    from app.harness.org_policy import current

    org, org_row = current(session)

    def refuse(code: str, reason: str, records=()) -> ToolOutcome:
        row = _ledger(session, agent, connector=connector, tool=tool, turn=turn, decision="deny", code=code,
                      reason=reason, records=list(records), baseline_version=org_row.version)
        return ToolOutcome(False, code, reason, None, row.id)

    if connector not in (agent.connector_allowlist or []):
        return refuse("connector_not_allowed", f"connector '{connector}' is not in agent '{agent.name}''s connector "
                      f"allowlist ({', '.join(agent.connector_allowlist or []) or 'empty'})")
    if not org.connector_allowed(connector):
        return refuse("org_connectors", f"connector '{connector}' is not allowed by the org baseline")
    row = connector_mod.get_by_name(session, connector)
    if row is None:
        return refuse("connector_registry", f"connector '{connector}' is not registered")
    target = connector_mod.ConnectorTarget.from_row(row)
    if not target.enabled:
        return refuse("connector_disabled", f"connector '{connector}' is disabled")
    if tool not in target.tools:
        return refuse("connector_allowlist", f"tool '{tool}' is not on connector '{connector}'s allowlist")

    engine = PolicyEngine(org.policies, [])
    try:
        args = engine.check_value("pre_tool", arguments)
    except PolicyDenied as exc:
        return refuse("policy", exc.decision.reason, [d.as_dict() for d in engine.decisions])
    try:
        result = await connector_mod.call_tool(target, tool, args)
    except connector_mod.ConnectorError as exc:
        led = _ledger(session, agent, connector=connector, tool=tool, turn=turn, decision="allow", code="tool_error",
                      reason=str(exc), records=[d.as_dict() for d in engine.decisions],
                      baseline_version=org_row.version)
        return ToolOutcome(False, "tool_error", str(exc), None, led.id)
    try:
        result = engine.check_value("post_tool", result)
    except PolicyDenied as exc:
        return refuse("policy", exc.decision.reason, [d.as_dict() for d in engine.decisions])
    records = [d.as_dict() for d in engine.decisions]
    led = _ledger(session, agent, connector=connector, tool=tool, turn=turn,
                  decision="redact" if any(r["decision"] == "redact" for r in records) else "allow", code=None,
                  reason="", records=records, baseline_version=org_row.version)
    return ToolOutcome(True, None, "", result, led.id, led.decision)


async def list_external_tools(session: Session, agent: Agent) -> list[dict[str, Any]]:
    """The connector tools `agent` may call - its allowlist, the org's `allowed_connectors`, each connector enabled
    and its own tool allowlist applied - with their input schemas, asked of each connector (D10). A connector that
    cannot be reached is left out rather than failing the listing."""
    from app.harness.org_policy import current

    org, _ = current(session)
    out: list[dict[str, Any]] = []
    for name in agent.connector_allowlist or []:
        row = connector_mod.get_by_name(session, name)
        if row is None or not org.connector_allowed(name):
            continue
        target = connector_mod.ConnectorTarget.from_row(row)
        if not target.enabled:
            continue
        try:
            tools = await connector_mod.list_tools(target)
        except connector_mod.ConnectorError:
            continue
        out += [{"connector": name, "tool": t["name"], "description": t["description"],
                 "input_schema": t["input_schema"]} for t in tools if t["allowed"]]
    return out
