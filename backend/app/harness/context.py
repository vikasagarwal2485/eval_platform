"""`RunContext`: the single chokepoint of a hosted turn (design.md D1, "Architecture").

Drivers never touch the gateway, a connector, another agent or the database directly. Every model call goes through
`chat` (budget check, `pre_model` policies, the agent's own gateway group with its scoped key, actual-usage budget
check), every tool call through `tool` (spec + connector allowlist + org allowance, `pre_tool`/`post_tool` policies,
the tool-call budget, the connector's timeout), every hand-off through `handoff` (depth budget, then a governed child
invocation of the target under its own identity), and the custom-kind classifier through `classify`. That is what
makes the policies, budgets and governed tool access impossible to bypass from a spec.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

import httpx

from app.core.cost import compute_cost
from app.harness import connectors as connector_mod
from app.harness import telemetry as T
from app.harness.budgets import BudgetExceeded, BudgetMeter
from app.harness.model_client import ChatResult, GatewayModelClient
from app.harness.org_policy import OrgBaseline
from app.harness.policies import Decision, HookResult, PolicyDenied, PolicyEngine
from app.harness.recorder import TurnRecorder
from app.harness.spec import AgentSpec, TieredSlot, tier_key
from app.harness.tiering.selection import (
    CeilingExhausted,
    TierChoice,
    choose_tier,
    estimate_call_cost,
    estimate_prompt_tokens,
)
from app.schemas import declared_model_ref


class DriverError(RuntimeError):
    """A step failed in a way that ends the turn with status `error` (the message names the failure)."""


class ToolRefused(DriverError):
    """A tool call the runtime refused before it reached the connector (recorded as a deny decision)."""


class HandoffFailed(DriverError):
    pass


@dataclass(frozen=True)
class SlotRoute:
    group: str
    fallback_group: str | None


@dataclass
class HandoffResult:
    target_name: str
    output: str
    run_id: str | None
    status: str
    models: list[str] = field(default_factory=list)  # the models that wrote the target's answer


@dataclass
class RunContext:
    spec: AgentSpec
    agent_id: int
    agent_name: str
    run_id: str
    input: str
    system_prompt: str | None
    history: list[dict]
    depth: int
    traffic: str
    recorder: TurnRecorder
    engine: PolicyEngine
    meter: BudgetMeter
    model_client: GatewayModelClient
    org: OrgBaseline
    routes: dict[str, SlotRoute]
    connectors: dict[str, connector_mod.ConnectorTarget]
    classifier_endpoints: dict[str, dict]
    handoff_fn: Callable[..., Awaitable[HandoffResult]] | None = None
    handoff_targets: dict[str, str] = field(default_factory=dict)  # kind -> registered name
    classifier_transport: httpx.AsyncBaseTransport | None = None
    # add-classifier-improvement-loop (design.md D10): the routing classifier's combined bundle version, when reported
    classifier_version: str | None = None
    child_run_ids: list[str] = field(default_factory=list)
    # add-tiered-model-routing (design.md D4): the run's difficulty and where it came from (`router`, `estimator`,
    # `forced`, or None), a forced tier (test mode only), and the signal a difficulty-emitting router passes on.
    difficulty: float | None = None
    difficulty_source: str | None = None
    force_tier: str | None = None
    route_signal: dict | None = None
    difficulty_only: bool = False
    # The per-turn tier cost ceiling (None = none), recent per-(slot, tier) call history for its estimate, and one
    # entry per tiered call of this run (design.md D5, D6).
    ceiling: float | None = None
    tier_history: dict[str, list[dict]] = field(default_factory=dict)
    tier_choices: list[dict] = field(default_factory=list)
    # add-harness-task-catalog: the catalog a catalog router resolves by (its name, version and hash in
    # `catalog_meta`), and what the turn records in the ledger's `routing_signal` (design.md D9).
    catalog: Any = None
    catalog_meta: dict | None = None
    routing_record: dict | None = None
    # add-classification-aware-model-routing (design.md D2, D3): the request's data classification, the provider tags
    # of every declared key (and `<key>#fallback` for a gateway fallback), and the baseline version in force.
    data_classification: str = "internal"
    provider_tags: dict[str, set] | None = None
    baseline_version: int | None = None
    _restricted_fallbacks: set = field(default_factory=set)
    # add-shared-control-plane (design.md D2, D9): one entry per decided call, written to the control ledger at the
    # end of the run, so hosted and external decisions sit in one ledger.
    control_log: list[dict] = field(default_factory=list)
    # add-human-handoff-ledger (design.md D3, D5): the turn's raw input, held in memory only for a hand-off's payload
    # (the stored input is the redacted one); the runtime's escalation closure; a hand-off the routing model asked
    # for; and the hand-offs of this run.
    escalate_fn: Callable[..., Awaitable[str]] | None = None
    handoffs: list[dict] = field(default_factory=list)

    # ---------------------------------------------------------------- models
    # ---------------------------------------------------------------- provider allowance (design.md D2, D3)
    def key_allowed(self, key: str) -> bool:
        if self.provider_tags is None:
            return True  # no plan-time tags (unit contexts): nothing to enforce
        from app.harness.classification import tags_allowed

        return tags_allowed(self.org, self.data_classification, self.provider_tags.get(key))

    def slot_allowed(self, slot: str) -> bool:
        """For a slot (any tier of a tiered one) or an implicit key (an inline policy fallback, a shadow)."""
        entry = self.spec.models.get(slot)
        if isinstance(entry, TieredSlot):
            return any(self.key_allowed(tier_key(slot, t)) for t in entry.ordered_tiers())
        return self.key_allowed(slot)

    def _model_of(self, key: str) -> str | None:
        """The model reference behind a slot or an implicit key (None for a tiered slot)."""
        for _path, k, entry in self.spec.model_entries():
            if k == key and not isinstance(self.spec.models.get(key), TieredSlot):
                return declared_model_ref(entry)
        return None

    def _provider_decision(self, decision: str, reason: str, **meta) -> Decision:
        from app.control.decide import provider_record

        d = provider_record(decision, reason, classification=self.data_classification,
                            baseline_version=self.baseline_version, **meta)
        self.engine.record(d)
        return d

    def _decide(self, slot: str, messages: list[dict], *, log: bool = False, **kw):
        """The shared control-plane decision for one call of `slot` (add-shared-control-plane D2): the same rules an
        external agent's call goes through at the gateway."""
        from app.control.decide import decide

        d = decide(slot, messages, classification=self.data_classification, allowed=self.slot_allowed,
                   fallback_key=self.spec.policy_fallback_key, model_of=self._model_of, engine=self.engine,
                   baseline_version=self.baseline_version, **kw)
        if log:
            self._log(d, slot)
        return d

    def _log(self, d, slot: str) -> None:
        """One ledger entry per call actually decided (a model or classifier call, not a slot check)."""
        self.control_log.append({
            "group": d.key or slot, "model": self._model_of(d.key) if d.key else self._model_of(slot),
            "decision": d.decision, "code": d.code, "reason": d.reason,
            "records": [r.as_dict() for r in d.records]})

    def resolve_slot(self, slot: str) -> tuple[str, str | None]:
        """The slot to call for `slot` under this request's classification, and the model it replaced (if any): the
        slot itself when its provider (or, for a tiered slot, any tier's) is allowed; else its policy fallback when
        that is allowed (recorded `substitute`); else the call is refused (recorded `deny`) - nothing is sent."""
        d = self._decide(slot, [], hooks=())
        if not d.allowed:
            raise PolicyDenied(d.denial)
        return d.key, d.substituted_from

    async def chat(
        self,
        slot: str,
        messages: list[dict],
        *,
        tools: list[dict] | None = None,
        tool_choice: Any = None,
    ) -> ChatResult:
        d = self._decide(slot, messages, between=self.meter.before_llm_call, log=True)
        if not d.allowed:
            raise PolicyDenied(d.denial)
        slot, substituted_from, outgoing = d.key, d.substituted_from, d.messages
        entry = self.spec.models.get(slot)  # None for an implicit key (an inline policy fallback, a shadow)
        choice: TierChoice | None = None
        if isinstance(entry, TieredSlot):
            choice = self._choose_tier(slot, entry, outgoing)
            key = tier_key(slot, choice.used)
        else:
            key = slot
        route = self.routes.get(key)
        if route is None:
            raise DriverError(f"model slot '{slot}' has no gateway group")
        fallback_group = route.fallback_group
        if fallback_group is not None and not self.key_allowed(f"{key}#fallback"):
            # design.md D3: a gateway fallback on a disallowed provider is dropped for this call
            fallback_group = None
            if key not in self._restricted_fallbacks:
                self._restricted_fallbacks.add(key)
                self._provider_decision("restrict_fallback", f"the gateway fallback of '{key}' is not allowed for "
                                        f"{self.data_classification} data; calling without it", from_slot=key)
        result = await self.model_client.chat(
            route.group, outgoing, fallback_group=fallback_group, tools=tools, tool_choice=tool_choice
        )
        result.sent_messages = [dict(m) for m in outgoing]  # after `pre_model`: what the model actually received
        if substituted_from is not None:
            result.harness_attributes = {**(result.harness_attributes or {}), T.HARNESS_SUBSTITUTED_FROM: substituted_from}
        cost = compute_cost(result.model, result.prompt_tokens, result.completion_tokens)
        self.meter.after_llm_call(result.prompt_tokens, result.completion_tokens, cost)
        if choice is not None:
            result.harness_attributes = {
                **(result.harness_attributes or {}),
                T.HARNESS_TIER_SLOT: slot,
                T.HARNESS_TIER_SELECTED: choice.selected,
                T.HARNESS_TIER_USED: choice.used,
                T.HARNESS_TIER_DIFFICULTY: choice.difficulty,
                T.HARNESS_TIER_DIFFICULTY_SOURCE: choice.source,
                T.HARNESS_TIER_STEPDOWN_REASON: choice.stepdown_reason,
            }
            self.tier_choices.append({
                **choice.as_dict(), "model": result.model, "prompt_tokens": result.prompt_tokens,
                "completion_tokens": result.completion_tokens, "cost": cost,
            })
        return result

    def _choose_tier(self, slot: str, entry: TieredSlot, messages: list[dict]) -> TierChoice:
        remaining = None if self.ceiling is None else self.ceiling - (self.meter.usage.cost or 0.0)
        prompt_tokens = estimate_prompt_tokens(messages)
        expected = self.spec.tiering.expected_completion_tokens if self.spec.tiering is not None else 512

        def estimate(tier: str) -> float | None:
            ref = declared_model_ref(entry.tiers[tier])  # type: ignore[index]
            return estimate_call_cost(ref, prompt_tokens, expected, self.tier_history.get(tier_key(slot, tier)))

        try:
            return choose_tier(
                slot, entry, difficulty=self.difficulty, source=self.difficulty_source or "default",
                forced_tier=self.force_tier, remaining=remaining, estimate=estimate,
                allowed=lambda tier: self.key_allowed(tier_key(slot, tier)),
            )
        except CeilingExhausted as exc:
            raise BudgetExceeded("max_cost_per_turn_usd", self.ceiling, self.meter.usage.cost or 0.0) from exc

    def post_model(self, text: str, *, retry_allowed: bool = False) -> HookResult:
        return self.engine.run("post_model", text, retry_allowed=retry_allowed)

    # ---------------------------------------------------------------- tools
    def _refuse(self, reason: str, *, policy_id: str) -> ToolRefused:
        self.engine.record(Decision("pre_tool", policy_id, "runtime", "deny", reason))
        return ToolRefused(reason)

    async def tool(
        self,
        connector: str,
        tool: str,
        arguments: dict[str, Any],
        *,
        record: bool = True,
        span_name: str | None = None,
        description: str | None = None,
    ) -> str:
        """Calls `tool` on `connector` through every check, records a tool span (unless the caller records the call
        as part of its own span, as the router does for its rules lookup), and returns the tool's text result.

        The span is the SDK's (`AgentClient.tool`): tool `<connector>.<tool>` (e.g. `kb-search.search`), type
        `extension` (an MCP server the runtime calls), with the connector in `control.connector`."""
        declared = {c.name: set(c.tools) for c in self.spec.connectors}
        if connector not in declared or tool not in declared[connector]:
            raise self._refuse(f"tool '{tool}' of connector '{connector}' is not declared by this spec",
                               policy_id="spec_tools")
        target = self.connectors.get(connector)
        if target is None:
            raise self._refuse(f"connector '{connector}' is not registered", policy_id="connector_registry")
        if not target.enabled:
            raise DriverError(f"connector '{connector}' is disabled")
        if tool not in target.tools:
            raise self._refuse(f"tool '{tool}' is not on connector '{connector}'s allowlist",
                               policy_id="connector_allowlist")
        if not self.org.connector_allowed(connector):
            raise self._refuse(f"connector '{connector}' is not allowed by the org baseline", policy_id="org_connectors")

        args = self.engine.check_value("pre_tool", arguments)
        self.meter.before_tool_call()
        started = _now()
        try:
            result = await connector_mod.call_tool(target, tool, args)
        except connector_mod.ConnectorError as exc:
            self.meter.after_tool_call()
            if record:
                self.recorder.tool_call(name=span_name or f"{connector}.{tool}", args=args, error=str(exc),
                                        started_at=started, ended_at=_now(), description=description,
                                        tool_type="extension", connector=connector,
                                        error_type=type(exc).__name__)
            raise DriverError(str(exc)) from None
        self.meter.after_tool_call()
        result = self.engine.check("post_tool", result) if self.engine.has("post_tool") else result
        if record:
            self.recorder.tool_call(name=span_name or f"{connector}.{tool}", args=args, result=result,
                                    started_at=started, ended_at=_now(), description=description,
                                    tool_type="extension", connector=connector)
        return result

    # ---------------------------------------------------------------- classifier (custom-kind model slot)
    async def classify(self, slot: str, text: str, *, timeout_s: float = 30.0) -> tuple[dict, str]:
        """POSTs `{"text": ...}` to the custom-kind classifier's `/classify` (exactly the script's call) and returns
        `(results, endpoint)`. Exempt from the gateway: a custom-kind model has no gateway group (design.md D8)."""
        d = self._decide(slot, [], hooks=(), log=True)
        if not d.allowed:
            raise PolicyDenied(d.denial)
        slot = d.key
        endpoint = self.classifier_endpoints.get(slot)
        if not endpoint or not endpoint.get("base_url"):
            raise DriverError(f"model slot '{slot}' does not resolve to a custom-kind classifier endpoint")
        base_url = endpoint["base_url"].rstrip("/")
        try:
            async with httpx.AsyncClient(timeout=timeout_s, transport=self.classifier_transport) as client:
                resp = await client.post(f"{base_url}/classify", json={"text": text})
                resp.raise_for_status()
                return resp.json()["results"], base_url
        except (httpx.HTTPError, KeyError, ValueError) as exc:
            raise DriverError(f"the classifier at {base_url} failed: {exc}") from None

    # ---------------------------------------------------------------- human hand-offs (add-human-handoff-ledger)
    def handoff_tool(self) -> dict | None:
        """The `handoff_to_human` tool to offer this turn's model, or None when the spec does not offer it."""
        esc = self.spec.escalation
        if esc is None or not esc.tool or self.escalate_fn is None:
            return None
        if self.meter.limits.get("max_tool_calls") == 0:
            return None  # the call counts as a tool call, so a turn with no tool budget could never make it
        return handoff_tool_schema(esc.destinations)

    async def escalate(self, destination: str, *, reason: str, summary: str = "", trigger: str = "tool") -> str:
        """Hands the conversation to a person (decided by the control plane, delivered by the runtime) and returns
        the reply that ends the turn. A model's `handoff_to_human` call counts as a tool call."""
        if self.escalate_fn is None:
            raise DriverError("hand-offs to a person are not available in this context")
        if trigger == "tool":
            self.meter.before_tool_call()
            self.meter.after_tool_call()
        return await self.escalate_fn(destination, reason=reason, summary=summary, trigger=trigger)

    def handoff_call(self, result) -> dict | None:
        """The model's `handoff_to_human` call in `result` (structured or written out as text), or None."""
        if self.handoff_tool() is None:
            return None
        from app.harness.drivers.router import first_route_call

        call = first_route_call(result, HANDOFF_TOOL)
        if call is None:
            return None
        args = call.get("args") or {}
        if not args.get("destination"):
            return None  # e.g. a bare `{"classification": ...}` reply, which the shared parser accepts for any tool
        return {"destination": str(args["destination"]), "reason": str(args.get("reason") or ""),
                "summary": str(args.get("summary") or "")}

    # ---------------------------------------------------------------- hand-offs
    async def handoff(self, kind: str, *, signal: dict | None = None, trace_parent=None) -> HandoffResult:
        """Runs the hand-off target of `kind` on this turn's input; `trace_parent` (the hand-off tool span's context)
        nests the target's turn inside the caller's trace."""
        self.meter.check_handoff_depth(self.depth + 1)
        if self.handoff_fn is None:
            raise HandoffFailed("hand-offs are not available in this context")
        result = await self.handoff_fn(kind, self.input, signal=signal, trace_parent=trace_parent)
        if result.run_id:
            self.child_run_ids.append(result.run_id)
        # the target wrote this turn's answer: its models are this turn's too, so an evaluator that is one of them is
        # never allowed to judge it, and a turn the classifier routed without a model call is still evaluated
        self.recorder.add_models(result.models)
        return result


HANDOFF_TOOL = "handoff_to_human"


def handoff_tool_schema(destinations: list[str]) -> dict:
    """The built-in `handoff_to_human` function tool (design.md D5): a destination from the spec, a reason and a
    summary a person can act on without asking the customer again."""
    return {"type": "function", "function": {
        "name": HANDOFF_TOOL,
        "description": ("Escalate this conversation to a person when you cannot or should not resolve it yourself - "
                        "a complaint, a dispute, an account change you cannot make, or a request for a human. A "
                        "person picks it up and follows up with the customer."),
        "parameters": {"type": "object", "properties": {
            "destination": {"type": "string", "enum": list(destinations),
                            "description": "Which team or channel should pick it up."},
            "reason": {"type": "string", "description": "Why this needs a person, in one sentence."},
            "summary": {"type": "string", "description": ("What the person needs to act without asking the "
                                                          "customer again: the problem and every relevant detail.")},
        }, "required": ["destination", "reason", "summary"]}}}


def _now() -> str:
    from datetime import UTC, datetime

    return datetime.now(UTC).isoformat()


def dumps_decision(decision: dict) -> str:
    """The routing decision as the script records it on the `routing` span (`json.dumps(decision)`)."""
    return json.dumps(decision)
