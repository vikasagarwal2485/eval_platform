"""Reference multi-step reasoning agent (task 7.1, spec `reference-agents`).

Answers one problem per turn through four LLM calls - classify, plan, solve, verify/format the final answer -
so one turn has multiple spans and can involve more than one model. Streams every call into the eval platform
via the agent SDK. With `--suite`, replays a suite file's reasoning cases and sends each case's expected answer
as the turn's reference, so the platform's deterministic reference-based correctness check runs alongside the
evaluator's score.

Classify/plan/verify calls route through the shared LLM gateway
(`openspec/changes/add-litellm-gateway-infra`) to this agent's own `<reasoning>` model group (classify
specifically to its own `<classification>` group - `add-classification-task-routing`) and the solve call to its
`<generation>` group - each task's call uses whatever model that group is configured for, which can differ per
call within one turn. The classification call's result is recorded as its own span but not otherwise used - it
does not change plan/solve/verify's prompts; it exists to prove the task-routing/discovery/fallback conventions
generalize past two task types, and it reuses the same `call_llm()` helper every other call already uses - there
is no separate, direct calling path to a "classification LLM". 

add-shared-control-plane: every call goes through the gateway - there is no direct path to a model server any
more (the old `--model` local-testing mode is removed) - and carries the control headers (this turn, and any data
classification and route a router handed it off with), so the platform's control plane decides each call. A call
it refuses fails the turn visibly with the reason. Credentials default to `$EVAL_AGENT_TOKEN` / `$EVAL_GATEWAY_KEY`,
so a spawning process never puts them on a command line.

**The agent discovers its own gateway group names at startup** (`add-agent-self-discovery`): it calls the
platform's `GET /api/ingest/v1/whoami` with its own `--token` and uses the `gateway_model_groups` it computed
for this agent's actual registered name - so this works correctly no matter what the agent is registered as,
with no manual bookkeeping, including for the classification group (`whoami` is generic over whatever task types
the agent declares - no backend change was needed to support a third one). `--reasoning-model-group`/
`--generation-model-group`/`--classification-model-group` are an **override**, for when you want a different
group than the one discovery would find (e.g. pointing a test run at another agent's groups); passing one skips
discovery for that task entirely and uses exactly what you gave. If discovery itself fails (platform
unreachable, bad token) and no override was given, the agent falls back to the hardcoded
`reasoning-agent__reasoning`/`reasoning-agent__generation`/`reasoning-agent__classification` defaults and
prints a visible warning, rather than failing to start.

`--reasoning-fallback-group`/`--generation-fallback-group`/`--classification-fallback-group`
(`add-declared-model-fallback`) each name a gateway group to fall back to if that call's primary group is
unreachable - unset by default (no fallback passed). Each is sent as that request's own `fallbacks` field, the
only mechanism verified to work against the gateway; a fallback configured only via the gateway's
`/config/update` is NOT reliably applied (see gateway/README.md).

Usage:
    # the normal case - group names are discovered from this agent's own registration:
    python -m agents.reasoning_agent --platform-url http://localhost:8000 --token <ingest-token> \
        --gateway-key <this-agent's-virtual-key> \
        --problem "A train travels 60 miles in 40 minutes. What is its speed in mph?"
    python -m agents.reasoning_agent --platform-url ... --token ... --gateway-key ... --suite path/to/suite.yaml
    # override discovery, e.g. to point this run at a different agent's groups:
    python -m agents.reasoning_agent --platform-url ... --token ... --gateway-key ... \
        --reasoning-model-group my-reasoner__reasoning --generation-model-group my-reasoner__generation \
        --problem "..."
    # with a configured fallback (e.g. an Azure primary backstopped by a local Ollama model):
    python -m agents.reasoning_agent --platform-url ... --token ... --gateway-key ... \
        --reasoning-fallback-group my-reasoner__reasoning__fallback \
        --generation-fallback-group my-reasoner__generation__fallback \
        --problem "..."
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time
import uuid
import warnings
from pathlib import Path

import httpx
import litellm
import openai

# Quiets LiteLLM's own internal noise for an error it then recovers from via a configured fallback
# (`add-declared-model-fallback`) - verified live: without this, EVERY failed attempt in a fallback chain
# (including the primary's own failure, even when a later fallback succeeds) prints a "Give Feedback / Get
# Help" banner (gated by `litellm.suppress_debug_info`) plus a full traceback (`fallback_utils.py` logs each
# failed attempt via `verbose_logger.exception(...)`, which always includes the traceback at ERROR level -
# raising the "LiteLLM" logger above ERROR silences it). Neither flag hides a call that fails outright with no
# working fallback - this agent's own `run_once`/`run_suite` already print a clean one-line error for that case
# (see their `except openai.OpenAIError` handlers), so nothing about a genuine failure becomes invisible.
litellm.suppress_debug_info = True
logging.getLogger("LiteLLM").setLevel(logging.CRITICAL)

# A second, unrelated source of noise, also only visible once a call actually fails over (verified live):
# litellm's sync `completion()` wrapper runs each call in its own, short-lived event loop, so its global
# background logging worker (unrelated to this agent - we configure no success/failure callbacks) gets
# orphaned on the previous, now-closed loop every time a later call spins up a new one. Python's own asyncio
# then logs "Task was destroyed but it is pending!" (via the stdlib's "asyncio" logger - same fix as above)
# and raises a "coroutine was never awaited" RuntimeWarning when that orphaned task is later garbage
# collected. Purely cosmetic noise about litellm's internal bookkeeping, not about anything this agent did.
logging.getLogger("asyncio").setLevel(logging.CRITICAL)
warnings.filterwarnings("ignore", message=r"coroutine .* was never awaited", category=RuntimeWarning)

sys.path.insert(0, str(Path(__file__).resolve().parent))
from eval_agent_sdk import AgentClient, control_headers, whoami  # noqa: E402
from eval_agent_sdk.control import trace_headers  # noqa: E402

CLASSIFY_PROMPT = (
    "In a few words, classify the following problem by domain and difficulty (for example: "
    '"arithmetic, easy" or "logic puzzle, hard"). Do not solve it.\n\nProblem: {problem}'
)
PLAN_PROMPT = "Break the following problem into a short numbered plan. Do not solve it yet.\n\nProblem: {problem}"
SOLVE_PROMPT = "Problem: {problem}\n\nPlan:\n{plan}\n\nFollow the plan and work through the problem step by step."
VERIFY_PROMPT = (
    "Problem: {problem}\n\nWorking:\n{solution}\n\n"
    "Check the working for mistakes, then restate the result as: Final answer: <answer>"
)

# The gateway's Router model groups this agent uses by default (`add-litellm-gateway-infra`'s config.yaml).
# Hardcoded the same way `--ollama-url`'s old default was: a known-good value for the common case, overridable.
REASONING_MODEL_GROUP = "reasoning-agent__reasoning"
GENERATION_MODEL_GROUP = "reasoning-agent__generation"
# `add-classification-task-routing`: a third task-scoped group, proving the convention (and
# self-discovery/fallback layered on top of it) generalizes past two task types.
CLASSIFICATION_MODEL_GROUP = "reasoning-agent__classification"


def _concrete_model(resp, requested_model: str) -> str:
    """The real deployment that answered a gateway-routed call, not the group alias. `resp.model` on a LiteLLM
    response is the alias (`reasoning-agent__reasoning`), not the concrete model (e.g. `ollama_chat/qwen3:8b`) -
    verified directly against a running gateway while implementing `add-litellm-gateway-infra`; the concrete
    model is only exposed via the proxied `x-litellm-model-name` response header. Falls back to the requested
    model string when that header isn't present (e.g. not going through the gateway at all), so a span is never
    left without a model - a required field for the turn to ever be eligible for evaluation (spec
    `trace-ingestion`)."""
    hidden = getattr(resp, "_hidden_params", None) or {}
    headers = hidden.get("additional_headers") or {}
    return headers.get("llm_provider-x-litellm-model-name") or requested_model


def _control_headers_of(resp) -> dict[str, str]:
    """The gateway's `x-eval-*` decision headers on a response (the decision, redaction counts, revision, and the
    gateway's own span id - add-external-agent-policy-specs D11). litellm keeps a proxied response header in
    `_hidden_params["additional_headers"]`, prefixed `llm_provider-`; the prefix is removed so the names match what
    `GovernedModels.chat` passes to `Turn.llm_call(control=...)`."""
    hidden = getattr(resp, "_hidden_params", None) or {}
    out: dict[str, str] = {}
    for name, value in (hidden.get("additional_headers") or {}).items():
        key = str(name).lower().removeprefix("llm_provider-")
        if key.startswith("x-eval-") and value not in (None, ""):
            out[key] = str(value)
    return out


# The gateway's own per-request limit (`request_timeout` in gateway/config.yaml): the gateway bounds a model call, so
# this client waits at least as long - giving up first threw away a slow thinking model's half-finished answer.
LLM_TIMEOUT_S = 300.0


def call_llm(
    gateway_url: str | None,
    gateway_key: str | None,
    model: str,
    prompt: str,
    *,
    timeout: float = LLM_TIMEOUT_S,
    fallback_group: str | None = None,
    system_prompt: str | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[str, dict]:
    """One completion call, through the gateway when `gateway_url` is set (the normal, task-routed path) or
    directly otherwise (local testing). Returns `(content, usage)`; `usage["model"]` carries the concrete model
    that actually answered (see `_concrete_model`), not necessarily `model` itself.

    `fallback_group` (`add-declared-model-fallback`) names a gateway model group for LiteLLM to retry against if
    `model` is unreachable - passed as the request's own `fallbacks` field, the only mechanism verified to work
    live against the gateway (a fallback configured gateway-wide via `/config/update` does NOT reliably apply -
    see design.md). Ignored when `gateway_url` is unset (no gateway involved, nothing to fall back to).

    The fallback entry needs the same `openai/` provider-hint prefix the primary `model` gets below - verified
    live while implementing this: the SDK's own client-side fallback retry (`completion_with_fallbacks`) calls
    `completion()` again with whatever string is in `fallbacks`, unprefixed, which fails with `LLM Provider NOT
    provided` exactly like an unprefixed primary model would (this is a *client-side* SDK mechanism, distinct
    from - and with different prefix requirements than - sending `fallbacks` directly to the gateway's own REST
    `/chat/completions` endpoint, which was verified separately and does not need this prefix).

    `system_prompt` (`add-agent-playground`) is sent as a leading `system`-role message when given - unset by
    default, matching this agent's behavior before this parameter existed."""
    if not gateway_url:
        # add-shared-control-plane: never a direct call - the control plane decides every model call at the gateway
        raise ValueError("the reasoning agent calls models only through the shared gateway (--gateway-url)")
    started = time.monotonic()
    call_model = model
    messages = ([{"role": "system", "content": system_prompt}] if system_prompt else []) + [
        {"role": "user", "content": prompt}
    ]
    # `max_retries=0`: litellm's OpenAI client otherwise resends a call that timed out (twice by default), starting the
    # same long generation over as a second, separately decided request - a verify step once ran 120 s, was dropped
    # and ran again. The gateway already retries a failed model call itself (`num_retries`); a fallback group still
    # applies (`fallbacks` below is a separate mechanism).
    kwargs: dict = {"model": model, "messages": messages, "timeout": timeout, "max_retries": 0}
    if gateway_url:
        # The SDK needs an explicit provider hint to treat an arbitrary `api_base` as an OpenAI-compatible
        # endpoint - a bare group name fails with `BadRequestError: LLM Provider NOT provided` (verified
        # directly while implementing add-litellm-gateway-infra).
        call_model = f"openai/{model}"
        kwargs["model"] = call_model
        kwargs["api_base"] = gateway_url
        if gateway_key:
            kwargs["api_key"] = gateway_key
        if fallback_group:
            kwargs["fallbacks"] = [f"openai/{fallback_group}"]
        if headers:
            kwargs["extra_headers"] = dict(headers)  # the control plane's turn / classification / route headers
    resp = litellm.completion(**kwargs)
    usage = resp.usage
    message = resp.choices[0].message
    return message.content or "", {
        "latency_ms": (time.monotonic() - started) * 1000,
        "prompt_tokens": getattr(usage, "prompt_tokens", None) if usage else None,
        "completion_tokens": getattr(usage, "completion_tokens", None) if usage else None,
        "model": _concrete_model(resp, model),
        # A thinking-capable Ollama model's separate "thinking" text, normalized by litellm onto
        # this standard field name regardless of whether the call went direct or through the
        # gateway (verified directly: litellm's Ollama chat transformation remaps Ollama's own
        # `message.thinking` to `message.reasoning_content` on the response it returns here) -
        # `add-agent-playground`. `None` for a model that doesn't produce one.
        "thinking": getattr(message, "reasoning_content", None),
        "control": _control_headers_of(resp),
    }


def _span(t, requested_model: str, output: str, usage: dict, *, kind: str, thinking: str | None = None) -> None:
    """`kind` (add-otel-tracing) names this call's role (classify/plan/solve/verify) - every call shares
    the same span name ("gen_ai.chat"), so without it there is no way to tell which of the turn's four
    calls a given span was for, especially when one model group serves all four.

    `thinking` (`add-agent-playground`) is the call's own separate reasoning text, when the caller
    chooses to forward it - never read implicitly from `usage` here, so each call site stays
    explicit about whether this call's thinking content is meaningful to record (the classify call
    never passes it: its result is a short label, not a reasoning step - spec `reference-agents`)."""
    t.llm_call(
        model=usage.get("model") or requested_model, output=output,
        prompt_tokens=usage.get("prompt_tokens"), completion_tokens=usage.get("completion_tokens"),
        kind=kind, thinking=thinking, control=usage.get("control"),
    )


def solve_one(
    client: AgentClient,
    session_id: str,
    model: str | None,
    gateway_url: str | None,
    gateway_key: str | None,
    problem: str,
    *,
    reference: str | None = None,
    reasoning_group: str = REASONING_MODEL_GROUP,
    generation_group: str = GENERATION_MODEL_GROUP,
    classification_group: str = CLASSIFICATION_MODEL_GROUP,
    reasoning_fallback_group: str | None = None,
    generation_fallback_group: str | None = None,
    classification_fallback_group: str | None = None,
    system_prompt: str | None = None,
    data_classification: str | None = None,
    route_id: str | None = None,
) -> str:
    """Classify -> plan -> solve -> verify, each its own LLM span under one turn (`add-classification-task-
    routing` adds the classify step ahead of plan - a `call_llm()` call like the other three, nothing new about
    how it reaches the gateway). `model=None` (the default) routes classify/plan/verify to `reasoning_group`
    (classify specifically uses its own `classification_group`) and solve to `generation_group` through the
    gateway (these default to `REASONING_MODEL_GROUP`/`GENERATION_MODEL_GROUP`/`CLASSIFICATION_MODEL_GROUP` -
    override them to match an agent registered under a name other than "reasoning-agent", see the module
    docstring); an explicit `model` overrides all four calls to that one literal string and skips the gateway
    (and ignores every fallback group - there is no gateway involved to fall back through).

    `reasoning_fallback_group`/`generation_fallback_group`/`classification_fallback_group`
    (`add-declared-model-fallback`) are each passed on the matching calls' underlying request as the gateway
    group to retry against if the primary group is unreachable - `None` (the default) passes no fallback,
    exactly as before this parameter existed. The classification result is recorded but not otherwise used -
    see design.md's Non-Goals: changing plan/solve/verify's prompts based on it is a separate, future change.

    `system_prompt` (`add-agent-playground`) is sent on the plan, solve and verify calls only - the
    classification call uses no free-form prompt, so there is nothing for a system prompt to influence
    there (spec `reference-agents`: "the classification call... is unaffected")."""
    # add-shared-control-plane: an explicit `model` is one gateway group for all four calls - never a direct path
    reasoning_model = model or reasoning_group
    generation_model = model or generation_group
    classification_model = model or classification_group
    effective_gateway_url = gateway_url
    reasoning_fallback = None if model else reasoning_fallback_group
    generation_fallback = None if model else generation_fallback_group
    classification_fallback = None if model else classification_fallback_group

    with client.turn(session_id, input=problem, reference=reference, system_prompt=system_prompt) as t:
        t.data_classification, t.route_id = data_classification, route_id
        # the control plane's headers, plus the turn's `traceparent` so the gateway's span of each call (the messages
        # as forwarded, after any redaction) lands in this turn's trace (add-external-agent-policy-specs D11)
        headers = {**control_headers(t), **trace_headers(t)}
        _classification, classify_usage = call_llm(
            effective_gateway_url, gateway_key, classification_model, CLASSIFY_PROMPT.format(problem=problem),
            fallback_group=classification_fallback, headers=headers,
        )
        _span(t, classification_model, _classification, classify_usage, kind="classify")

        plan, plan_usage = call_llm(
            effective_gateway_url, gateway_key, reasoning_model, PLAN_PROMPT.format(problem=problem),
            fallback_group=reasoning_fallback, system_prompt=system_prompt, headers=headers,
        )
        _span(t, reasoning_model, plan, plan_usage, kind="plan", thinking=plan_usage.get("thinking"))

        solution, solve_usage = call_llm(
            effective_gateway_url, gateway_key, generation_model,
            SOLVE_PROMPT.format(problem=problem, plan=plan),
            fallback_group=generation_fallback, system_prompt=system_prompt, headers=headers,
        )
        _span(t, generation_model, solution, solve_usage, kind="solve", thinking=solve_usage.get("thinking"))

        final, verify_usage = call_llm(
            effective_gateway_url, gateway_key, reasoning_model,
            VERIFY_PROMPT.format(problem=problem, solution=solution),
            fallback_group=reasoning_fallback, system_prompt=system_prompt, headers=headers,
        )
        _span(t, reasoning_model, final, verify_usage, kind="verify", thinking=verify_usage.get("thinking"))
        if not final.strip():
            # A thinking model can spend its whole output on reasoning and return no text (seen live: qwen3.5 thought
            # for 3,500 tokens on a verify call and answered nothing). The solve step's working is still the agent's
            # best answer, so the turn reports that rather than an empty one.
            print("verify returned no text; answering with the solve step's working", file=sys.stderr)
            final = solution

        t.finish(final)
    return final


def _load_reasoning_cases(path: Path) -> list[dict]:
    """Reasoning cases from a suite file (the platform's export/import format: `{cases: [{category, prompt,
    expected, ...}]}`). Supports .json always; .yaml/.yml needs PyYAML installed."""
    text = path.read_text()
    if path.suffix in (".yaml", ".yml"):
        try:
            import yaml
        except ImportError as exc:
            raise SystemExit("reading a .yaml suite needs PyYAML installed (pip install pyyaml)") from exc
        data = yaml.safe_load(text)
    else:
        data = json.loads(text)
    return [c for c in data.get("cases", []) if c.get("category") == "reasoning"]


def run_once(
    client: AgentClient,
    model: str | None,
    gateway_url: str | None,
    gateway_key: str | None,
    problem: str,
    *,
    reasoning_group: str = REASONING_MODEL_GROUP,
    generation_group: str = GENERATION_MODEL_GROUP,
    classification_group: str = CLASSIFICATION_MODEL_GROUP,
    reasoning_fallback_group: str | None = None,
    generation_fallback_group: str | None = None,
    classification_fallback_group: str | None = None,
    system_prompt: str | None = None,
    data_classification: str | None = None,
    route_id: str | None = None,
) -> None:
    session_id = uuid.uuid4().hex
    try:
        final = solve_one(
            client, session_id, model, gateway_url, gateway_key, problem,
            reasoning_group=reasoning_group, generation_group=generation_group,
            classification_group=classification_group,
            reasoning_fallback_group=reasoning_fallback_group, generation_fallback_group=generation_fallback_group,
            classification_fallback_group=classification_fallback_group, system_prompt=system_prompt,
            data_classification=data_classification, route_id=route_id,
        )
    except openai.OpenAIError as exc:
        # Covers every exception litellm raises (connection, auth, rate-limit, bad-request, ...) - all of
        # litellm's mapped exceptions subclass `openai.OpenAIError`, verified directly against a running
        # gateway while implementing add-litellm-gateway-infra. A gateway or provider failure fails visibly;
        # it is never silently retried against a direct provider call, bypassing the gateway.
        raise SystemExit(f"error calling the LLM for this problem: {exc}") from exc
    print(final)


def run_suite(
    client: AgentClient,
    model: str | None,
    gateway_url: str | None,
    gateway_key: str | None,
    suite_path: Path,
    *,
    reasoning_group: str = REASONING_MODEL_GROUP,
    generation_group: str = GENERATION_MODEL_GROUP,
    classification_group: str = CLASSIFICATION_MODEL_GROUP,
    reasoning_fallback_group: str | None = None,
    generation_fallback_group: str | None = None,
    classification_fallback_group: str | None = None,
) -> None:
    cases = _load_reasoning_cases(suite_path)
    if not cases:
        print(f"No reasoning cases found in {suite_path}")
        return
    session_id = uuid.uuid4().hex
    for case in cases:
        title = case.get("title") or case["prompt"][:60]
        try:
            final = solve_one(
                client, session_id, model, gateway_url, gateway_key, case["prompt"],
                reference=case.get("expected"), reasoning_group=reasoning_group, generation_group=generation_group,
                classification_group=classification_group,
                reasoning_fallback_group=reasoning_fallback_group, generation_fallback_group=generation_fallback_group,
                classification_fallback_group=classification_fallback_group,
            )
        except openai.OpenAIError as exc:
            # The turn is still recorded (as an error, via Turn.__exit__) - only replaying the rest of the suite
            # must survive this one case's failure, not stop at it.
            print(f"[{title}] -> error calling the LLM: {exc}")
            continue
        print(f"[{title}] -> {final.strip()[:120]}")


def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Reference multi-step reasoning agent for the eval platform")
    p.add_argument(
        "--gateway-url", default=os.environ.get("EVAL_GATEWAY_URL", "http://localhost:4000"),
        help="Base URL of the shared LLM gateway (default: $EVAL_GATEWAY_URL or http://localhost:4000). Every "
        "call goes through it (add-shared-control-plane).",
    )
    p.add_argument(
        "--gateway-key", default=os.environ.get("EVAL_GATEWAY_KEY"),
        help="This agent's gateway virtual key (default: $EVAL_GATEWAY_KEY; see gateway/README.md - 'Virtual keys').",
    )
    p.add_argument("--data-classification", default=None,
                   choices=["public", "internal", "confidential", "restricted"],
                   help="The classification a router handed this problem off with (it can only raise the level)")
    p.add_argument("--route-id", default=None, help="The control-plane route decision behind a hand-off")
    p.add_argument(
        "--reasoning-model-group", default=None,
        help="Gateway model group for plan/verify calls. Omit (the default) to discover this agent's own "
        f"group from the platform at startup (`add-agent-self-discovery`), falling back to {REASONING_MODEL_GROUP!r} "
        "if discovery fails. Pass this to override discovery entirely for this task (e.g. to use a different "
        "agent's group).",
    )
    p.add_argument(
        "--generation-model-group", default=None,
        help="Gateway model group for the solve call. Omit (the default) to discover this agent's own group, "
        f"falling back to {GENERATION_MODEL_GROUP!r} if discovery fails (see --reasoning-model-group).",
    )
    p.add_argument(
        "--classification-model-group", default=None,
        help="Gateway model group for the classify call (add-classification-task-routing). Omit (the default) "
        "to discover this agent's own group, falling back to "
        f"{CLASSIFICATION_MODEL_GROUP!r} if discovery fails (see --reasoning-model-group).",
    )
    p.add_argument(
        "--reasoning-fallback-group", default=None,
        help="Gateway model group to fall back to (add-declared-model-fallback) if the plan/verify calls' "
        "primary group is unreachable - passed as that request's own 'fallbacks' field, the only mechanism "
        "verified to work (see gateway/README.md). Unset by default (no fallback).",
    )
    p.add_argument(
        "--generation-fallback-group", default=None,
        help="Gateway model group to fall back to if the solve call's primary group is unreachable (see "
        "--reasoning-fallback-group). Unset by default.",
    )
    p.add_argument(
        "--classification-fallback-group", default=None,
        help="Gateway model group to fall back to if the classify call's primary group is unreachable (see "
        "--reasoning-fallback-group). Unset by default.",
    )
    p.add_argument("--platform-url", required=True)
    p.add_argument("--token", default=os.environ.get("EVAL_AGENT_TOKEN"),
                   help="This agent's ingest token (default: $EVAL_AGENT_TOKEN)")
    # add-otel-tracing: unset (the default, or EVAL_OTEL_ENDPOINT also unset) is a graceful no-op -
    # this agent's turns are still fully evaluated, just with no span tree to view. Point it at the
    # observability stack's Collector (e.g. http://localhost:4317) to see all four calls under one
    # trace in Tempo/Grafana. Falls back to EVAL_OTEL_ENDPOINT - the same env var the platform
    # backend itself reads - so setting it once in a shell configures both without needing this
    # flag repeated.
    p.add_argument(
        "--otel-endpoint",
        default=os.environ.get("EVAL_OTEL_ENDPOINT"),
        help="OTLP gRPC endpoint for real tracing, e.g. localhost:4317 (default: $EVAL_OTEL_ENDPOINT)",
    )
    p.add_argument(
        "--system-prompt",
        default=None,
        help="Sent as a leading system-role message on the plan/solve/verify calls (add-agent-playground). "
        "Unset by default (no system message, matching this agent's behavior before this flag existed). "
        "The classification call is unaffected.",
    )
    p.add_argument(
        "--skill",
        action="append",
        default=[],
        dest="skills",
        metavar="NAME",
        help="Fetch a named skill's instructions from the platform and prepend them to --system-prompt "
        "(add-agent-playground). Repeatable; applied in the order given.",
    )
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--problem", dest="problem", help="A single problem to solve")
    g.add_argument(
        "--task", dest="problem",
        help="Alias for --problem (add-agent-playground - a uniform one-shot input flag across every "
        "catalog flavor).",
    )
    g.add_argument("--suite", type=Path, help="A suite file (.json/.yaml) whose reasoning cases to replay")
    return p


def _resolve_model_groups(
    platform_url: str,
    token: str,
    explicit_reasoning_group: str | None,
    explicit_generation_group: str | None,
    explicit_classification_group: str | None = None,
) -> tuple[str, str, str]:
    """The reasoning/generation/classification gateway group names for this run (`add-agent-self-discovery`,
    extended to a third task by `add-classification-task-routing` following this function's existing pattern
    exactly - no new resolution logic). An explicit override always wins for its own task and is never
    second-guessed; when ALL THREE tasks already have an explicit override, `whoami()` isn't called at all -
    there's nothing left for discovery to resolve. Otherwise calls `whoami()` once and uses its
    `gateway_model_groups` for whichever task(s) have no explicit override. If that call itself fails (platform
    unreachable, bad token), prints a visible warning and falls back to the hardcoded
    `REASONING_MODEL_GROUP`/`GENERATION_MODEL_GROUP`/`CLASSIFICATION_MODEL_GROUP` defaults for any task still
    unresolved - the agent still starts either way."""
    if (
        explicit_reasoning_group is not None
        and explicit_generation_group is not None
        and explicit_classification_group is not None
    ):
        return explicit_reasoning_group, explicit_generation_group, explicit_classification_group

    discovered: dict = {}
    try:
        discovered = whoami(platform_url, token).get("gateway_model_groups", {})
    except httpx.HTTPError as exc:
        print(
            f"warning: could not discover this agent's gateway groups ({exc}); falling back to "
            f"{REASONING_MODEL_GROUP!r}/{GENERATION_MODEL_GROUP!r}/{CLASSIFICATION_MODEL_GROUP!r} for whatever "
            "wasn't explicitly set",
            file=sys.stderr,
        )

    reasoning_group = explicit_reasoning_group or discovered.get("reasoning") or REASONING_MODEL_GROUP
    generation_group = explicit_generation_group or discovered.get("generation") or GENERATION_MODEL_GROUP
    classification_group = (
        explicit_classification_group or discovered.get("classification") or CLASSIFICATION_MODEL_GROUP
    )
    return reasoning_group, generation_group, classification_group


def _discover_agent_name(platform_url: str, token: str) -> str | None:
    """This agent's own registered name (add-otel-tracing: used for `gen_ai.agent.name` on each turn's
    root span) - a separate, best-effort `whoami()` call (never blocks startup on failure), kept apart
    from `_resolve_model_groups()`'s own discovery call above so that function's tested return shape
    (exactly the three group names) stays unchanged."""
    try:
        return whoami(platform_url, token).get("name")
    except httpx.HTTPError:
        return None


def _fetch_skill(platform_url: str, token: str, name: str) -> str:
    """One skill's instructions, by name (`add-agent-playground`) - see `chatbot.py`'s identical
    helper; duplicated rather than shared, matching this module's existing `_discover_agent_name()`
    duplication convention."""
    try:
        resp = httpx.get(
            f"{platform_url.rstrip('/')}/api/ingest/v1/skills/{name}",
            headers={"Authorization": f"Bearer {token}"},
            timeout=30.0,
        )
        resp.raise_for_status()
    except httpx.HTTPStatusError as exc:
        raise SystemExit(f"could not fetch skill '{name}': {exc.response.status_code} {exc.response.text}") from exc
    except httpx.HTTPError as exc:
        raise SystemExit(f"could not fetch skill '{name}': {exc}") from exc
    return resp.json()["instructions"]


def compose_system_prompt(base_prompt: str | None, skill_instructions: list[str]) -> str | None:
    """Prepends each skill's instructions, in the order given, ahead of `base_prompt` - see
    `chatbot.py`'s identical helper. Returns `None` when there is neither a base prompt nor any
    skill, so `call_llm()` sends no system message at all, exactly as before this flag existed."""
    parts = [*skill_instructions, base_prompt] if base_prompt else list(skill_instructions)
    parts = [p for p in parts if p]
    return "\n\n".join(parts) if parts else None


def main(argv: list[str] | None = None) -> None:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    if not args.token:
        parser.error("an ingest token (--token or $EVAL_AGENT_TOKEN) is required")
    skill_instructions = [_fetch_skill(args.platform_url, args.token, name) for name in args.skills]
    system_prompt = compose_system_prompt(args.system_prompt, skill_instructions)
    reasoning_group, generation_group, classification_group = _resolve_model_groups(
        args.platform_url, args.token, args.reasoning_model_group, args.generation_model_group,
        args.classification_model_group,
    )
    agent_name = _discover_agent_name(args.platform_url, args.token)
    client = AgentClient(
        args.platform_url,
        args.token,
        otel_endpoint=args.otel_endpoint,
        service_name="reasoning-agent",
        agent_name=agent_name,
        # A fixed, four-step pipeline (classify -> plan -> solve -> verify) run for every turn -
        # genuinely a workflow, unlike chatbot.py's single call.
        workflow_name="reasoning-pipeline",
    )
    try:
        if args.suite:
            run_suite(
                client, None, args.gateway_url, args.gateway_key, args.suite,
                reasoning_group=reasoning_group, generation_group=generation_group,
                classification_group=classification_group,
                reasoning_fallback_group=args.reasoning_fallback_group,
                generation_fallback_group=args.generation_fallback_group,
                classification_fallback_group=args.classification_fallback_group,
            )
        else:
            run_once(
                client, None, args.gateway_url, args.gateway_key, args.problem,
                reasoning_group=reasoning_group, generation_group=generation_group,
                classification_group=classification_group,
                reasoning_fallback_group=args.reasoning_fallback_group,
                generation_fallback_group=args.generation_fallback_group,
                classification_fallback_group=args.classification_fallback_group,
                system_prompt=system_prompt, data_classification=args.data_classification, route_id=args.route_id,
            )
    finally:
        client.close()


if __name__ == "__main__":
    main()
