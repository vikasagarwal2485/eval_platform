"""Asking the loop's labeller - one of the router's evaluators - to classify a finished turn (design.md D3).

The call goes through the gateway on the labeller's evaluator group with the platform evaluator key, exactly as the
live evaluation worker judges (`app.control.evaluator.prepare`, `GatewayJudgeClient`). The answer is a JSON object
the gateway constrains to the catalog's labeller schema; an invalid one is asked again once.

    LabellerUnreachable   the gateway cannot be reached or refuses the evaluator key: the caller stops this
                          router's pass without moving its watermark, so no turn is lost to an outage
    Label.error           the labeller answered, but not validly, even after the retry: the run is skipped
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from app.harness.catalog import prompts, signal
from app.harness.catalog.model import TaskCatalog
from app.ollama.client import OllamaUnreachable
from app.providers.errors import ModelBackendError, ProviderError


class LabellerUnreachable(RuntimeError):
    """The labeller cannot be asked now; `str(exc)` says why."""


@dataclass
class Label:
    view: dict[str, dict] = field(default_factory=dict)  # intent | domain | band -> {value, confidence}
    off_catalog: list[dict] = field(default_factory=list)  # [{dimension, value}] the catalog has no place for
    error: str | None = None
    latency_ms: float | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None


# (messages, schema) -> (content, metrics); raises OllamaUnreachable / ProviderError / ModelBackendError
Ask = Callable[[list[dict], dict], Awaitable[tuple[str, dict]]]


def read(cat: TaskCatalog, args: dict, model: str | None) -> tuple[dict[str, dict], list[dict]]:
    """The labeller's view of its answer, and the values the catalog has no place for. A domain the chosen intent
    does not declare is dropped. Difficulty is read as its band with no confidence floor: the labeller never routes."""
    sig = signal.from_tool_args(cat, args, step="classify", model=model, tool="label")
    view: dict[str, dict] = {}
    intent = (sig.get("intent") or {}).get("value")
    if intent is not None:
        view["intent"] = {"value": intent, "confidence": sig["intent"].get("confidence")}
    domain = (sig.get("domain") or {}).get("value")
    if domain is not None and intent in cat.intents and domain in cat.intents[intent].domains:
        view["domain"] = {"value": domain, "confidence": sig["domain"].get("confidence")}
    for cand in sig.get("difficulty_candidates") or []:
        view["band"] = {"value": cat.band_of(float(cand["value"])), "confidence": cand.get("confidence")}
        break
    off = [{"dimension": d["dimension"], "value": d.get("value")} for d in sig.get("discarded") or []
           if d.get("reason") in ("not_in_catalog", "not_in_range")]
    return view, off


def _parse(content: str) -> dict | None:
    try:
        args = json.loads(content)
    except (TypeError, ValueError):
        return None
    return args if isinstance(args, dict) and "intent" in args else None


async def label(ask: Ask, cat: TaskCatalog, text: str, model: str) -> Label:
    """Classifies `text` with the labeller; retries an invalid answer once."""
    schema = prompts.labeller_schema(cat)
    messages = [{"role": "system", "content": prompts.labeller_instructions(cat)},
                {"role": "user", "content": f"Request:\n{text}"}]
    out = Label()
    content = ""
    for attempt in range(2):
        try:
            content, metrics = await ask(messages, schema)
        except (OllamaUnreachable, ProviderError) as exc:
            raise LabellerUnreachable(str(exc)) from None
        except ModelBackendError as exc:
            out.error = f"the labeller's request was rejected: {exc}"
            return out
        out.latency_ms = (out.latency_ms or 0) + (metrics.get("latency_ms") or 0)
        for key in ("prompt_tokens", "completion_tokens"):
            if metrics.get(key) is not None:
                setattr(out, key, (getattr(out, key) or 0) + metrics[key])
        args = _parse(content)
        if args is not None:
            out.view, out.off_catalog = read(cat, args, model)
            if out.view:
                return out
        if attempt == 0:
            messages = [*messages, {"role": "assistant", "content": content},
                        {"role": "user", "content": prompts.LABELLER_RETRY_PROMPT}]
    out.view, out.error = {}, f"no valid answer after a retry: {content[:200]!r}"
    return out


def gateway_ask(bound) -> Ask:
    """An `Ask` over a `BoundJudge` (one evaluator group of the gateway)."""

    async def ask(messages: list[dict], schema: dict) -> tuple[str, dict]:
        final: dict = {}
        async for chunk in bound.chat_stream(model=bound.group, messages=messages, format=schema,
                                             options={"temperature": 0}):
            final = chunk
        return ((final.get("message") or {}).get("content") or ""), dict(final.get("gateway_metrics") or {})

    return ask
