"""A hosted turn's hand-off to a person (add-human-handoff-ledger; design.md D3, D4, D5).

`Escalator` is built per turn by the runtime and bound to `RunContext.escalate_fn`. It asks the control plane to
decide (`control.handoff.decide_handoff`), records the decision on the run ledger and a `handoff.human` span, and -
when allowed - delivers the payload through the destination's connector tool. The payload carries the hand-off id,
the session id and the trace id, so a person (or an auditor) can find the platform's record from the ticket.

The delivery call is the runtime's own, not the model's: it does not go through `RunContext.tool`, so `pre_tool`
policies do not re-redact what the hand-off decision released (the decision is the authority for that payload);
`post_tool` policies still check the result. A model cannot reach this path by calling the connector itself - the
destination's tool is never offered to it as a connector tool.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from typing import Any

from app.harness import connectors as connector_mod
from app.harness import telemetry as T
from app.harness.policies import Decision
from app.harness.policies.builtin import find_pii

log = logging.getLogger(__name__)

DEFAULT_REPLY = "I've passed this to our {channel} team; someone will follow up."
DEFAULT_FALLBACK = "I couldn't pass this to a colleague right now. Please try again shortly or contact us directly."
DESCRIPTION = "Escalates the conversation to a person at a human hand-off destination"
_REF_KEYS = ("id", "ticket_id", "case_id", "ref", "reference")


def handover_text(history: list[dict], raw_input: str) -> str:
    """The conversation as a person reads it: earlier exchanges (already stored redacted) and this turn's input."""
    lines = []
    for m in history:
        who = "Customer" if m.get("role") == "user" else "Agent"
        lines.append(f"{who}: {m.get('content') or ''}")
    lines.append(f"Customer: {raw_input}")
    return "\n".join(lines)


def restore_released(text: str, source: str, released: list[str]) -> str:
    """Put a released type's value back where the model wrote its placeholder. The model wrote the summary from
    input a `pre_model` policy had redacted, so it never saw the address the destination may receive; the
    customer's own message (held in memory for this turn) has it. A type is restored only when the message holds
    exactly one distinct value of it - with two emails, which one a placeholder meant is unknown, so it stays."""
    if not text or not released:
        return text
    from app.harness.policies.builtin import PLACEHOLDERS, pii_values

    try:
        found = pii_values(source, [t for t in released if PLACEHOLDERS.get(t, "") in text])
    except Exception:  # noqa: BLE001 - restoring is a convenience: on any failure the redacted text is delivered
        return text
    for kind, vals in found.items():
        if len(set(vals)) == 1:
            text = text.replace(PLACEHOLDERS[kind], vals[0])
    return text


def external_ref(result: str) -> str:
    """The reference a delivery tool returned: the first of `id`, `ticket_id`, `case_id`, `ref`, `reference` in a
    JSON object, else the result text, trimmed to 200 characters."""
    try:
        obj = json.loads(result)
    except (TypeError, ValueError):
        obj = None
    if isinstance(obj, dict):
        for key in _REF_KEYS:
            if obj.get(key) not in (None, ""):
                return str(obj[key])[:200]
    return (result or "").strip()[:200]


@dataclass
class Escalator:
    runtime: Any  # HarnessRuntime (its session factory)
    agent_id: int
    spec: Any
    engine: Any
    recorder: Any
    request_class: Any
    history: list[dict]
    raw_input: str
    turn: str
    session_id: str
    run_id: str
    traffic: str
    revision: int | None
    customer_session_id: str | None = None  # the customer-facing session (the router's), named in the payload
    handoffs: list[dict] = field(default_factory=list)

    @property
    def fallback(self) -> str:
        esc = self.spec.escalation
        return esc.fallback_reply if esc is not None else DEFAULT_FALLBACK

    async def __call__(self, destination: str, *, reason: str, summary: str = "", trigger: str = "tool") -> str:
        from app.control.handoff import decide_handoff
        from app.models import Agent, HumanHandoff

        span = self.recorder.start_tool(
            name=T.HANDOFF_SPAN_TOOL, tool_type=T.TOOL_TYPE_EXTENSION, description=DESCRIPTION,
            args={"destination": destination, "trigger": trigger},
            attributes={T.HANDOFF_DESTINATION: destination, T.HANDOFF_TRIGGER: trigger})
        with self.runtime.sf() as session:
            agent = session.get(Agent, self.agent_id)
            out = decide_handoff(
                session, agent, runtime="hosted", destination_id=destination, reason=reason,
                text=handover_text(self.history, self.raw_input), escalation=self.spec.escalation,
                classification=self.request_class, mode="harness", summary=summary, trigger=trigger, turn=self.turn,
                session_id=self.session_id, trace_id=self.recorder.trace_id, run_id=self.run_id,
                traffic=self.traffic, revision=self.revision)
            session.commit()
        withheld_types = [w["type"] for w in out.withheld]
        span.set_attributes({
            T.HANDOFF_ID: out.id, T.HANDOFF_DECISION: out.decision, T.HANDOFF_CHANNEL:
                out.destination.channel if out.destination is not None else None,
            T.HANDOFF_RELEASED_TYPES: ",".join(out.released) or None,
            T.HANDOFF_WITHHELD_TYPES: ",".join(withheld_types) or None})
        record = {"handoff_id": out.id, "destination": destination, "decision": out.decision, "code": out.code,
                  "released": out.released, "withheld": out.withheld, "trigger": trigger}
        self.engine.record(Decision("handoff", destination, "control", out.decision, out.reason, meta=record))
        self.handoffs.append(record)
        if out.denied:
            span.set_attributes({T.HANDOFF_DELIVERY: "denied"})
            span.end(result=self.fallback, error=out.reason, error_type=out.code or "denied")
            return self.fallback

        dest = out.destination
        connector, tool = dest.delivery_tool()
        payload = {
            # the run that raised it: the destination sends it back with each event, and a reply must (D10)
            "handoff_id": out.id, "run_id": self.run_id, "session_id": self.customer_session_id or self.session_id,
            "trace_id": self.recorder.trace_id,
            "destination": dest.id, "channel": dest.channel, "traffic": self.traffic,
            # the model's words, with what it wrote in clear but may not go redacted, and each released type's
            # placeholder filled from the customer's message
            "reason": restore_released(find_pii(reason or "", withheld_types)[0] if withheld_types else reason,
                                       self.raw_input, out.released),
            "summary": restore_released(find_pii(summary or "", withheld_types)[0] if withheld_types else summary,
                                        self.raw_input, out.released),
            "conversation": out.text,
        }
        delivery, error, ref = "delivered", None, None
        try:
            with self.runtime.sf() as session:
                row = connector_mod.get_by_name(session, connector)
                target = connector_mod.ConnectorTarget.from_row(row) if row is not None else None
            if target is None or not target.enabled or tool not in target.tools:
                raise connector_mod.ConnectorError(f"connector '{connector}' tool '{tool}' is not available")
            result = await connector_mod.call_tool(target, tool, payload)
            if self.engine.has("post_tool"):
                result = self.engine.check("post_tool", result)
            ref = external_ref(result)
        except connector_mod.ConnectorError as exc:
            delivery, error = "delivery_failed", str(exc)
        except Exception as exc:  # noqa: BLE001 - a failed delivery ends the turn with the fallback, visibly
            log.warning("hand-off %s delivery failed: %s", out.id, exc)
            delivery, error = "delivery_failed", str(exc) or type(exc).__name__
        with self.runtime.sf() as session:
            row = session.get(HumanHandoff, out.id)
            row.delivery, row.delivery_error, row.external_ref = delivery, error, ref
            session.commit()
        record.update(delivery=delivery, external_ref=ref, delivery_error=error)
        span.set_attributes({T.HANDOFF_DELIVERY: delivery, T.HANDOFF_EXTERNAL_REF: ref})
        if delivery != "delivered":
            span.end(result=self.fallback, error=error, error_type="delivery_failed")
            return self.fallback
        reply = dest.customer_reply or DEFAULT_REPLY.format(channel=dest.channel)
        span.end(result=reply)
        return reply
