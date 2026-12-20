"""The `single_shot` driver (spec `agent-harness-runtime`, "The single_shot driver answers with one model call").

Exactly `agents/chatbot.py`'s `answer()`: the composed system prompt (when there is one), then the session's prior
successful exchanges (when history is on), then the input - one call, one `gen_ai.chat` span. The only addition is
the `output_schema` corrective retry: when a `post_model` output policy asks for it, one more call is made with the
model's answer and the corrective instruction appended, and the turn is denied if that answer also fails.
"""

from __future__ import annotations

from app.harness.context import DriverError, RunContext
from app.harness.model_client import ChatResult, GatewayError
from app.harness.policies import PolicyDenied
from app.harness.spec import SingleShotDriver


def _record(ctx: RunContext, driver: SingleShotDriver, result: ChatResult, output: str) -> None:
    ctx.recorder.llm_call(
        model=result.model,
        output=output,
        thinking=result.thinking if driver.record_thinking else None,
        prompt_tokens=result.prompt_tokens,
        completion_tokens=result.completion_tokens,
        started_at=result.started_at,
        ended_at=result.ended_at,
        kind=driver.kind,
        attributes=result.harness_attributes or None,
        input_messages=result.sent_messages,
    )


async def _call(ctx: RunContext, slot: str, messages: list[dict], tools: list[dict] | None = None) -> ChatResult:
    try:
        return await ctx.chat(slot, messages, tools=tools) if tools else await ctx.chat(slot, messages)
    except GatewayError as exc:
        raise DriverError(str(exc)) from None


async def run(ctx: RunContext) -> str:
    driver = ctx.spec.driver
    assert isinstance(driver, SingleShotDriver)
    messages = ([{"role": "system", "content": ctx.system_prompt}] if ctx.system_prompt else []) + ctx.history + [
        {"role": "user", "content": ctx.input}
    ]
    # add-human-handoff-ledger: the spec's `escalation` offers the model `handoff_to_human`; calling it ends the turn
    # with the hand-off's reply instead of an answer.
    handoff_tool = ctx.handoff_tool()
    result = await _call(ctx, driver.model, messages, [handoff_tool] if handoff_tool else None)
    if (call := ctx.handoff_call(result)) is not None:
        _record(ctx, driver, result, result.content or "")
        return await ctx.escalate(call["destination"], reason=call["reason"], summary=call["summary"])
    hook = ctx.post_model(result.content, retry_allowed=True)
    if hook.denied is not None:
        _record(ctx, driver, result, result.content)
        raise PolicyDenied(hook.denied)
    if hook.retry is None:
        _record(ctx, driver, result, hook.text)
        return hook.text

    # One corrective retry (counted against the budgets like any other call).
    _record(ctx, driver, result, result.content)
    retry_messages = [
        *messages,
        {"role": "assistant", "content": result.content},
        {"role": "user", "content": hook.retry_prompt or ""},
    ]
    retry = await _call(ctx, driver.model, retry_messages)
    second = ctx.post_model(retry.content, retry_allowed=False)
    _record(ctx, driver, retry, second.text if second.denied is None else retry.content)
    if second.denied is not None:
        raise PolicyDenied(second.denied)
    return second.text
