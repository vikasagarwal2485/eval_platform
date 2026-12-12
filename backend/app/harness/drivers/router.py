"""The `router` driver (spec `agent-harness-runtime`; add-harness-task-catalog): a router routes by the shared task
catalog only - `catalog_router.run_catalog` classifies, completes what the classifier cannot say with one forced
routing call, resolves guards -> intent -> band override -> `kind_map`, then short-circuits or hands off.

This module holds the router's entry point and the helpers the catalog router shares: the span descriptions, its
errors, the deterministic difficulty heuristic and the recovery of a forced tool call written out as text. (Classic
rules routing - inline rules or a `resolve_route` connector - was removed; every router routes by the catalog.)
"""

from __future__ import annotations

import json
import re

from app.harness.context import DriverError, RunContext
from app.harness.model_client import ChatResult
from app.harness.spec import RouterDriver

CLASSIFY_DESCRIPTION = "Multi-task text classifier resolving the problem to per-task labels/probabilities"
SHORT_CIRCUIT_DESCRIPTION = "Answers directly from the routing decision, without handing off to another agent"


class RoutingToolNotCalled(DriverError):
    pass


class NoRouteMatched(DriverError):
    pass


# ------------------------------------------------------------------ the difficulty heuristic
_REASONING_CUES = re.compile(
    r"\b(prove|proof|derive|calculate|compute|solve|evaluate|integral|derivative|equation|simplify|"
    r"step[- ]by[- ]step|explain why|why does|why do|how many|how much|compare|contrast|analy[sz]e|"
    r"plan|design|optimi[sz]e|algorithm|code|program|function|debug|implement|puzzle|riddle|"
    r"probability|estimate|trade-?offs?|pros and cons)\b",
    re.IGNORECASE,
)
_MATH_EXPR = re.compile(r"\d\s*[-+*/^=×÷]\s*\d|\d\s*x\b|\bx\s*\^")


def heuristic_difficulty(problem: str) -> float:
    """A deterministic 0-1 difficulty (design.md D3): an input with no reasoning feature scores in [0.1, 0.4] by
    length; one with reasoning features (long, several questions, arithmetic, reasoning keywords) in [0.55, 0.9] by
    how many it has."""
    text = problem.strip()
    features = sum(
        bool(x) for x in (len(text) > 280, text.count("?") > 1, _MATH_EXPR.search(text), _REASONING_CUES.search(text))
    )
    if features == 0:
        return round(0.1 + 0.3 * min(len(text), 280) / 280, 4)
    return round(0.55 + 0.35 * (features - 1) / 3, 4)


# ------------------------------------------------------------------ text recovery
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


def _add_usage(total: dict, result: ChatResult) -> None:
    for key, value in (("prompt_tokens", result.prompt_tokens), ("completion_tokens", result.completion_tokens)):
        if value is not None:
            total[key] = (total.get(key) or 0) + value


# ------------------------------------------------------------------ the driver
async def run(ctx: RunContext) -> str:
    assert isinstance(ctx.spec.driver, RouterDriver)
    from app.harness.drivers.catalog_router import run_catalog

    return await run_catalog(ctx)
