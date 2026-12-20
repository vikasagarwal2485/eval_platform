"""Real OpenTelemetry instrumentation for the agent SDK (add-otel-tracing decision 5).

This is the trade-off design.md names explicitly: the SDK was "httpx only" until this change: real
spans need `opentelemetry-sdk` and an OTLP exporter as actual dependencies (see
`agents/requirements.txt`), not an optional/soft one like `pyyaml`'s suite-loading convenience.

GenAI semantic-convention attribute names are still marked experimental upstream, so they're
hardcoded as plain strings here rather than imported from `opentelemetry.semconv`'s own
`_incubating` namespace (whose *module path*, not just the attribute names, could move in a future
release) - bump both the pinned package version and these strings together, deliberately, if the
convention stabilizes with renames. Confirmed directly against the pinned package
(`opentelemetry-semantic-conventions==0.66b1`): every `gen_ai.*` constant it carries, including the
ones already used below, is marked `Deprecated: Moved to the OpenTelemetry GenAI semantic
conventions repository` - this means the convention's development moved to its own dedicated repo
(github.com/open-telemetry/semantic-conventions-genai), not that these attribute names themselves
are being retired; they remain exactly what the (now separately-versioned) spec defines, which is
the other reason this module hardcodes the strings rather than importing the deprecated constants.
"""

from __future__ import annotations

import logging
import os

# Set before importing anything that pulls in `grpc` (the next import does): an agent process is
# exactly the kind of process grpc's own fork-safety notes warn about - it can fork (a tool call
# spawning a subprocess, e.g. classifier_router_agent.py's MCP server and reasoning-agent handoff)
# while this module's OTLP channel is alive. Without these, grpc's C-core "poll" engine (the only
# one available outside Linux, so this is not avoidable by picking a different poller) can spam
# stderr with "FD from fork parent still in poll list" INFO-level noise after such a fork - harmless
# to this SDK's own behavior (it isn't fork-unsafe itself; the host agent process is what forks),
# but very much not something an agent's own terminal output should be cluttered with.
# `setdefault`, not an overwrite: an operator who has set these explicitly is left alone.
os.environ.setdefault("GRPC_ENABLE_FORK_SUPPORT", "1")
os.environ.setdefault("GRPC_VERBOSITY", "ERROR")

from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter  # noqa: E402
from opentelemetry.sdk.resources import Resource  # noqa: E402
from opentelemetry.sdk.trace import TracerProvider  # noqa: E402
from opentelemetry.sdk.trace.export import BatchSpanProcessor  # noqa: E402

log = logging.getLogger(__name__)

GEN_AI_REQUEST_MODEL = "gen_ai.request.model"
GEN_AI_PROVIDER_NAME = "gen_ai.provider.name"
GEN_AI_USAGE_INPUT_TOKENS = "gen_ai.usage.input_tokens"
GEN_AI_USAGE_OUTPUT_TOKENS = "gen_ai.usage.output_tokens"
# The portion of GEN_AI_USAGE_OUTPUT_TOKENS spent on reasoning/thinking (e.g. chain-of-thought) -
# a genuine provider-reported count when the call reports one (none of this platform's current
# reference agents ever do - all local Ollama), otherwise apportioned from `thinking`/`output`
# text length against the call's total completion_tokens and paired with EVAL_REASONING_TOKENS_APPROX
# so an estimate is never presented as a fact (mirrors the Runner's own identical approximation in
# `app/core/metrics.py`'s `thinking_tokens`/`thinking_tokens_approx`).
GEN_AI_USAGE_REASONING_OUTPUT_TOKENS = "gen_ai.usage.reasoning.output_tokens"
# A closed enum ("chat"/"generate_content"/"text_completion"/"embeddings"/"retrieval"/
# "create_agent"/"invoke_agent"/"execute_tool"/"invoke_workflow") naming the *kind of API call* a
# span represents - complementary to, not a replacement for, `EVAL_KIND` below: every one of
# reasoning_agent's four calls is a chat completion ("chat" here, uniformly), so this alone cannot
# tell classify/plan/solve/verify apart - that's still `eval.kind`'s job. Hardcoded per call site
# (never a caller-supplied value): `llm_call()` always reports "chat", `tool_call()` always reports
# "execute_tool" - both are simply what those two SDK methods always are.
GEN_AI_OPERATION_NAME = "gen_ai.operation.name"

# Tool-call attributes: real GenAI semconv (unlike the "request.kind" idea considered and rejected
# for `EVAL_KIND` below - the spec genuinely has nothing like that).
GEN_AI_TOOL_NAME = "gen_ai.tool.name"
GEN_AI_TOOL_DESCRIPTION = "gen_ai.tool.description"
# `gen_ai.tool.type`: the semconv's well-known values, by WHO runs the tool (TOOL_TYPE_* below).
GEN_AI_TOOL_TYPE = "gen_ai.tool.type"
GEN_AI_TOOL_CALL_ID = "gen_ai.tool.call.id"
GEN_AI_TOOL_CALL_ARGUMENTS = "gen_ai.tool.call.arguments"
GEN_AI_TOOL_CALL_RESULT = "gen_ai.tool.call.result"
# GenAI semconv: a chat call's messages (JSON). Set by the hosted runtime, with the input as sent after its
# `pre_model` policies. This SDK does not set the input: an external agent's messages are redacted by the gateway's
# control plane after the SDK sees them, so the SDK's copy would show the unredacted text, not what the model got.
# The gateway records them instead, as forwarded, on its own span in the same trace (add-external-agent-policy-specs
# D11), which the SDK's chat span links to (`HARNESS_GATEWAY_SPAN_ID`).
GEN_AI_INPUT_MESSAGES = "gen_ai.input.messages"
GEN_AI_OUTPUT_MESSAGES = "gen_ai.output.messages"
# "executed on the client-side, where the agent generates parameters for a predefined function, and the client
# executes the logic" - the default: a local function, e.g. a router's own rule lookup
TOOL_TYPE_FUNCTION = "function"
# "executed on the agent-side to directly call external APIs" - a connector (MCP) tool, a classifier service, a
# hand-off to another agent
TOOL_TYPE_EXTENSION = "extension"
# "used by the agent to access and query structured or unstructured external data for retrieval-augmented tasks"
TOOL_TYPE_DATASTORE = "datastore"

# Agent-identity attributes: real GenAI semconv. On a turn's root (`invoke_agent` / `invoke_workflow`) span, they
# name the agent the turn belongs to; `gen_ai.agent.name` is also set on each of its `execute_tool` spans (the agent
# that called the tool - never the tool, never a hand-off's target).
GEN_AI_AGENT_NAME = "gen_ai.agent.name"
GEN_AI_AGENT_ID = "gen_ai.agent.id"
GEN_AI_AGENT_DESCRIPTION = "gen_ai.agent.description"
# true on the outermost invocation only; left unset on a nested one (a hand-off target's turn)
GEN_AI_AGENT_INVOCATION_ROOT = "gen_ai.agent.invocation.root"
GEN_AI_CONVERSATION_ID = "gen_ai.conversation.id"  # the session id
# A tool call that transfers work to another agent (semconv `execute_tool` "agent as a tool" refinement): the target
# agent's name, and `return_to_caller` (the caller waits for the target's answer) or `pass_control`.
GEN_AI_TRANSFER_TARGET_NAME = "gen_ai.transfer.target.name"
GEN_AI_TRANSFER_MODE = "gen_ai.transfer.mode"
GEN_AI_DATA_SOURCE_ID = "gen_ai.data_source.id"  # a retrieval tool's data source (e.g. a knowledge-base connector)
# OTel core: the low-cardinality class of a failure (`_OTHER` when there is none); the message stays in `eval.error`
ERROR_TYPE = "error.type"
SERVER_ADDRESS = "server.address"  # a service a span called, e.g. a classifier endpoint's host
SERVER_PORT = "server.port"

# Workflow-identity: this platform's own name (the current semconv registry names a workflow with `gen_ai.agent.name`
# plus `gen_ai.operation.name = "invoke_workflow"`, both of which are also set); kept for existing queries. Set once on
# a turn's own root span - but unlike
# `gen_ai.agent.*` above, only when the caller actually orchestrates a multi-step workflow within
# one turn (reasoning_agent.py's classify->plan->solve->verify pipeline; classifier_router_agent.py's
# real LangGraph `StateGraph`). Pairs with `GEN_AI_OPERATION_NAME = "invoke_workflow"` on that same
# root span. Does NOT replace `EVAL_KIND`: this names the workflow as a whole (one value for the
# entire turn, identical across every call within it), not which step within it a given call is -
# the same reason `GEN_AI_OPERATION_NAME` alone can't either. Never set unprompted (e.g. not for
# chatbot.py, whose turn is a single call, not a workflow).
GEN_AI_WORKFLOW_NAME = "gen_ai.workflow.name"

EVAL_COST = "eval.cost"  # not part of GenAI semconv (it has no cost attribute) - this platform's own addition
EVAL_ERROR = "eval.error"  # ditto - the error message a failed tool call reported (also in the span status)
# the call's role in its turn (e.g. "classify"/"plan"/"solve"/"verify") - GenAI semconv has no such
# attribute (`gen_ai.operation.name` is a closed enum of API operation types like "chat", not an
# agent's own task labels - every call here would be "chat" alike), so this stays in our own `eval.`
# namespace rather than a fabricated `gen_ai.*` name implying spec compliance that doesn't exist.
EVAL_KIND = "eval.kind"
# Paired with GEN_AI_USAGE_REASONING_OUTPUT_TOKENS whenever that count is an apportioned estimate
# rather than a provider-reported figure - GenAI semconv has no "this number is approximate" flag
# of its own, so this follows the same `eval.*` precedent as EVAL_KIND above. Never set when the
# reasoning-token attribute itself is absent (nothing to caveat).
EVAL_REASONING_TOKENS_APPROX = "eval.reasoning_tokens_approx"


# Span names (GenAI semconv): "{gen_ai.operation.name} {subject}", the subject being the agent, the model or the tool.
def root_operation(workflow_name: str | None) -> str:
    """A turn's root operation: `invoke_workflow` when the code defines the steps, else `invoke_agent`."""
    return "invoke_workflow" if workflow_name is not None else "invoke_agent"


def root_span_name(agent_name: str | None, workflow_name: str | None) -> str:
    op = root_operation(workflow_name)
    return f"{op} {agent_name}" if agent_name else op


def chat_span_name(model: str | None) -> str:
    return f"chat {model}" if model else "chat"


def tool_span_name(tool: str) -> str:
    return f"execute_tool {tool}"


# `gen_ai.provider.name` from the concrete model the gateway reports (`x-litellm-model-name`): LiteLLM's provider
# prefix, mapped to the semconv's well-known value. The platform's gateway writes only these prefixes
# (`app/core/gateway_sync.py`); a model without a known prefix (e.g. a group name a call fell back to) gets none.
_PROVIDER_BY_LITELLM_PREFIX = {
    "openai": "openai",
    "anthropic": "anthropic",
    "azure": "azure.ai.openai",
    "ollama_chat": "ollama",
    "ollama": "ollama",
}


def provider_name(model: str | None) -> str | None:
    prefix, sep, _ = (model or "").partition("/")
    return _PROVIDER_BY_LITELLM_PREFIX.get(prefix) if sep else None


def setup_tracing(otlp_endpoint: str | None, *, service_name: str = "agent") -> TracerProvider | None:
    """This process's own tracer provider for the SDK's spans, or `None` - a graceful no-op, the
    same "unset = off" convention the platform's own backend tracer setup uses - when
    `otlp_endpoint` is unset. Never raises: construction doesn't contact the endpoint at all, and a
    later export failure is the SDK's own `BatchSpanProcessor`'s problem (it logs and drops,
    doesn't raise), not this function's."""
    if not otlp_endpoint:
        return None
    try:
        provider = TracerProvider(resource=Resource.create({"service.name": service_name}))
        # A short export deadline: this is best-effort telemetry, never something an agent's own
        # response path - or a `close()` call flushing on shutdown - should block noticeably on.
        exporter = OTLPSpanExporter(endpoint=otlp_endpoint, insecure=True, timeout=2)
        provider.add_span_processor(BatchSpanProcessor(exporter))
        return provider
    except Exception:
        log.warning("OTel tracer setup failed; this agent's spans are disabled", exc_info=True)
        return None


# Indicative price-per-1k-token figures for a handful of well-known cloud models, duplicated from
# (and must be kept in sync with) `backend/app/data/model_pricing.yaml` - the SDK is a standalone
# package with no path back to the backend's own file. Unpriced (including every local/self-hosted
# model) -> `compute_cost()` returns None, never a fabricated figure, exactly like the backend's.
_PRICES: dict[str, dict[str, float]] = {
    "gpt-4o": {"input_per_1k": 0.0025, "output_per_1k": 0.01},
    "gpt-4o-mini": {"input_per_1k": 0.00015, "output_per_1k": 0.0006},
    "o3-mini": {"input_per_1k": 0.0011, "output_per_1k": 0.0044},
    "claude-3-5-haiku": {"input_per_1k": 0.0008, "output_per_1k": 0.004},
    "claude-sonnet": {"input_per_1k": 0.003, "output_per_1k": 0.015},
}


def compute_cost(model: str | None, prompt_tokens: int | None, completion_tokens: int | None) -> float | None:
    """USD cost for one call, or `None` - never fabricated as 0 - when the model has no price-list
    entry or either token count is missing. Mirrors `backend/app/core/cost.py`'s `compute_cost()`:
    exact match first, then the longest price-list key the model id starts with (a provider often
    reports a dated snapshot, e.g. "gpt-4o-2024-08-06", for a priced family, "gpt-4o")."""
    if not model or prompt_tokens is None or completion_tokens is None:
        return None
    entry = _PRICES.get(model)
    if entry is None:
        candidates = [key for key in _PRICES if model.startswith(key)]
        if candidates:
            entry = _PRICES[max(candidates, key=len)]
    if entry is None:
        return None
    return (prompt_tokens / 1000.0) * entry["input_per_1k"] + (completion_tokens / 1000.0) * entry["output_per_1k"]

# add-shared-control-plane: how the control plane classified and decided a governed call, read from the gateway's
# `x-eval-*` response headers. The classification attributes use the same names a hosted turn's trace does, so one
# query finds both runtimes; they are set on the call's span and (the strictest level of the turn) on its root span.
HARNESS_DATA_CLASSIFICATION = "harness.data_classification"
HARNESS_DATA_CLASSIFICATION_REASONS = "harness.data_classification.reasons"  # e.g. "agent,policy:pii-confidential"
HARNESS_DATA_CLASSIFICATION_CALLER = "harness.data_classification.caller"
HARNESS_DATA_CLASSIFICATION_CALLER_IGNORED = "harness.data_classification.caller_ignored"
HARNESS_DATA_CLASSIFICATION_PII_TYPES = "harness.data_classification.pii_types"  # e.g. "email,person" - never values
HARNESS_SUBSTITUTED_FROM = "harness.model.substituted_from"
# add-external-agent-policy-specs (D7): what the policies of a decision redacted, as counts - for example
# `pre_model:request-pii:agent:email=1,person=1` - never any text; and the governance revision it was made under.
HARNESS_POLICY_REDACTIONS = "harness.policy.redactions"
HARNESS_GOVERNANCE_REVISION = "harness.governance.revision"
# the gateway's span for this call (16 hex digits) - it holds the messages as forwarded to the provider
HARNESS_GATEWAY_SPAN_ID = "harness.gateway.span_id"
CONTROL_DECISION = "control.decision"  # allow | substitute | redact | deny
CONTROL_DECISION_ID = "control.decision_id"  # the platform's ledger row
CONTROL_MODE = "control.mode"  # enforce | monitor
CONTROL_WOULD_DECISION = "control.would_decision"  # monitor mode: what enforce would have done
CONTROL_CONNECTOR = "control.connector"  # a connector tool call made through the platform

# response header -> span attribute
CONTROL_HEADER_ATTRIBUTES = {
    "x-eval-decision": CONTROL_DECISION,
    "x-eval-decision-id": CONTROL_DECISION_ID,
    "x-eval-control-mode": CONTROL_MODE,
    "x-eval-would-decision": CONTROL_WOULD_DECISION,
    "x-eval-data-classification": HARNESS_DATA_CLASSIFICATION,
    "x-eval-data-classification-reasons": HARNESS_DATA_CLASSIFICATION_REASONS,
    "x-eval-data-classification-caller": HARNESS_DATA_CLASSIFICATION_CALLER,
    "x-eval-data-classification-caller-ignored": HARNESS_DATA_CLASSIFICATION_CALLER_IGNORED,
    "x-eval-data-classification-pii-types": HARNESS_DATA_CLASSIFICATION_PII_TYPES,
    "x-eval-substituted-from": HARNESS_SUBSTITUTED_FROM,
    "x-eval-policy-redactions": HARNESS_POLICY_REDACTIONS,
    "x-eval-governance-revision": HARNESS_GOVERNANCE_REVISION,
    "x-eval-gateway-span-id": HARNESS_GATEWAY_SPAN_ID,
    # add-human-handoff-ledger: a `handoff.human` span's attributes (types and ids, never values) - the same names
    # the hosted runtime's span carries
    "handoff.id": "handoff.id",
    "handoff.destination": "handoff.destination",
    "handoff.released_types": "handoff.released_types",
    "handoff.withheld_types": "handoff.withheld_types",
}


def redactions_header(items: list[dict] | None) -> str | None:
    """`[{hook, policy_id, source, type, count}]` (a tool or route answer's `redactions`) in the compact form the
    gateway's `x-eval-policy-redactions` header uses."""
    groups: dict[tuple, list[str]] = {}
    for i in items or []:
        groups.setdefault((i.get("hook"), i.get("policy_id"), i.get("source")), []).append(
            f"{i.get('type')}={i.get('count')}")
    return ";".join(f"{h}:{p}:{s}:{','.join(v)}" for (h, p, s), v in groups.items()) or None
