"""Reference classifier-routed multi-agent orchestrator (`add-classifier-router-agent`, spec
`reference-agents`).

Per turn: (1) **classify** the problem via an external, non-LLM context-classifier service
(`https://github.com/vikasagarwal2485/llms/tree/main/classifier_model`'s `POST /classify`) - a `tool` span,
not an `llm` span, explicitly exempt from the gateway-only constraint below; (2) **route** - a single
gateway-routed LLM call, given the classifier's result, that must call the `resolve_route` tool (over MCP)
to decide what happens next - the tool's own result *is* the routing decision, not anything the LLM says
afterwards; (3) **act** - either finish the turn immediately with a canned response and no further model
call (the "short_circuit" branch), or hand the problem off to one of two kinds of separately-registered
subprocess (the "handoff" branch, `add-chatbot-handoff`): the existing `reasoning_agent.py`, for a problem
the routing-mapping tool judged needs multi-step reasoning, or `chatbot.py`, for one it judged simple enough
for a single-call chatbot. The routing decision's `target_kind` (`"reasoning"`, the default for backward
compatibility, or `"chatbot"`) picks which; `--reasoning-agent-token`/`--chatbot-agent-token` each name
*which* registered agent that handoff actually runs as, independently of the routing decision itself - see
their own help text. An unmapped classification result ends the turn in a visible error rather than
guessing a branch; so does a routing decision that wants a hand-off kind this run was never given
credentials for.

Built with LangGraph (a small `StateGraph`: classify -> route -> a conditional edge to short_circuit/handoff/
no_match) and LangChain's `ChatOpenAI` for the one real LLM call this agent makes. That call is never made
directly against a provider: `ChatOpenAI` is pointed at the shared gateway (`base_url`/`api_key`), addressed
by a task-scoped model group ("routing") this agent discovers for itself at startup - exactly like every
other reference agent's calls - with a configurable fallback group. Unlike `reasoning_agent.py`'s litellm-based
`call_llm()`, `ChatOpenAI` needs no `openai/` prefix hack to reach the gateway (verified live while building
this agent - see design.md Decision 3); its concrete model is read from the `x-litellm-model-name` response
header (`include_response_headers=True`), and a fallback group is passed via `extra_body={"fallbacks": [...]}`
(design.md Decision 4).

**Both the classifier's address and the routing model group are self-discovered** (`add-agent-self-discovery`,
`add-custom-model-provider-kind`): this agent calls the platform's `GET /api/ingest/v1/whoami` with its own
`--token` and uses whatever `gateway_model_groups`/`custom_model_endpoints` it computed for this agent's
actual registered name - so this works correctly no matter what the agent is registered as.
`--routing-model-group`/`--classifier-url` are **overrides** - passing one skips discovery for that one thing
entirely and uses exactly what was given. If discovery itself fails (platform unreachable, bad token) and no
override was given, the agent falls back to hardcoded defaults and prints a visible warning, rather than
failing to start.

`--routing-fallback-group` (`add-declared-model-fallback`) names a gateway group to fall back to if the
routing call's primary group is unreachable - unset by default.

The reasoning-handoff branch spawns `agents/reasoning_agent.py` as its own subprocess, with its own
platform token/gateway key (`--reasoning-agent-token`/`--reasoning-agent-gateway-key`) - that subprocess
registers its own turn, under its own agent identity, fully gateway-routed exactly as already proven. The
chatbot-handoff branch (`add-chatbot-handoff`) likewise spawns `agents/chatbot.py` as its own subprocess,
with its own platform token (`--chatbot-agent-token`) - `chatbot.py` never talks to the gateway at all (no
corresponding gateway-key flag exists for it), so it's spawned with a plain Ollama URL instead
(`--chatbot-agent-ollama-url`). `chatbot.py` itself has no self-discovery of its own model (unlike
`reasoning_agent.py`'s group-name discovery), so this agent discovers the chatbot target's declared model
on its behalf via `whoami()`, using the target's own token, and passes it explicitly as `--model`. Either
flag is optional - a run that never needs a given hand-off kind need not supply credentials for it, but a
routing decision that *does* want that kind without the matching flag ends the turn in a visible error.
This orchestrator's own turn records the hand-off and its result as a `tool` span, never the sub-agent's own
LLM spans.

**add-shared-control-plane.** By default (`--routing catalog`) the router does not classify or route by itself: it
asks the platform for a route from the **shared task catalog** (`client.route()`, `POST /api/control/v1/route`) -
the same catalog, guards, intents and kind binding hosted catalog routers use - and the platform makes the
classification and routing calls on its behalf, under the control plane. The decision names the hand-off kind and
the request's data classification, which the router passes to the child together with the route id, so the child is
classified at least as strictly. `--routing rules` keeps the original classify -> route -> `routes.yaml` path for
the parity suite; it resolves the mapping through the platform's registered `routing-rules` connector
(`client.tool(...)`) rather than a locally started MCP server, and its routing call carries the control headers.
Hand-off targets receive their credentials through the environment (`EVAL_AGENT_TOKEN`, `EVAL_GATEWAY_KEY`), never
as command-line arguments; the router's own and its targets' credentials can come from the environment too
(`EVAL_AGENT_TOKEN`, `EVAL_GATEWAY_KEY`, `EVAL_REASONING_AGENT_TOKEN`, `EVAL_REASONING_AGENT_GATEWAY_KEY`,
`EVAL_CHATBOT_AGENT_TOKEN`, `EVAL_CHATBOT_AGENT_GATEWAY_KEY`). The chatbot target now answers through the gateway, so
it needs its own gateway key (`--chatbot-agent-gateway-key`).

Usage:
    # the normal case - routing group and classifier address are discovered from this agent's own registration:
    python -m classifier_router_agent --platform-url http://localhost:8000 --token <ingest-token> \
        --gateway-url http://localhost:4000 --gateway-key <this-agent's-virtual-key> \
        --reasoning-agent-token <reasoning-agent's-ingest-token> \
        --reasoning-agent-gateway-key <reasoning-agent's-virtual-key> \
        --chatbot-agent-token <chatbot-agent's-ingest-token> \
        --problem "Apple stock surged today after a strong earnings report."
    # override discovery (e.g. to point this run at a different agent's group, or a different classifier):
    python -m classifier_router_agent --platform-url ... --token ... --gateway-url ... --gateway-key ... \
        --routing-model-group my-router__routing --classifier-url http://127.0.0.1:9999 \
        --reasoning-agent-token ... --reasoning-agent-gateway-key ... --problem "..."
    # with a configured fallback for the routing call:
    python -m classifier_router_agent --platform-url ... --token ... --gateway-url ... --gateway-key ... \
        --routing-fallback-group my-router__routing__fallback \
        --reasoning-agent-token ... --reasoning-agent-gateway-key ... --problem "..."
"""

from __future__ import annotations

import argparse
import contextvars
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any, TypedDict

import httpx
import openai
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langchain_openai import ChatOpenAI
from langgraph.graph import END, StateGraph

sys.path.insert(0, str(Path(__file__).resolve().parent))
from eval_agent_sdk import AgentClient, control_headers, whoami  # noqa: E402

AGENTS_DIR = Path(__file__).resolve().parent

# The gateway's Router model group this agent uses by default (`add-litellm-gateway-infra`'s convention),
# and the context-classifier's default address (confirmed live at this address while drafting this change) -
# both hardcoded only as a last-resort fallback for when self-discovery itself fails; see the module docstring.
ROUTING_MODEL_GROUP = "classifier-router-agent__routing"
DEFAULT_CLASSIFIER_URL = "http://127.0.0.1:8765"

RESOLVE_ROUTE_TOOL = "resolve_route"
ROUTING_SYSTEM_PROMPT = (
    "You are a routing assistant for an AI agent platform. You will be given a problem and a "
    "context-classifier's result for it, as a JSON object keyed by classifier task. Call the resolve_route "
    "tool exactly once, passing that exact JSON object as its `classification` argument, and set its "
    "`complexity` argument to 'simple' if the problem is a factual lookup, definition, greeting or short "
    "conversational question answerable in one step, or 'reasoning' if it needs math, logic, code, "
    "multi-step analysis, planning or comparison. Do "
    "not call any other tool, and do not call resolve_route more than once. Do not answer, solve or comment "
    "on the problem itself - your only job is to make that one tool call."
)
ROUTING_RETRY_PROMPT = (
    "You did not call the resolve_route tool. Do not reply with text. Call resolve_route now, passing the "
    "classifier result above, unchanged, as its `classification` argument."
)
COMPLEXITY_LABELS = ("simple", "reasoning")
# One normal attempt plus one corrective retry - still bounded, never an open-ended loop.
ROUTING_MAX_ATTEMPTS = 2


class RoutingToolNotCalled(RuntimeError):
    """The routing LLM did not call `resolve_route` - a visible error for that turn, never guessed (design.md
    Risks)."""


class NoRouteMatched(RuntimeError):
    """The routing-mapping tool found no matching rule for this classification result (spec `reference-agents`:
    "An unmapped classification result does not guess a target")."""


# ------------------------------------------------------------------ classify (non-LLM, gateway-exempt)
def classify(classifier_url: str, problem: str, *, timeout: float = 30.0) -> dict:
    """One HTTP call to the external context-classifier service's `/classify` (design.md Context: a local,
    pre-trained multi-task text classifier - not a generative model, makes no LLM API call of its own, and is
    explicitly exempt from this agent's gateway-only constraint). Returns the `results` object: `{task:
    {"label": ..., "confidence": ..., "probabilities": {...}}}`."""
    resp = httpx.post(f"{classifier_url}/classify", json={"text": problem}, timeout=timeout)
    resp.raise_for_status()
    return resp.json()["results"]


# ------------------------------------------------------------------ resolve_route (the platform's connector)
ROUTING_CONNECTOR = "routing-rules"
# The turn's AgentClient, so `call_resolve_route(classification)` keeps its one-argument shape (tests replace it).
_CLIENT: contextvars.ContextVar[AgentClient | None] = contextvars.ContextVar("router_client", default=None)


def call_resolve_route(classification: dict) -> dict:
    """`--routing rules`: resolves a classification through the platform's registered `routing-rules` connector
    (add-shared-control-plane D10) - the same `routes.yaml` server, called and recorded by the control plane, never
    a tool server this process starts itself."""
    client = _CLIENT.get()
    if client is None:
        raise RuntimeError("no AgentClient for this turn: resolve_route goes through the platform's connector")
    return json.loads(client.tool(ROUTING_CONNECTOR, RESOLVE_ROUTE_TOOL, {"classification": classification}))


def _concrete_model(resp, requested_model: str) -> str:
    """The real deployment that answered a gateway-routed call, not the group alias - mirrors
    reasoning_agent.py's `_concrete_model`, but reads `ChatOpenAI`'s own `x-litellm-model-name` response
    header directly (via `include_response_headers=True`), with no `llm_provider-` prefix digging needed -
    that prefix is specific to litellm's raw `completion()` client, not `ChatOpenAI` (verified live while
    building this agent). Falls back to the requested model string when the header isn't present, so a span
    is never left without a model."""
    headers = (resp.response_metadata or {}).get("headers") or {}
    return headers.get("x-litellm-model-name") or requested_model


def _usage(resp) -> dict:
    tu = (resp.response_metadata or {}).get("token_usage") or {}
    return {"prompt_tokens": tu.get("prompt_tokens"), "completion_tokens": tu.get("completion_tokens")}


def make_routing_llm(
    gateway_url: str, gateway_key: str, model: str, *, fallback_group: str | None = None, timeout: float = 60.0,
    headers: dict[str, str] | None = None,
) -> ChatOpenAI:
    """A `ChatOpenAI` pointed at the shared gateway - no `openai/` prefix needed (design.md Decision 3). `headers`
    are the control plane's turn / classification headers (add-shared-control-plane)."""
    kwargs: dict[str, Any] = {
        "model": model,
        "base_url": gateway_url,
        "api_key": gateway_key,
        "timeout": timeout,
        "include_response_headers": True,
    }
    if headers:
        kwargs["default_headers"] = dict(headers)
    if fallback_group:
        # The gateway's `fallbacks` field is litellm-proxy-specific, not standard OpenAI chat-completions -
        # `extra_body` passes it through verbatim (design.md Decision 4, verified live against the gateway).
        kwargs["extra_body"] = {"fallbacks": [fallback_group]}
    return ChatOpenAI(**kwargs)


def routing_decision(
    llm: ChatOpenAI, classification: dict, call_tool=call_resolve_route, *, system_prompt: str | None = None,
    problem: str | None = None,
) -> tuple[dict, str, dict]:
    """The bounded routing step: one LLM call (bound with the `resolve_route` tool, required to call it),
    executing only the first tool call it requests, and using that tool's own return value directly as the
    final routing decision (design.md Decision 5 - revised during implementation to drop an earlier draft's
    confirmatory second LLM call: every scenario in spec `reference-agents` is satisfied by the tool's own
    result, without depending on a model to correctly restate a JSON object verbatim).

    Returns `(decision, concrete_model, usage)` - the concrete model and usage are this one LLM call's,
    recorded as the turn's single "routing" span; `call_tool` is injectable for tests.

    `system_prompt` (`add-agent-playground`) is appended to the hardcoded `ROUTING_SYSTEM_PROMPT` as
    additional instructions - never replacing it, since the routing contract (call resolve_route) must
    survive any playground prompt/skill. A model that answers in text is given one corrective retry; a
    tool call written out as text (common for local Ollama models) is recovered rather than rejected."""
    tool_schema = {
        "type": "function",
        "function": {
            "name": RESOLVE_ROUTE_TOOL,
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
    human = f"Classifier result:\n{json.dumps(classification)}"
    if problem is not None:
        human = f"Problem:\n{problem}\n\n{human}"
    messages = [SystemMessage(_routing_system_prompt(system_prompt)), HumanMessage(human)]
    # `tool_choice=RESOLVE_ROUTE_TOOL` forces the call on providers that honour it (OpenAI, Anthropic, ...).
    # It is NOT enough on its own: the local gateway's `ollama_chat/*` deployments have no `tool_choice`
    # at all - litellm pops it from every `ollama_chat` request (`OllamaChatConfig.map_openai_params`) - so it is silently dropped there and the
    # model is free to answer in plain text (or, for qwen-style models, to write the call as text inside
    # `<tool_call>` tags instead of as a structured tool call). Hence the text-recovery and the one
    # bounded corrective retry below.
    bound = llm.bind_tools([tool_schema], tool_choice=RESOLVE_ROUTE_TOOL)
    usage_total = {"prompt_tokens": None, "completion_tokens": None}
    response = None
    call = None
    for attempt in range(ROUTING_MAX_ATTEMPTS):
        response = bound.invoke(messages)
        _add_usage(usage_total, _usage(response))
        call = _first_resolve_route_call(response)
        if call is not None:
            break
        if attempt + 1 < ROUTING_MAX_ATTEMPTS:
            messages = [
                *messages,
                AIMessage(_text_content(response)),
                HumanMessage(ROUTING_RETRY_PROMPT),
            ]
    if call is None:
        snippet = _text_content(response).strip()[:300]
        raise RoutingToolNotCalled(
            f"the routing model did not call resolve_route after {ROUTING_MAX_ATTEMPTS} attempt(s)"
            + (f"; it replied: {snippet!r}" if snippet else "")
        )
    args = call.get("args") or {}
    tool_input = args.get("classification")
    if not isinstance(tool_input, dict) or not tool_input:
        # A model that called the tool but mangled/omitted its argument - the classifier's own result is
        # what the tool is defined to take, so pass that through rather than an empty/garbled object.
        tool_input = classification
    if problem is not None:
        # The topic-only classifier says nothing about how much reasoning a problem needs (a factual
        # "What is the capital of Finland?" can land on any ag_news topic and used to fall through to the
        # reasoning catch-all). The routing model's own `complexity` judgement - or, if it omitted/garbled
        # it, a deterministic heuristic - is added as one more classifier-shaped task that routes.yaml
        # matches on before the topic rules.
        complexity = args.get("complexity")
        source = "routing_llm"
        if complexity not in COMPLEXITY_LABELS:
            complexity, source = heuristic_complexity(problem), "heuristic"
        tool_input = {**tool_input, "complexity": {"label": complexity, "confidence": 1.0, "source": source}}
    decision = call_tool(tool_input)
    model = _concrete_model(response, llm.model_name)
    return decision, model, usage_total


_REASONING_CUES = re.compile(
    r"\b(prove|proof|derive|calculate|compute|solve|evaluate|integral|derivative|equation|simplify|"
    r"step[- ]by[- ]step|explain why|why does|why do|how many|how much|compare|contrast|analy[sz]e|"
    r"plan|design|optimi[sz]e|algorithm|code|program|function|debug|implement|puzzle|riddle|"
    r"probability|estimate|trade-?offs?|pros and cons)\b",
    re.IGNORECASE,
)
_MATH_EXPR = re.compile(r"\d\s*[-+*/^=×÷]\s*\d|\d\s*x\b|\bx\s*\^")


def heuristic_complexity(problem: str) -> str:
    """Deterministic fallback for when the routing model doesn't supply `complexity`: 'reasoning' for long
    problems, arithmetic/algebra, or explicit reasoning cues; 'simple' otherwise."""
    text = problem.strip()
    if len(text) > 280 or text.count("?") > 1 or _MATH_EXPR.search(text) or _REASONING_CUES.search(text):
        return "reasoning"
    return "simple"


def _routing_system_prompt(extra: str | None) -> str:
    """The routing contract (`ROUTING_SYSTEM_PROMPT`) is always kept. A playground `--system-prompt`/`--skill`
    used to *replace* it outright, leaving the model with no instruction to call resolve_route at all - so a
    custom prompt (e.g. "be a helpful assistant") reliably produced RoutingToolNotCalled. Extra instructions
    are now appended as additional context instead."""
    if not extra or extra.strip() == ROUTING_SYSTEM_PROMPT:
        return ROUTING_SYSTEM_PROMPT
    return f"{ROUTING_SYSTEM_PROMPT}\n\nAdditional instructions:\n{extra}"


def _text_content(response) -> str:
    content = getattr(response, "content", "") or ""
    if isinstance(content, list):  # content blocks
        return "".join(b.get("text", "") if isinstance(b, dict) else str(b) for b in content)
    return str(content)


_THINK_RE = re.compile(r"<think>.*?</think>", re.DOTALL)
_TOOL_CALL_TAG_RE = re.compile(r"<tool_call>\s*(.*?)\s*(?:</tool_call>|$)", re.DOTALL)
_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL)


def _first_resolve_route_call(response) -> dict | None:
    """The first `resolve_route` call the model made - a structured tool call if there is one, otherwise one
    written out as text (qwen/hermes-style `<tool_call>{"name": ..., "arguments": ...}</tool_call>`, a fenced
    JSON block, or a bare JSON object), which local Ollama-backed models commonly emit when the provider
    doesn't enforce `tool_choice`. Returns `{"name", "args"}` or `None`."""
    for tc in getattr(response, "tool_calls", None) or []:
        if tc.get("name") == RESOLVE_ROUTE_TOOL:
            return tc
    text = _THINK_RE.sub("", _text_content(response))
    candidates = [*_TOOL_CALL_TAG_RE.findall(text), *_FENCE_RE.findall(text), text]
    for candidate in candidates:
        obj = _parse_json_object(candidate)
        if not isinstance(obj, dict):
            continue
        if obj.get("name") == RESOLVE_ROUTE_TOOL:
            args = obj.get("arguments", obj.get("parameters", obj.get("args", {})))
            if isinstance(args, str):
                args = _parse_json_object(args) or {}
            return {"name": RESOLVE_ROUTE_TOOL, "args": args if isinstance(args, dict) else {}}
        if set(obj) == {"classification"}:
            return {"name": RESOLVE_ROUTE_TOOL, "args": obj}
    return None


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


def _add_usage(total: dict, usage: dict) -> None:
    for k, v in usage.items():
        if v is not None:
            total[k] = (total.get(k) or 0) + v


# ------------------------------------------------------------------ handoff (reasoning branch)
def _handoff_flags(data_classification: str | None, route_id) -> list[str]:
    flags: list[str] = []
    if data_classification:
        flags += ["--data-classification", data_classification]
    if route_id is not None:
        flags += ["--route-id", str(route_id)]
    return flags


def _child_env(token: str, gateway_key: str | None) -> dict[str, str]:
    """A hand-off child's credentials, through its environment - never on its command line (add-shared-control-
    plane, spec `reference-agents`)."""
    env = {**os.environ, "EVAL_AGENT_TOKEN": token}
    if gateway_key:
        env["EVAL_GATEWAY_KEY"] = gateway_key
    return env


def spawn_reasoning_agent(
    problem: str,
    *,
    platform_url: str,
    reasoning_agent_token: str,
    gateway_url: str,
    reasoning_agent_gateway_key: str,
    otel_endpoint: str | None = None,
    data_classification: str | None = None,
    route_id=None,
    timeout: float = 600.0,
) -> str:
    """Spawns `reasoning_agent.py` as its own subprocess (design.md Decision 8), with its own platform/gateway
    credentials (through its environment) - it registers its own, separate turn under its own agent identity. Its
    `--problem` mode prints exactly the final answer to stdout, so the whole captured, stripped stdout is that
    answer. The router's data classification and route id go with it, so its calls are classified at least as
    strictly."""
    cmd = [sys.executable, "-m", "reasoning_agent", "--platform-url", platform_url, "--gateway-url", gateway_url,
           "--problem", problem, *_handoff_flags(data_classification, route_id)]
    if otel_endpoint:
        cmd += ["--otel-endpoint", otel_endpoint]
    result = subprocess.run(cmd, cwd=str(AGENTS_DIR), capture_output=True, text=True, timeout=timeout,
                            env=_child_env(reasoning_agent_token, reasoning_agent_gateway_key))
    if result.returncode != 0:
        raise RuntimeError(f"reasoning_agent exited with {result.returncode}: {result.stderr.strip()}")
    return result.stdout.strip()


def spawn_chatbot_agent(
    problem: str,
    *,
    platform_url: str,
    chatbot_agent_token: str,
    gateway_url: str = "http://localhost:4000",
    chatbot_agent_gateway_key: str | None = None,
    otel_endpoint: str | None = None,
    data_classification: str | None = None,
    route_id=None,
    timeout: float = 600.0,
) -> str:
    """Spawns `agents/chatbot.py` as its own subprocess, like `spawn_reasoning_agent()`: its own credentials
    through its environment, its own turn. The chatbot answers through the gateway on its own declared model
    (add-shared-control-plane), so it needs its own gateway key."""
    cmd = [sys.executable, "-m", "chatbot", "--platform-url", platform_url, "--gateway-url", gateway_url,
           "--task", problem, *_handoff_flags(data_classification, route_id)]
    if otel_endpoint:
        cmd += ["--otel-endpoint", otel_endpoint]
    result = subprocess.run(cmd, cwd=str(AGENTS_DIR), capture_output=True, text=True, timeout=timeout,
                            env=_child_env(chatbot_agent_token, chatbot_agent_gateway_key))
    if result.returncode != 0:
        raise RuntimeError(f"chatbot exited with {result.returncode}: {result.stderr.strip()}")
    return result.stdout.strip()


# ------------------------------------------------------------------ the graph
class RouterState(TypedDict, total=False):
    turn: Any  # eval_agent_sdk.Turn - spans are recorded directly from inside each node
    problem: str
    classifier_url: str
    llm: Any  # ChatOpenAI bound to the routing group
    platform_url: str
    reasoning_agent_token: str | None
    gateway_url: str
    reasoning_agent_gateway_key: str | None
    chatbot_agent_token: str | None  # add-chatbot-handoff
    chatbot_agent_gateway_key: str | None  # add-shared-control-plane: the chatbot answers through the gateway
    client: Any  # the router's AgentClient (catalog routing)
    handoff_otel_endpoint: str | None  # forwarded as-is to whichever hand-off subprocess is spawned
    classification: dict
    decision: dict
    final_answer: str
    system_prompt: str | None


def _catalog_route_node(state: RouterState) -> dict:
    """add-shared-control-plane (D8): the platform resolves the route from the shared task catalog."""
    t = state["turn"]
    decision = state["client"].route(state["problem"], turn=t)
    t.tool_call(name="route", args={"text": state["problem"]}, result=json.dumps(decision),
                description="The shared task catalog's route for this problem, decided by the platform")
    if decision.get("action") == "handoff" and not decision.get("target_kind"):
        decision["action"] = "no_match"
    return {"decision": decision, "classification": {"catalog": decision.get("catalog"),
                                                     "intent": decision.get("intent")}}


def _classify_node(state: RouterState) -> dict:
    classification = classify(state["classifier_url"], state["problem"])
    # `model` (add-otel-tracing): the classifier is a model/service of its own (a `custom`-kind provider,
    # not a generative one - design.md Context) - naming the endpoint that answered here, the same way an
    # `llm_call()` names its model, makes it visible which service this tool call actually went to.
    state["turn"].tool_call(
        name="classify", args={"text": state["problem"]}, result=json.dumps(classification),
        model=state["classifier_url"],
        description="Multi-task text classifier resolving the problem to per-task labels/probabilities",
    )
    return {"classification": classification}


def _route_node(state: RouterState) -> dict:
    # `call_tool=call_resolve_route` is passed explicitly (not left to routing_decision()'s own default)
    # so it resolves this module global at call time, not def time - letting tests monkeypatch
    # `call_resolve_route` and have it actually take effect here.
    decision, model, usage = routing_decision(
        state["llm"], state["classification"], call_tool=call_resolve_route,
        system_prompt=state.get("system_prompt"), problem=state.get("problem"),
    )
    state["turn"].llm_call(
        model=model,
        output=json.dumps(decision),
        prompt_tokens=usage.get("prompt_tokens"),
        completion_tokens=usage.get("completion_tokens"),
        kind="routing",
    )
    return {"decision": decision}


def _after_route(state: RouterState) -> str:
    action = state["decision"].get("action")
    return action if action in ("short_circuit", "handoff") else "no_match"


def _short_circuit_node(state: RouterState) -> dict:
    final = state["decision"].get("response", "")
    state["turn"].tool_call(
        name="short_circuit", args=state["decision"], result=final,
        description="Answers directly from the routing decision, without handing off to another agent",
    )
    return {"final_answer": final}


def _missing_handoff_credentials_error(target_kind: str) -> RuntimeError:
    flag = "--reasoning-agent-token/--reasoning-agent-gateway-key" if target_kind == "reasoning" else (
        "--chatbot-agent-token"
    )
    return RuntimeError(
        f"the routing decision wants a '{target_kind}' hand-off target, but {flag} "
        f"was not given to this run"
    )


def _handoff_node(state: RouterState) -> dict:
    decision = state["decision"]
    # `target_kind` (add-chatbot-handoff) picks which kind of hand-off target this decision wants -
    # "reasoning" is the default when a routing rule omits it, matching this agent's behavior before
    # this field existed (every existing `routes.yaml` rule, and any other rule set written before
    # this change, still resolves to the reasoning branch unchanged).
    target_kind = decision.get("target_kind", "reasoning")
    if target_kind == "reasoning":
        token, gateway_key = state.get("reasoning_agent_token"), state.get("reasoning_agent_gateway_key")
        if not token or not gateway_key:
            raise _missing_handoff_credentials_error(target_kind)
    elif target_kind == "chatbot":
        token = state.get("chatbot_agent_token")
        if not token:
            raise _missing_handoff_credentials_error(target_kind)
    else:
        raise ValueError(f"routing decision named an unsupported hand-off target_kind: {target_kind!r}")

    # The routing-mapping tool's own `target_agent` is a static config label (e.g. a hardcoded
    # "reasoning-agent"), not this handoff's actual destination - whichever agent the registry
    # resolved this kind's token to could be registered under any name (e.g. "discovery-agent").
    # Discovered here via the same best-effort `whoami()` this agent already uses for its own
    # identity, using the *target's* token instead of this router's own - never blocks the handoff
    # on failure; falls back to the tool's own static label rather than leaving it blank.
    target_agent_name = _discover_agent_name(state["platform_url"], token)
    span_args = {**decision, "target_agent": target_agent_name or decision.get("target_agent")}
    turn = state["turn"]
    handoff = {"data_classification": getattr(turn, "data_classification", None),
               "route_id": getattr(turn, "route_id", None)}
    name = f"handoff_to_{target_kind}_agent"
    description = f"Spawns the reference {target_kind} agent as a subprocess and returns its final answer"
    try:
        if target_kind == "reasoning":
            final = spawn_reasoning_agent(
                state["problem"],
                platform_url=state["platform_url"],
                reasoning_agent_token=token,
                gateway_url=state["gateway_url"],
                reasoning_agent_gateway_key=gateway_key,
                otel_endpoint=state.get("handoff_otel_endpoint"),
                **handoff,
            )
        else:
            final = spawn_chatbot_agent(
                state["problem"],
                platform_url=state["platform_url"],
                chatbot_agent_token=token,
                gateway_url=state["gateway_url"],
                chatbot_agent_gateway_key=state.get("chatbot_agent_gateway_key"),
                otel_endpoint=state.get("handoff_otel_endpoint"),
                **handoff,
            )
    except Exception as exc:
        state["turn"].tool_call(name=name, args=span_args, error=str(exc), description=description)
        raise
    state["turn"].tool_call(name=name, args=span_args, result=final, description=description)
    return {"final_answer": final}


def _no_match_node(state: RouterState) -> dict:
    raise NoRouteMatched(f"no route matched for classification result: {state['classification']!r}")


def build_graph(routing: str = "rules"):
    """`rules`: classify -> route (routes.yaml through the platform's connector); `catalog`: the platform's shared
    task catalog decides the route (add-shared-control-plane)."""
    g = StateGraph(RouterState)
    if routing == "catalog":
        g.add_node("route", _catalog_route_node)
        g.set_entry_point("route")
    else:
        g.add_node("classify", _classify_node)
        g.add_node("route", _route_node)
        g.set_entry_point("classify")
        g.add_edge("classify", "route")
    g.add_node("short_circuit", _short_circuit_node)
    g.add_node("handoff", _handoff_node)
    g.add_node("no_match", _no_match_node)
    g.add_conditional_edges(
        "route", _after_route, {"short_circuit": "short_circuit", "handoff": "handoff", "no_match": "no_match"}
    )
    g.add_edge("short_circuit", END)
    g.add_edge("handoff", END)
    g.add_edge("no_match", END)
    return g.compile()


# ------------------------------------------------------------------ one turn
def solve_one(
    client: AgentClient,
    session_id: str,
    gateway_url: str,
    gateway_key: str,
    problem: str,
    *,
    routing_group: str = ROUTING_MODEL_GROUP,
    routing_fallback_group: str | None = None,
    classifier_url: str = DEFAULT_CLASSIFIER_URL,
    platform_url: str,
    reasoning_agent_token: str | None = None,
    reasoning_agent_gateway_key: str | None = None,
    chatbot_agent_token: str | None = None,
    chatbot_agent_gateway_key: str | None = None,
    handoff_otel_endpoint: str | None = None,
    reference: str | None = None,
    system_prompt: str | None = None,
    routing: str = "rules",
) -> str:
    graph = build_graph(routing)
    token = _CLIENT.set(client)
    try:
        with client.turn(session_id, input=problem, reference=reference, system_prompt=system_prompt) as t:
            llm = None if routing == "catalog" else make_routing_llm(
                gateway_url, gateway_key, routing_group, fallback_group=routing_fallback_group,
                headers=control_headers(t))
            result = graph.invoke(
                {
                    "turn": t,
                    "problem": problem,
                    "classifier_url": classifier_url,
                    "llm": llm,
                    "client": client,
                    "platform_url": platform_url,
                    "reasoning_agent_token": reasoning_agent_token,
                    "gateway_url": gateway_url,
                    "reasoning_agent_gateway_key": reasoning_agent_gateway_key,
                    "chatbot_agent_token": chatbot_agent_token,
                    "chatbot_agent_gateway_key": chatbot_agent_gateway_key,
                    "handoff_otel_endpoint": handoff_otel_endpoint,
                    "system_prompt": system_prompt,
                }
            )
            final = result["final_answer"]
            t.finish(final)
    finally:
        _CLIENT.reset(token)
    return final


# ------------------------------------------------------------------ self-discovery
def _resolve_routing_group_and_classifier_url(
    platform_url: str, token: str, explicit_group: str | None, explicit_classifier_url: str | None
) -> tuple[str, str]:
    """The routing gateway group name and the classifier's address for this run (design.md Decisions 2 and
    9 - a single-task analogue of `reasoning_agent.py`'s `_resolve_model_groups()`, extended to also resolve
    a `custom`-kind dependency's address via `whoami()`'s `custom_model_endpoints`
    (`add-custom-model-provider-kind`), rather than only a gateway group name). An explicit override always
    wins for its own value and is never second-guessed; when both are already explicit, `whoami()` isn't
    called at all. Otherwise calls `whoami()` once and uses its `gateway_model_groups`/`custom_model_endpoints`
    for whichever value has no explicit override. If that call itself fails, prints a visible warning and
    falls back to the hardcoded defaults for any value still unresolved - the agent still starts either way."""
    if explicit_group is not None and explicit_classifier_url is not None:
        return explicit_group, explicit_classifier_url

    discovered: dict = {}
    try:
        discovered = whoami(platform_url, token)
    except httpx.HTTPError as exc:
        print(
            f"warning: could not discover this agent's routing group/classifier address ({exc}); falling "
            f"back to {ROUTING_MODEL_GROUP!r}/{DEFAULT_CLASSIFIER_URL!r} for whatever wasn't explicitly set",
            file=sys.stderr,
        )

    routing_group = explicit_group or discovered.get("gateway_model_groups", {}).get("routing") or ROUTING_MODEL_GROUP
    classifier_entry = discovered.get("custom_model_endpoints", {}).get("classification") or {}
    classifier_url = explicit_classifier_url or classifier_entry.get("base_url") or DEFAULT_CLASSIFIER_URL
    return routing_group, classifier_url


# ------------------------------------------------------------------ CLI
def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Reference classifier-routed multi-agent orchestrator")
    env = os.environ.get
    p.add_argument("--platform-url", required=True)
    p.add_argument("--token", default=env("EVAL_AGENT_TOKEN"), help="This agent's ingest token "
                   "(default: $EVAL_AGENT_TOKEN)")
    p.add_argument("--gateway-url", default=env("EVAL_GATEWAY_URL", "http://localhost:4000"))
    p.add_argument("--gateway-key", default=env("EVAL_GATEWAY_KEY"),
                   help="This agent's own gateway virtual key (default: $EVAL_GATEWAY_KEY). Needed only with "
                   "--routing rules: with the catalog, the platform makes the routing calls.")
    p.add_argument("--routing", choices=["catalog", "rules"], default="catalog",
                   help="catalog (the default): the platform's shared task catalog decides the route. rules: the "
                   "original classify -> routing call -> routes.yaml path (through the routing-rules connector).")
    p.add_argument(
        "--routing-model-group",
        default=None,
        help="Gateway model group for the routing call. Omit (the default) to discover this agent's own "
        f"group from the platform at startup (`add-agent-self-discovery`), falling back to "
        f"{ROUTING_MODEL_GROUP!r} if discovery fails. Pass this to override discovery entirely.",
    )
    p.add_argument(
        "--routing-fallback-group",
        default=None,
        help="Gateway model group to fall back to (`add-declared-model-fallback`) if the routing call's "
        "primary group is unreachable - passed as that request's own 'fallbacks' field. Unset by default.",
    )
    p.add_argument(
        "--classifier-url",
        default=None,
        help="Base URL of the external context-classifier service. Omit (the default) to discover it from "
        f"this agent's own registration (`add-custom-model-provider-kind`), falling back to "
        f"{DEFAULT_CLASSIFIER_URL!r} if discovery fails. Pass this to override discovery entirely.",
    )
    p.add_argument(
        "--reasoning-agent-token",
        default=env("EVAL_REASONING_AGENT_TOKEN"),
        help="The reasoning hand-off target's own ingest token. Required only if a routing decision can "
        "actually resolve to target_kind 'reasoning' (the default when a routing rule omits target_kind) - "
        "omitting it ends such a turn in a visible error rather than silently failing the handoff.",
    )
    p.add_argument(
        "--reasoning-agent-gateway-key",
        default=env("EVAL_REASONING_AGENT_GATEWAY_KEY"),
        help="The reasoning hand-off target's own gateway virtual key. See --reasoning-agent-token.",
    )
    p.add_argument(
        "--chatbot-agent-token",
        default=env("EVAL_CHATBOT_AGENT_TOKEN"),
        help="The chatbot hand-off target's own ingest token (add-chatbot-handoff). Required only if a "
        "routing decision can resolve to target_kind 'chatbot' - omitting it ends such a turn in a "
        "visible error rather than silently failing the handoff.",
    )
    p.add_argument(
        "--chatbot-agent-gateway-key",
        default=env("EVAL_CHATBOT_AGENT_GATEWAY_KEY"),
        help="The chatbot hand-off target's own gateway virtual key: it answers through the gateway "
        "(add-shared-control-plane).",
    )
    # add-otel-tracing: unset (the default, or EVAL_OTEL_ENDPOINT also unset) is a graceful no-op.
    # Also forwarded to the spawned reasoning-agent subprocess on a handoff, so both agents' spans
    # land under their own separate traces in the same Collector/Tempo - point it at e.g.
    # http://localhost:4317. Falls back to EVAL_OTEL_ENDPOINT - the same env var the platform
    # backend itself reads - so setting it once in a shell configures both without needing this
    # flag repeated (the spawned subprocess also inherits this process's environment, so it would
    # pick up EVAL_OTEL_ENDPOINT on its own too - the explicit forward below still matters when
    # --otel-endpoint was passed as a flag rather than via the environment).
    p.add_argument(
        "--otel-endpoint",
        default=os.environ.get("EVAL_OTEL_ENDPOINT"),
        help="OTLP gRPC endpoint for real tracing, e.g. localhost:4317 (default: $EVAL_OTEL_ENDPOINT)",
    )
    p.add_argument(
        "--system-prompt",
        default=None,
        help="Overrides the hardcoded ROUTING_SYSTEM_PROMPT for the routing-decision call "
        "(add-agent-playground). Unset by default.",
    )
    p.add_argument(
        "--skill",
        action="append",
        default=[],
        dest="skills",
        metavar="NAME",
        help="Fetch a named skill's instructions from the platform and prepend them to "
        "--system-prompt (add-agent-playground). Repeatable; applied in the order given.",
    )
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--problem", dest="problem", help="A single problem to answer.")
    g.add_argument(
        "--task", dest="problem",
        help="Alias for --problem (add-agent-playground - a uniform one-shot input flag across every "
        "catalog flavor).",
    )
    return p


def run_once(
    client: AgentClient,
    gateway_url: str,
    gateway_key: str,
    problem: str,
    *,
    routing_group: str,
    routing_fallback_group: str | None,
    classifier_url: str,
    platform_url: str,
    reasoning_agent_token: str | None = None,
    reasoning_agent_gateway_key: str | None = None,
    chatbot_agent_token: str | None = None,
    chatbot_agent_gateway_key: str | None = None,
    handoff_otel_endpoint: str | None = None,
    system_prompt: str | None = None,
    routing: str = "catalog",
) -> None:
    import uuid

    session_id = uuid.uuid4().hex
    try:
        final = solve_one(
            client,
            session_id,
            gateway_url,
            gateway_key,
            problem,
            routing_group=routing_group,
            routing_fallback_group=routing_fallback_group,
            classifier_url=classifier_url,
            platform_url=platform_url,
            reasoning_agent_token=reasoning_agent_token,
            reasoning_agent_gateway_key=reasoning_agent_gateway_key,
            chatbot_agent_token=chatbot_agent_token,
            chatbot_agent_gateway_key=chatbot_agent_gateway_key,
            handoff_otel_endpoint=handoff_otel_endpoint,
            system_prompt=system_prompt,
            routing=routing,
        )
    except (openai.OpenAIError, httpx.HTTPError, RoutingToolNotCalled, NoRouteMatched, RuntimeError) as exc:
        # Covers: a gateway/LLM failure (never silently retried direct against a provider, bypassing the
        # gateway), the classifier being unreachable, the routing model not calling the tool, no route
        # matching, and the reasoning-agent subprocess failing - every one fails the turn visibly.
        raise SystemExit(f"error answering this problem: {exc}") from exc
    print(final)


def _discover_agent_name(platform_url: str, token: str) -> str | None:
    """This agent's own registered name (add-otel-tracing: used for `gen_ai.agent.name` on each turn's
    root span) - a separate, best-effort `whoami()` call (never blocks startup on failure), kept apart
    from `_resolve_routing_group_and_classifier_url()`'s own discovery call above so that function's
    tested return shape (exactly the group name and classifier URL) stays unchanged."""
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
    skill, so `routing_decision()` falls back to the hardcoded `ROUTING_SYSTEM_PROMPT`, exactly as
    before this flag existed."""
    parts = [*skill_instructions, base_prompt] if base_prompt else list(skill_instructions)
    parts = [p for p in parts if p]
    return "\n\n".join(parts) if parts else None


def main(argv: list[str] | None = None) -> None:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    if not args.token:
        parser.error("an ingest token (--token or $EVAL_AGENT_TOKEN) is required")
    if args.routing == "rules" and not args.gateway_key:
        parser.error("--routing rules makes its own routing call, so it needs --gateway-key or $EVAL_GATEWAY_KEY")
    skill_instructions = [_fetch_skill(args.platform_url, args.token, name) for name in args.skills]
    system_prompt = compose_system_prompt(args.system_prompt, skill_instructions)
    routing_group, classifier_url = _resolve_routing_group_and_classifier_url(
        args.platform_url, args.token, args.routing_model_group, args.classifier_url
    )
    client = AgentClient(
        args.platform_url,
        args.token,
        otel_endpoint=args.otel_endpoint,
        service_name="classifier-router-agent",
        agent_name=_discover_agent_name(args.platform_url, args.token),
        # A real LangGraph `StateGraph` (classify -> route -> short_circuit/handoff) run for every
        # turn - a genuine workflow/graph, unlike chatbot.py's single call.
        workflow_name="classifier-router-graph",
    )
    try:
        run_once(
            client,
            args.gateway_url,
            args.gateway_key,
            args.problem,
            routing_group=routing_group,
            routing_fallback_group=args.routing_fallback_group,
            classifier_url=classifier_url,
            platform_url=args.platform_url,
            reasoning_agent_token=args.reasoning_agent_token,
            reasoning_agent_gateway_key=args.reasoning_agent_gateway_key,
            chatbot_agent_token=args.chatbot_agent_token,
            chatbot_agent_gateway_key=args.chatbot_agent_gateway_key,
            handoff_otel_endpoint=args.otel_endpoint,
            system_prompt=system_prompt,
            routing=args.routing,
        )
    finally:
        client.close()


if __name__ == "__main__":
    main()
