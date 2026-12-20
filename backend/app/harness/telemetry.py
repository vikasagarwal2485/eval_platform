"""OTel attribute names for hosted turns, ported verbatim from `agents/eval_agent_sdk/tracing.py` (design.md D3).

The backend runtime cannot import the agents' SDK (it is a separate, standalone package), so the constants are
duplicated here; `tests/harness/test_recorder.py` asserts every one equals the SDK's, so the two can never drift.
The `harness.*` attributes are this runtime's own, purely additive ones - no SDK attribute is renamed or removed.
"""

from __future__ import annotations

GEN_AI_REQUEST_MODEL = "gen_ai.request.model"
GEN_AI_PROVIDER_NAME = "gen_ai.provider.name"
GEN_AI_USAGE_INPUT_TOKENS = "gen_ai.usage.input_tokens"
GEN_AI_USAGE_OUTPUT_TOKENS = "gen_ai.usage.output_tokens"
GEN_AI_USAGE_REASONING_OUTPUT_TOKENS = "gen_ai.usage.reasoning.output_tokens"
GEN_AI_OPERATION_NAME = "gen_ai.operation.name"
GEN_AI_TOOL_NAME = "gen_ai.tool.name"
GEN_AI_TOOL_DESCRIPTION = "gen_ai.tool.description"
GEN_AI_TOOL_TYPE = "gen_ai.tool.type"
GEN_AI_TOOL_CALL_ID = "gen_ai.tool.call.id"
GEN_AI_TOOL_CALL_ARGUMENTS = "gen_ai.tool.call.arguments"
GEN_AI_TOOL_CALL_RESULT = "gen_ai.tool.call.result"
# GenAI semconv: a chat call's messages, as JSON `[{"role", "parts": [{"type": "text", "content"}]}]`. The input is
# recorded as sent - after the `pre_model` policies - so a redaction is visible in the trace.
GEN_AI_INPUT_MESSAGES = "gen_ai.input.messages"
GEN_AI_OUTPUT_MESSAGES = "gen_ai.output.messages"
GEN_AI_AGENT_NAME = "gen_ai.agent.name"
GEN_AI_AGENT_ID = "gen_ai.agent.id"
GEN_AI_AGENT_DESCRIPTION = "gen_ai.agent.description"
GEN_AI_WORKFLOW_NAME = "gen_ai.workflow.name"
GEN_AI_AGENT_INVOCATION_ROOT = "gen_ai.agent.invocation.root"
GEN_AI_CONVERSATION_ID = "gen_ai.conversation.id"
GEN_AI_TRANSFER_TARGET_NAME = "gen_ai.transfer.target.name"
GEN_AI_TRANSFER_MODE = "gen_ai.transfer.mode"
GEN_AI_DATA_SOURCE_ID = "gen_ai.data_source.id"
ERROR_TYPE = "error.type"
SERVER_ADDRESS = "server.address"
SERVER_PORT = "server.port"
CONTROL_CONNECTOR = "control.connector"
TOOL_TYPE_FUNCTION = "function"  # a local function (a router's rule lookup)
TOOL_TYPE_EXTENSION = "extension"  # an external API: a connector tool, a classifier service, another agent
TOOL_TYPE_DATASTORE = "datastore"  # a retrieval source
EVAL_COST = "eval.cost"
EVAL_ERROR = "eval.error"
EVAL_KIND = "eval.kind"
EVAL_REASONING_TOKENS_APPROX = "eval.reasoning_tokens_approx"

# Additive, harness-only attributes (set on the `agent.turn` root span).
HARNESS_RUN_ID = "harness.run_id"
HARNESS_REVISION = "harness.revision"
HARNESS_SPEC_HASH = "harness.spec_hash"
HARNESS_TRAFFIC = "harness.traffic"
# a Test console run whose system prompt / skills replaced the revision's own (test traffic only)
HARNESS_INSTRUCTIONS_OVERRIDE = "harness.instructions.override"
# add-tiered-model-routing (design.md D6): additive attributes on the routing span and on tiered calls.
HARNESS_DIFFICULTY = "harness.difficulty"
HARNESS_DIFFICULTY_SOURCE = "harness.difficulty_source"
HARNESS_TIER_SLOT = "harness.tier.slot"
HARNESS_TIER_SELECTED = "harness.tier.selected"
HARNESS_TIER_USED = "harness.tier.used"
HARNESS_TIER_DIFFICULTY = "harness.tier.difficulty"
HARNESS_TIER_DIFFICULTY_SOURCE = "harness.tier.difficulty_source"
HARNESS_TIER_STEPDOWN_REASON = "harness.tier.stepdown_reason"
# add-harness-task-catalog (design.md D9): the catalog routing decision on the `route` span.
HARNESS_ROUTE_INTENT = "harness.route.intent"
HARNESS_ROUTE_DOMAIN = "harness.route.domain"
HARNESS_ROUTE_BAND = "harness.route.band"
HARNESS_ROUTE_KIND = "harness.route.kind"
HARNESS_ROUTE_CATALOG_VERSION = "harness.route.catalog_version"
HARNESS_ROUTE_DIFFICULTY = "harness.route.difficulty"
# On the `classify` span: whether the classifier settled the turn (`decided`), left dimensions to the routing call
# (`needs_routing`) or triggered a guard (`guarded`), and each left dimension as `dimension:reason`.
HARNESS_CLASSIFY_OUTCOME = "harness.classify.outcome"
HARNESS_CLASSIFY_UNRESOLVED = "harness.classify.unresolved"
# add-classifier-improvement-loop (design.md D10): the combined bundle version of the custom-kind classifier's heads
HARNESS_CLASSIFIER_VERSION = "harness.classifier.version"
# add-classification-aware-model-routing (design.md D8)
HARNESS_DATA_CLASSIFICATION = "harness.data_classification"
HARNESS_DATA_CLASSIFICATION_REASONS = "harness.data_classification.reasons"  # e.g. "agent,caller,policy:pii-confidential"
HARNESS_DATA_CLASSIFICATION_CALLER = "harness.data_classification.caller"  # the caller's label, only when one was sent
HARNESS_DATA_CLASSIFICATION_CALLER_IGNORED = "harness.data_classification.caller_ignored"  # true: looser than the agent
HARNESS_DATA_CLASSIFICATION_PII_TYPES = "harness.data_classification.pii_types"  # e.g. "email,person" - never values
HARNESS_SUBSTITUTED_FROM = "harness.model.substituted_from"
# add-external-agent-policy-specs (D7): a decision's policy redactions as counts, and its governance revision
HARNESS_POLICY_REDACTIONS = "harness.policy.redactions"
HARNESS_GOVERNANCE_REVISION = "harness.governance.revision"
# D11: an external agent's chat span names the gateway span that recorded the messages as forwarded
HARNESS_GATEWAY_SPAN_ID = "harness.gateway.span_id"
# and, per dimension (design.md D15): harness.route.<intent|domain|difficulty>.method / .model

SDK_CONSTANT_NAMES = (
    "GEN_AI_REQUEST_MODEL",
    "GEN_AI_PROVIDER_NAME",
    "GEN_AI_USAGE_INPUT_TOKENS",
    "GEN_AI_USAGE_OUTPUT_TOKENS",
    "GEN_AI_USAGE_REASONING_OUTPUT_TOKENS",
    "GEN_AI_OPERATION_NAME",
    "GEN_AI_TOOL_NAME",
    "GEN_AI_TOOL_DESCRIPTION",
    "GEN_AI_TOOL_TYPE",
    "GEN_AI_TOOL_CALL_ID",
    "GEN_AI_TOOL_CALL_ARGUMENTS",
    "GEN_AI_TOOL_CALL_RESULT",
    "GEN_AI_INPUT_MESSAGES",
    "GEN_AI_OUTPUT_MESSAGES",
    "HARNESS_POLICY_REDACTIONS",
    "HARNESS_GOVERNANCE_REVISION",
    "HARNESS_GATEWAY_SPAN_ID",
    "GEN_AI_AGENT_NAME",
    "GEN_AI_AGENT_ID",
    "GEN_AI_AGENT_DESCRIPTION",
    "GEN_AI_WORKFLOW_NAME",
    "GEN_AI_AGENT_INVOCATION_ROOT",
    "GEN_AI_CONVERSATION_ID",
    "GEN_AI_TRANSFER_TARGET_NAME",
    "GEN_AI_TRANSFER_MODE",
    "GEN_AI_DATA_SOURCE_ID",
    "ERROR_TYPE",
    "SERVER_ADDRESS",
    "SERVER_PORT",
    "CONTROL_CONNECTOR",
    "TOOL_TYPE_FUNCTION",
    "TOOL_TYPE_EXTENSION",
    "TOOL_TYPE_DATASTORE",
    "EVAL_COST",
    "EVAL_ERROR",
    "EVAL_KIND",
    "EVAL_REASONING_TOKENS_APPROX",
)


# Span names (GenAI semconv), identical to the SDK's `tracing.root_span_name` / `chat_span_name` / `tool_span_name`
# (`tests/harness/test_recorder.py` compares them).
def root_operation(workflow_name: str | None) -> str:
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


def semconv_messages(messages: list[dict]) -> str:
    """Chat messages (`{"role", "content"}`) in the GenAI semconv's JSON form for `gen_ai.*.messages`."""
    import json

    out = []
    for m in messages:
        content = m.get("content")
        parts = [{"type": "text", "content": content}] if isinstance(content, str) and content else []
        for tc in m.get("tool_calls") or []:
            fn = tc.get("function") or {}
            parts.append({"type": "tool_call", "id": tc.get("id"), "name": fn.get("name"),
                          "arguments": fn.get("arguments")})
        out.append({"role": m.get("role"), "parts": parts})
    return json.dumps(out, ensure_ascii=False)


# add-human-handoff-ledger (design.md D7): the `handoff.human` span - types and references, never values.
HANDOFF_SPAN_TOOL = "handoff.human"
HANDOFF_ID = "handoff.id"
HANDOFF_DESTINATION = "handoff.destination"
HANDOFF_CHANNEL = "handoff.channel"
HANDOFF_DECISION = "handoff.decision"
HANDOFF_RELEASED_TYPES = "handoff.released_types"
HANDOFF_WITHHELD_TYPES = "handoff.withheld_types"
HANDOFF_DELIVERY = "handoff.delivery"
HANDOFF_EXTERNAL_REF = "handoff.external_ref"
HANDOFF_TRIGGER = "handoff.trigger"
