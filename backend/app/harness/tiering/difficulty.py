"""The optional difficulty estimator (spec `agent-harness-model-tiers`, "The agent that owns the models selects a tier
per call"; design.md D4): one call on an untiered slot, used only when the run received no difficulty."""

from __future__ import annotations

import re

from app.harness.model_client import GatewayError

ESTIMATOR_PROMPT = (
    "Rate how hard the following request is to answer well, from 0 (a greeting or a one-fact lookup) to 1 (a long "
    "multi-step proof, plan or analysis). Reply with the number only, for example 0.3.\n\nRequest: {input}"
)
_NUMBER = re.compile(r"(?<![\d.])(0(?:\.\d+)?|1(?:\.0+)?|\.\d+)(?![\d.])")
_THINK = re.compile(r"<think>.*?</think>", re.DOTALL)


def parse_difficulty(text: str | None) -> float | None:
    """The first number in [0, 1] in the model's reply (after any `<think>` block), or None."""
    match = _NUMBER.search(_THINK.sub("", text or ""))
    if match is None:
        return None
    value = float(match.group(1))
    return value if 0 <= value <= 1 else None


async def estimate_difficulty(ctx, slot: str) -> float | None:
    """Runs the estimator call through the context (so budgets and `pre_model` policies apply) and records it as an
    `estimate_difficulty` span. A failed call or an unparseable reply yields None (the slots' default tiers)."""
    messages = [{"role": "user", "content": ESTIMATOR_PROMPT.format(input=ctx.input)}]
    try:
        result = await ctx.chat(slot, messages)
    except GatewayError as exc:
        ctx.recorder.llm_call(model=slot, output="", error=str(exc), kind="estimate_difficulty")
        return None
    ctx.recorder.llm_call(
        model=result.model, output=result.content, prompt_tokens=result.prompt_tokens,
        completion_tokens=result.completion_tokens, started_at=result.started_at, ended_at=result.ended_at,
        kind="estimate_difficulty", input_messages=result.sent_messages,
    )
    return parse_difficulty(result.content)
