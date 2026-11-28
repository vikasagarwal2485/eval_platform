"""The `router` driver (spec `agent-harness-runtime`, "The router driver classifies, routes through a forced tool call,
and acts"; design.md D9).

A verbatim port of `agents/classifier_router_agent.py`'s graph - classify -> route -> short_circuit | handoff |
no_match - with the static prompt texts moved into the spec (the reference spec carries the script's exact text).
Ported rather than imported, so the backend runtime never depends on the scripts' module layout or on LangChain;
the golden parity suite (`tests/harness/parity/`) is what keeps the two from drifting.

One recording detail follows the script exactly: the routing-rules lookup (the `resolve_route` connector tool, or
the inline rules) is recorded as part of the single `routing` span - whose output *is* the decision - rather than
as a span of its own, so the router's span sequence is the script's: `classify`, `routing`, then `short_circuit` or
`handoff_to_<kind>_agent`.
"""

from __future__ import annotations

import json
import re
from typing import Any

from app.harness import telemetry as T
from app.harness.context import DriverError, HandoffFailed, RunContext
from app.harness.model_client import ChatResult, GatewayError
from app.harness.spec import ConnectorRules, InlineRules, RouterDriver

COMPLEXITY_LABELS = ("simple", "reasoning")
CLASSIFY_DESCRIPTION = "Multi-task text classifier resolving the problem to per-task labels/probabilities"
SHORT_CIRCUIT_DESCRIPTION = "Answers directly from the routing decision, without handing off to another agent"


class RoutingToolNotCalled(DriverError):
    pass


class NoRouteMatched(DriverError):
    pass


# ------------------------------------------------------------------ the resolve_route tool schema
DIFFICULTY_DESCRIPTION = (
    "How hard the problem is to answer well, from 0 (a greeting or one-fact lookup) to 1 (a long multi-step proof, "
    "plan or analysis). Use around 0.2 for simple questions, 0.5 for short multi-step ones and 0.8 or more for hard "
    "ones."
)


def resolve_route_tool_schema(tool_name: str, *, emit_difficulty: bool = False) -> dict:
    schema = _base_tool_schema(tool_name)
    if emit_difficulty:
        # add-tiered-model-routing (design.md D3): one optional extra argument on the call the router already makes.
        schema["function"]["parameters"]["properties"]["difficulty"] = {
            "type": "number", "minimum": 0, "maximum": 1, "description": DIFFICULTY_DESCRIPTION,
        }
    return schema


def _base_tool_schema(tool_name: str) -> dict:
    return {
        "type": "function",
        "function": {
            "name": tool_name,
            "description": "Resolve a context-classifier result to a concrete downstream routing action.",
            "parameters": {
                "type": "object",
                "properties": {
                    "classification": {"type": "object"},
                    "complexity": {
                        "type": "string",
                        "enum": list(COMPLEXITY_LABELS),
                        "description": "'simple' for a factual lookup, definition, greeting or short "
                        "conversational question answerable in one step; 'reasoning' for math, logic, "
                        "code, multi-step analysis, planning or comparisons.",
                    },
                },
                "required": ["classification", "complexity"],
            },
        },
    }


# ------------------------------------------------------------------ heuristic complexity (verbatim port)
_REASONING_CUES = re.compile(
    r"\b(prove|proof|derive|calculate|compute|solve|evaluate|integral|derivative|equation|simplify|"
    r"step[- ]by[- ]step|explain why|why does|why do|how many|how much|compare|contrast|analy[sz]e|"
    r"plan|design|optimi[sz]e|algorithm|code|program|function|debug|implement|puzzle|riddle|"
    r"probability|estimate|trade-?offs?|pros and cons)\b",
    re.IGNORECASE,
)
_MATH_EXPR = re.compile(r"\d\s*[-+*/^=×÷]\s*\d|\d\s*x\b|\bx\s*\^")


def heuristic_complexity(problem: str) -> str:
    text = problem.strip()
    if len(text) > 280 or text.count("?") > 1 or _MATH_EXPR.search(text) or _REASONING_CUES.search(text):
        return "reasoning"
    return "simple"


def heuristic_difficulty(problem: str) -> float:
    """A deterministic 0-1 difficulty from the same features as `heuristic_complexity` (design.md D3): a `simple`
    input scores in [0.1, 0.4] by length, a `reasoning` input in [0.55, 0.9] by how many reasoning features it has."""
    text = problem.strip()
    features = sum(
        bool(x) for x in (len(text) > 280, text.count("?") > 1, _MATH_EXPR.search(text), _REASONING_CUES.search(text))
    )
    if features == 0:
        return round(0.1 + 0.3 * min(len(text), 280) / 280, 4)
    return round(0.55 + 0.35 * (features - 1) / 3, 4)


def resolve_difficulty(args: dict, problem: str) -> tuple[float, str]:
    """The routing call's `difficulty` when it is a number in [0, 1], else the heuristic's (spec "A garbled score
    falls back to the heuristic")."""
    value = args.get("difficulty")
    if isinstance(value, str):
        try:
            value = float(value)
        except ValueError:
            value = None
    if isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value <= 1:
        return float(value), "routing_llm"
    return heuristic_difficulty(problem), "heuristic"


def merge_complexity(classification: dict, args: dict, problem: str) -> dict:
    """The routing model's `complexity` judgement (or, when omitted/garbled, the heuristic's) added as one more
    classifier-shaped task, with its `source` recorded."""
    complexity = args.get("complexity")
    source = "routing_llm"
    if complexity not in COMPLEXITY_LABELS:
        complexity, source = heuristic_complexity(problem), "heuristic"
    return {**classification, "complexity": {"label": complexity, "confidence": 1.0, "source": source}}


# ------------------------------------------------------------------ inline rules (port of harness.connectors.routing_mcp.server.resolve)
def resolve_inline(classification: dict[str, dict], rules: list[dict], default: dict) -> dict[str, Any]:
    for rule in rules:
        task_result = classification.get(rule["task"])
        if task_result is None:
            continue
        label = task_result.get("label")
        if rule["label"] != "*" and rule["label"] != label:
            continue
        min_confidence = rule.get("min_confidence")
        if min_confidence is not None and task_result.get("confidence", 0) < min_confidence:
            continue
        return {k: v for k, v in rule.items() if k not in ("task", "label", "min_confidence") and v is not None}
    return dict(default or {"action": "error"})


# ------------------------------------------------------------------ text recovery (verbatim port)
_THINK_RE = re.compile(r"<think>.*?</think>", re.DOTALL)
_TOOL_CALL_TAG_RE = re.compile(r"<tool_call>\s*(.*?)\s*(?:</tool_call>|$)", re.DOTALL)
_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL)


def _parse_json_object(text: str):
    text = text.strip()
    try:
        return json.loads(text)
    except (json.JSONDecodeError, ValueError):
        pass
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        return None
    try:
        return json.loads(text[start : end + 1])
    except (json.JSONDecodeError, ValueError):
        return None


def first_route_call(result: ChatResult, tool_name: str) -> dict | None:
    """The first `tool_name` call - structured, or written out as text (`<tool_call>` tags, a fenced JSON block, a
    bare JSON object, or a bare `{"classification": ...}`). Returns `{"name", "args"}` or None."""
    for tc in result.tool_calls:
        if tc.name == tool_name:
            return {"name": tc.name, "args": tc.args}
    text = _THINK_RE.sub("", result.content or "")
    candidates = [*_TOOL_CALL_TAG_RE.findall(text), *_FENCE_RE.findall(text), text]
    for candidate in candidates:
        obj = _parse_json_object(candidate)
        if not isinstance(obj, dict):
            continue
        if obj.get("name") == tool_name:
            args = obj.get("arguments", obj.get("parameters", obj.get("args", {})))
            if isinstance(args, str):
                args = _parse_json_object(args) or {}
            return {"name": tool_name, "args": args if isinstance(args, dict) else {}}
        if set(obj) == {"classification"}:
            return {"name": tool_name, "args": obj}
    return None


def routing_system_prompt(contract: str, extra: str | None) -> str:
    if not extra or extra.strip() == contract:
        return contract
    return f"{contract}\n\nAdditional instructions:\n{extra}"


def _add_usage(total: dict, result: ChatResult) -> None:
    for key, value in (("prompt_tokens", result.prompt_tokens), ("completion_tokens", result.completion_tokens)):
        if value is not None:
            total[key] = (total.get(key) or 0) + value


# ------------------------------------------------------------------ the driver
async def _route(ctx: RunContext, driver: RouterDriver, classification: dict) -> dict:
    tool_name = driver.rules.tool if isinstance(driver.rules, ConnectorRules) else "resolve_route"
    human = f"Problem:\n{ctx.input}\n\nClassifier result:\n{json.dumps(classification)}"
    messages = [
        {"role": "system", "content": routing_system_prompt(driver.routing.system_prompt, ctx.system_prompt)},
        {"role": "user", "content": human},
    ]
    tools = [resolve_route_tool_schema(tool_name, emit_difficulty=driver.emit_difficulty)]
    tool_choice = {"type": "function", "function": {"name": tool_name}}
    usage: dict = {"prompt_tokens": None, "completion_tokens": None}
    result: ChatResult | None = None
    call = None
    for attempt in range(driver.routing.max_attempts):
        try:
            result = await ctx.chat(driver.routing_model, messages, tools=tools, tool_choice=tool_choice)
        except GatewayError as exc:
            raise DriverError(str(exc)) from None
        _add_usage(usage, result)
        call = first_route_call(result, tool_name)
        if call is not None:
            break
        if attempt + 1 < driver.routing.max_attempts:
            messages = [
                *messages,
                {"role": "assistant", "content": result.content or ""},
                {"role": "user", "content": driver.routing.retry_prompt},
            ]
    if call is None:
        snippet = (result.content if result else "").strip()[:300]
        raise RoutingToolNotCalled(
            f"the routing model did not call {tool_name} after {driver.routing.max_attempts} attempt(s)"
            + (f"; it replied: {snippet!r}" if snippet else "")
        )
    args = call.get("args") or {}
    tool_input = args.get("classification")
    if not isinstance(tool_input, dict) or not tool_input:
        tool_input = classification
    tool_input = merge_complexity(tool_input, args, ctx.input)
    attributes = None
    if driver.emit_difficulty:
        difficulty, source = resolve_difficulty(args, ctx.input)
        ctx.route_signal = {"difficulty": difficulty, "source": source}
        attributes = {T.HARNESS_DIFFICULTY: difficulty, T.HARNESS_DIFFICULTY_SOURCE: source}
    if ctx.difficulty_only:
        # A tier sweep's rating of a case (design.md D7): the routing call only - no rules lookup, no hand-off.
        ctx.recorder.llm_call(model=result.model, output="", prompt_tokens=usage.get("prompt_tokens"),
                              completion_tokens=usage.get("completion_tokens"), kind="routing", attributes=attributes)
        return {"action": "difficulty_only"}

    if isinstance(driver.rules, InlineRules):
        decision = resolve_inline(
            tool_input, [r.model_dump() for r in driver.rules.inline], driver.rules.default.model_dump()
        )
    else:
        text = await ctx.tool(driver.rules.connector, driver.rules.tool, {"classification": tool_input}, record=False)
        try:
            decision = json.loads(text)
        except json.JSONDecodeError:
            raise DriverError(f"the routing tool returned something that is not a JSON decision: {text[:200]!r}") from None
        if not isinstance(decision, dict):
            raise DriverError("the routing tool's decision is not a JSON object")

    attributes = {**(result.harness_attributes or {}), **(attributes or {})} or None
    ctx.recorder.llm_call(
        model=result.model,
        output=json.dumps(decision),
        prompt_tokens=usage.get("prompt_tokens"),
        completion_tokens=usage.get("completion_tokens"),
        kind="routing",
        attributes=attributes,
    )
    return decision


async def run(ctx: RunContext) -> str:
    driver = ctx.spec.driver
    assert isinstance(driver, RouterDriver)
    if driver.uses_catalog():
        from app.harness.drivers.catalog_router import run_catalog

        return await run_catalog(ctx)

    # classify - the custom-kind context classifier, recorded as a `classify` tool span naming its endpoint
    classification, endpoint = await ctx.classify(driver.classifier, ctx.input)
    ctx.recorder.tool_call(
        name="classify", args={"text": ctx.input}, result=json.dumps(classification), model=endpoint,
        description=CLASSIFY_DESCRIPTION,
    )

    decision = await _route(ctx, driver, classification)
    action = decision.get("action")
    if action == "difficulty_only":
        return ""

    if action == "short_circuit":
        final = decision.get("response", "")
        ctx.recorder.tool_call(name="short_circuit", args=decision, result=final, description=SHORT_CIRCUIT_DESCRIPTION)
        return final

    if action == "handoff":
        target_kind = decision.get("target_kind", "reasoning")
        if target_kind not in driver.handoff_kinds:
            raise DriverError(
                f"the routing decision wants a '{target_kind}' hand-off target, but this router allows only "
                f"{', '.join(driver.handoff_kinds) or 'no'} hand-offs"
            )
        if target_kind not in ctx.handoff_targets:
            # Like the script's missing-credentials case: fails before any hand-off span is recorded.
            raise DriverError(f"the routing decision wants a '{target_kind}' hand-off target, but this router has none")
        name = f"handoff_to_{target_kind}_agent"
        description = f"Runs the hosted {target_kind} agent as its own governed turn and returns its final answer"
        try:
            result = await ctx.handoff(target_kind, signal=ctx.route_signal)
        except HandoffFailed as exc:
            target = getattr(exc, "target_name", None)
            span_args = {**decision, "target_agent": target or decision.get("target_agent")}
            ctx.recorder.tool_call(name=name, args=span_args, error=str(exc), description=description)
            raise
        span_args = {**decision, "target_agent": result.target_name}
        ctx.recorder.tool_call(name=name, args=span_args, result=result.output, description=description)
        return result.output

    raise NoRouteMatched(f"no route matched for classification result: {classification!r}")
