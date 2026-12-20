"""The `pipeline` driver (spec `agent-harness-runtime`, "The pipeline driver runs ordered steps within one turn").

Steps run in declared order within one turn. An `llm` step renders its prompt from the input and earlier outputs,
sends the composed system prompt only when the step says so, and is recorded as one `gen_ai.chat` span with the
step's kind label (and its thinking text only when the step records thinking) - for the reference reasoning spec
this is exactly `agents/reasoning_agent.py`'s `solve_one()`. A `tool` step calls its connector through the runtime
and is recorded as one tool span. The first failing step ends the turn with an error naming it; no later step runs.
"""

from __future__ import annotations

from app.harness import templating
from app.harness.context import DriverError, RunContext
from app.harness.model_client import GatewayError
from app.harness.policies import PolicyDenied
from app.harness.spec import LlmStep, PipelineDriver


async def run(ctx: RunContext) -> str:
    driver = ctx.spec.driver
    assert isinstance(driver, PipelineDriver)
    outputs: dict[str, str] = {}
    for step in driver.steps:
        if isinstance(step, LlmStep):
            prompt = templating.render(step.prompt, input=ctx.input, steps=outputs,
                                       history=templating.history_text(ctx.history))
            messages = ([{"role": "system", "content": ctx.system_prompt}] if step.system_prompt and ctx.system_prompt else []) + [
                {"role": "user", "content": prompt}
            ]
            handoff_tool = ctx.handoff_tool()  # add-human-handoff-ledger: every llm step may escalate
            try:
                result = (await ctx.chat(step.model, messages, tools=[handoff_tool]) if handoff_tool
                          else await ctx.chat(step.model, messages))
            except GatewayError as exc:
                raise DriverError(f"step '{step.id}' failed: {exc}") from None
            if (call := ctx.handoff_call(result)) is not None:
                ctx.recorder.llm_call(model=result.model, output=result.content or "", kind=step.kind or step.id,
                                      prompt_tokens=result.prompt_tokens, completion_tokens=result.completion_tokens,
                                      started_at=result.started_at, ended_at=result.ended_at,
                                      attributes=result.harness_attributes or None,
                                      input_messages=result.sent_messages)
                return await ctx.escalate(call["destination"], reason=call["reason"], summary=call["summary"])
            hook = ctx.post_model(result.content)
            ctx.recorder.llm_call(
                model=result.model,
                output=hook.text if hook.denied is None else result.content,
                thinking=result.thinking if step.record_thinking else None,
                prompt_tokens=result.prompt_tokens,
                completion_tokens=result.completion_tokens,
                started_at=result.started_at,
                ended_at=result.ended_at,
                kind=step.kind or step.id,
                attributes=result.harness_attributes or None,
                input_messages=result.sent_messages,
            )
            if hook.denied is not None:
                raise PolicyDenied(hook.denied)
            outputs[step.id] = hook.text
        else:
            arguments = templating.render_value(step.arguments, input=ctx.input, steps=outputs)
            try:
                outputs[step.id] = await ctx.tool(step.connector, step.tool, arguments)
            except DriverError as exc:
                raise DriverError(f"step '{step.id}' failed: {exc}") from None
    return outputs[driver.output_step()]
