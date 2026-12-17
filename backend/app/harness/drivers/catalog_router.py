"""Catalog rules for the router driver (spec `agent-harness-catalog-routing`; design.md D5-D9).

    classify      the classifier slot: a custom-kind model (`/classify`, translated through the catalog's signal
                  maps) or a chat model (one forced `classify_request` call generated from the catalog)
    complete      a forced `route_request` routing call for whatever is still missing, then the heuristic
    resolve       guards -> intent -> override by band -> kind_map -> default (`catalog.resolve`)
    shadow        the optional shadow classifier, measured on the same input and recorded, never used
    act           short-circuit, hand off (with difficulty, intent and domain) or fail with the catalog default

Which kind of classifier produced the signal never changes how it is resolved.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from urllib.parse import urlsplit

from app.harness import classifier_versions
from app.harness import telemetry as T
from app.harness.budgets import BudgetExceeded
from app.harness.catalog import prompts, signal
from app.harness.catalog.resolve import resolve
from app.harness.context import DriverError, HandoffFailed, RunContext
from app.harness.drivers.router import (
    CLASSIFY_DESCRIPTION,
    SHORT_CIRCUIT_DESCRIPTION,
    NoRouteMatched,
    RoutingToolNotCalled,
    _add_usage,
    first_route_call,
    heuristic_difficulty,
)
from app.harness.model_client import ChatResult, GatewayError
from app.harness.spec import RouterDriver
from app.schemas import declared_model_ref

ROUTE_DESCRIPTION = "Resolves the request's catalog signal to a guard, a hand-off kind or the catalog default"


def _is_custom(ctx: RunContext, slot: str) -> bool:
    return slot in ctx.classifier_endpoints


def _model_ref(ctx: RunContext, slot: str) -> str | None:
    """The model reference behind a slot or an implicit key (an inline policy fallback, a model-reference shadow)."""
    for _path, key, entry in ctx.spec.model_entries():
        if key == slot:
            try:
                return declared_model_ref(entry)
            except (KeyError, TypeError):
                return None
    return None


async def _forced_call(ctx: RunContext, slot: str, messages: list[dict], tool: dict, *, attempts: int,
                       retry_prompt: str) -> tuple[ChatResult, dict | None, dict]:
    name = tool["function"]["name"]
    tool_choice = {"type": "function", "function": {"name": name}}
    usage: dict = {"prompt_tokens": None, "completion_tokens": None}
    result: ChatResult | None = None
    call = None
    for attempt in range(attempts):
        try:
            result = await ctx.chat(slot, messages, tools=[tool], tool_choice=tool_choice)
        except GatewayError as exc:
            raise DriverError(str(exc)) from None
        _add_usage(usage, result)
        call = first_route_call(result, name)
        if call is not None:
            break
        if attempt + 1 < attempts:
            messages = [*messages, {"role": "assistant", "content": result.content or ""},
                        {"role": "user", "content": retry_prompt}]
    return result, call, usage  # type: ignore[return-value]


async def classify_with(ctx: RunContext, slot: str, *, span_kind: str) -> dict:
    """One classifier's signal for the input (custom-kind or chat model), with its spans recorded. The slot is first
    resolved against the request's data classification (add-classification-aware-model-routing, design.md D3): a
    disallowed classifier is replaced by its policy fallback - a chat model by the local custom-kind one, or the
    reverse - before deciding how to call it."""
    cat = ctx.catalog
    slot, _ = ctx.resolve_slot(slot)
    if _is_custom(ctx, slot):
        started = datetime.now(UTC).isoformat()
        results, endpoint = await ctx.classify(slot, ctx.input)
        model = _model_ref(ctx, slot)
        sig = signal.from_custom(cat, results, model=model)
        version = classifier_versions.combined(
            await classifier_versions.head_versions(endpoint, transport=ctx.classifier_transport),
            sorted({m.head for m in cat.signals}))
        if span_kind == "classify":
            ctx.classifier_version = version
        # the classifier service is an external API (`extension`); `gen_ai.request.model` names its model, and the
        # endpoint it answered from is `server.address` / `server.port`
        ctx.recorder.tool_call(name=span_kind, args={"text": ctx.input}, result=json.dumps(results),
                               model=model or endpoint, description=CLASSIFY_DESCRIPTION, started_at=started,
                               tool_type=T.TOOL_TYPE_EXTENSION, span_attributes=_server_attributes(endpoint),
                               attributes={T.HARNESS_CLASSIFIER_VERSION: version,
                                           **_classify_attributes(cat, sig, span_kind)})
        return sig
    messages = [{"role": "system", "content": prompts.classifier_instructions(cat)},
                {"role": "user", "content": f"Request:\n{ctx.input}"}]
    tool = prompts.classify_tool(cat)
    started = datetime.now(UTC).isoformat()  # the span covers the call (and its retry), so its latency is visible
    result, call, usage = await _forced_call(
        ctx, slot, messages, tool, attempts=2,
        retry_prompt=prompts.DEFAULT_RETRY_PROMPT.format(tool=prompts.CLASSIFY_TOOL))
    # no tool call: the completion call fills everything in
    sig = signal.empty() if call is None else signal.from_tool_args(
        cat, call.get("args") or {}, step="classify", model=_model_ref(ctx, slot), tool=prompts.CLASSIFY_TOOL)
    attrs = {**(result.harness_attributes or {}), **_classify_attributes(cat, sig, span_kind)}
    ctx.recorder.llm_call(model=result.model, output=json.dumps((call or {}).get("args") or {}),
                          prompt_tokens=usage.get("prompt_tokens"), completion_tokens=usage.get("completion_tokens"),
                          kind=span_kind, attributes=attrs or None, started_at=started,
                          input_messages=result.sent_messages)
    return sig


def _server_attributes(endpoint: str | None) -> dict:
    try:
        url = urlsplit(endpoint or "")
        return {T.SERVER_ADDRESS: url.hostname, T.SERVER_PORT: url.port} if url.hostname else {}
    except ValueError:
        return {}


def _classify_attributes(cat, sig: dict, span_kind: str) -> dict:
    """The classify span's verdict: `decided`, `needs_routing` (with each left dimension as `dimension:reason`) or
    `guarded`. Only the routing classifier's span carries it - a shadow never routes."""
    if span_kind != "classify":
        return {}
    if any(g.get("triggered") for g in sig["guards"].values()):
        outcome, left = "guarded", []
    else:
        left = signal.unresolved(cat, sig)
        outcome = "needs_routing" if left else "decided"
    return {T.HARNESS_CLASSIFY_OUTCOME: outcome, T.HARNESS_CLASSIFY_UNRESOLVED: left}


async def _complete(ctx: RunContext, driver: RouterDriver, sig: dict) -> dict:
    cat = ctx.catalog
    missing = signal.missing(cat, sig)
    if not missing:
        return sig
    extra = "\n\n".join(t for t in ((driver.routing.system_prompt if driver.routing else None), ctx.system_prompt) if t)
    known = {d: (sig[d] or {}).get("value") for d in ("intent", "domain", "difficulty") if sig[d] is not None}
    human = f"Request:\n{ctx.input}" + (f"\n\nAlready classified:\n{json.dumps(known)}" if known else "")
    messages = [{"role": "system", "content": prompts.routing_instructions(cat, missing, extra or None)},
                {"role": "user", "content": human}]
    tool = prompts.route_tool(cat, missing)
    attempts = driver.routing.max_attempts if driver.routing else 2
    retry = (driver.routing.retry_prompt if driver.routing
             else prompts.DEFAULT_RETRY_PROMPT.format(tool=prompts.ROUTE_TOOL))
    started = datetime.now(UTC).isoformat()
    result, call, usage = await _forced_call(ctx, driver.routing_model, messages, tool, attempts=attempts,
                                             retry_prompt=retry)
    ctx.recorder.llm_call(model=result.model, output=json.dumps((call or {}).get("args") or {}),
                          prompt_tokens=usage.get("prompt_tokens"), completion_tokens=usage.get("completion_tokens"),
                          kind="routing", attributes=result.harness_attributes or None, started_at=started,
                          input_messages=result.sent_messages)
    if call is None:
        if "intent" in missing:
            snippet = (result.content or "").strip()[:300]
            raise RoutingToolNotCalled(
                f"the routing model did not call {prompts.ROUTE_TOOL} after {attempts} attempt(s)"
                + (f"; it replied: {snippet!r}" if snippet else ""))
        return sig
    fill = signal.from_tool_args(cat, call.get("args") or {}, step="complete",
                                 model=_model_ref(ctx, driver.routing_model), tool=prompts.ROUTE_TOOL, fields=missing)
    return signal.prefer_fitting_domain(cat, signal.merge(sig, fill), sig, fill)


async def _shadow(ctx: RunContext, driver: RouterDriver) -> dict | None:
    shadow = ctx.spec.shadow_key()
    if shadow is None:
        return None
    out: dict = {"classifier": _model_ref(ctx, shadow)}
    if not ctx.slot_allowed(shadow):
        # design.md D5: a shadow exists only to be measured - never substituted, never sent where it may not go
        out["skipped"] = f"provider_not_allowed: not allowed for {ctx.data_classification} data"
        return out
    try:
        raw = await classify_with(ctx, shadow, span_kind="shadow_classify")
        out["signal"] = signal.finalize_shadow(ctx.catalog, raw)
    except BudgetExceeded as exc:
        out["skipped"] = f"budget: {exc}"
    except Exception as exc:  # noqa: BLE001 - a shadow never fails the turn
        out["error"] = str(exc)
    return out


def _route_attributes(decision: dict, meta: dict, sig: dict) -> dict:
    """Flat, filterable attributes (design.md D15): each dimension's value, method and model."""
    attrs = {
        T.HARNESS_ROUTE_INTENT: decision.get("intent"), T.HARNESS_ROUTE_DOMAIN: decision.get("domain"),
        T.HARNESS_ROUTE_BAND: decision.get("band"),
        T.HARNESS_ROUTE_KIND: decision.get("routed_kind") or decision.get("guard") or decision.get("action"),
        T.HARNESS_ROUTE_CATALOG_VERSION: meta.get("version"),
        T.HARNESS_ROUTE_DIFFICULTY: (sig.get("difficulty") or {}).get("value"),
    }
    for dim in ("intent", "domain", "difficulty"):
        prod = (sig.get(dim) or {}).get("producer") or {}
        attrs[f"harness.route.{dim}.method"] = prod.get("method")
        attrs[f"harness.route.{dim}.model"] = prod.get("model")
    return attrs


async def run_catalog(ctx: RunContext) -> str:
    driver = ctx.spec.driver
    assert isinstance(driver, RouterDriver)
    cat = ctx.catalog
    if cat is None:
        raise DriverError(f"task catalog '{driver.rules.catalog}' does not exist")  # type: ignore[union-attr]
    meta = dict(ctx.catalog_meta or {})

    raw = await classify_with(ctx, driver.classifier, span_kind="classify")
    own = signal.own_view(cat, raw)  # before completion can fill or rewrite anything
    # A guard the classifier already triggered short-circuits regardless of intent, so no routing call is spent on it.
    guarded = any(g.get("triggered") for g in raw["guards"].values())
    completed = raw if guarded else await _complete(ctx, driver, raw)
    final = signal.finalize(cat, completed, lambda: heuristic_difficulty(ctx.input))
    decision = resolve(cat, final, driver.kind_map)
    target_name = ctx.handoff_targets.get(decision.get("routed_kind")) if decision["action"] == "handoff" else None
    if target_name:
        decision["target_agent"] = target_name
    ctx.route_signal = {"difficulty": final["difficulty"]["value"], "source": final["difficulty"]["producer"]["method"],
                        "intent": decision.get("intent"), "domain": decision.get("domain")}
    if ctx.difficulty_only:
        ctx.routing_record = {"signal": final, "decision": decision, "catalog": meta,
                              "prompt_hash": prompts.prompt_hash(cat), "classifier": _model_ref(ctx, driver.classifier),
                              "classifier_signal": own, "classifier_version": ctx.classifier_version}
        return ""
    # a local rule lookup over the catalog: a `function` tool
    ctx.recorder.tool_call(name="route", args=final, result=json.dumps(decision), description=ROUTE_DESCRIPTION,
                           tool_type=T.TOOL_TYPE_FUNCTION, attributes=_route_attributes(decision, meta, final))
    shadow = await _shadow(ctx, driver)
    ctx.routing_record = {"signal": final, "shadow": shadow, "decision": decision, "catalog": meta,
                          "prompt_hash": prompts.prompt_hash(cat), "classifier": _model_ref(ctx, driver.classifier),
                          "classifier_signal": own, "classifier_version": ctx.classifier_version}
    return await _act(ctx, decision, meta)


async def _act(ctx: RunContext, decision: dict, meta: dict) -> str:
    """Short-circuit, hand off, or fail with the catalog default."""
    if decision["action"] == "short_circuit":
        ctx.recorder.tool_call(name="short_circuit", args=decision, result=decision["response"],
                               description=SHORT_CIRCUIT_DESCRIPTION)
        return decision["response"]
    if decision["action"] != "handoff":
        raise NoRouteMatched(f"no route for intent {decision.get('intent')!r} ({decision.get('reason')}) in catalog "
                             f"'{meta.get('name')}' v{meta.get('version')}")
    kind = decision["routed_kind"]
    if kind not in ctx.handoff_targets:
        raise DriverError(f"the catalog routes to kind '{kind}', but this router has no hand-off target of that kind")
    # GenAI `execute_tool` "agent as a tool" refinement: the span names the TARGET agent in `gen_ai.transfer.target.name`
    # (`gen_ai.agent.name` stays this router, the caller); its arguments are what the target receives besides the
    # request (the routing decision itself is on the `route` span). The target's turn runs inside this span, so the
    # router's trace shows the target's own model and tool calls, and the span lasts as long as the hand-off.
    target = ctx.handoff_targets[kind]
    span = ctx.recorder.start_tool(
        name=f"handoff_to_{kind}_agent", tool_type=T.TOOL_TYPE_EXTENSION, transfer_target=target,
        description=f"Hands the request to the hosted {kind} agent, which answers it as its own governed turn",
        args={"kind": kind, **{k: decision.get(k) for k in ("intent", "domain", "band", "difficulty")}})
    try:
        result = await ctx.handoff(kind, signal=ctx.route_signal, trace_parent=span.context)
    except HandoffFailed as exc:
        span.end(error=str(exc), error_type="handoff_failed")
        raise
    except BaseException as exc:
        span.end(error=str(exc) or type(exc).__name__, error_type=type(exc).__name__)
        raise
    span.end(result=result.output)
    return result.output
