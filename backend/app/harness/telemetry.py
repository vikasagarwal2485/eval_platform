"""OTel attribute names for hosted turns, ported verbatim from `agents/eval_agent_sdk/tracing.py` (design.md D3).

The backend runtime cannot import the agents' SDK (it is a separate, standalone package), so the constants are
duplicated here; `tests/harness/test_recorder.py` asserts every one equals the SDK's, so the two can never drift.
The `harness.*` attributes are this runtime's own, purely additive ones - no SDK attribute is renamed or removed.
"""

from __future__ import annotations

GEN_AI_REQUEST_MODEL = "gen_ai.request.model"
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
GEN_AI_AGENT_NAME = "gen_ai.agent.name"
GEN_AI_AGENT_ID = "gen_ai.agent.id"
GEN_AI_AGENT_DESCRIPTION = "gen_ai.agent.description"
GEN_AI_WORKFLOW_NAME = "gen_ai.workflow.name"
EVAL_COST = "eval.cost"
EVAL_ERROR = "eval.error"
EVAL_KIND = "eval.kind"
EVAL_REASONING_TOKENS_APPROX = "eval.reasoning_tokens_approx"

# Additive, harness-only attributes (set on the `agent.turn` root span).
HARNESS_RUN_ID = "harness.run_id"
HARNESS_REVISION = "harness.revision"
HARNESS_SPEC_HASH = "harness.spec_hash"
HARNESS_TRAFFIC = "harness.traffic"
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
# add-classification-aware-model-routing (design.md D8)
HARNESS_DATA_CLASSIFICATION = "harness.data_classification"
HARNESS_DATA_CLASSIFICATION_REASONS = "harness.data_classification.reasons"  # e.g. "agent,caller,policy:pii-confidential"
HARNESS_DATA_CLASSIFICATION_CALLER = "harness.data_classification.caller"  # the caller's label, only when one was sent
HARNESS_DATA_CLASSIFICATION_CALLER_IGNORED = "harness.data_classification.caller_ignored"  # true: looser than the agent
HARNESS_DATA_CLASSIFICATION_PII_TYPES = "harness.data_classification.pii_types"  # e.g. "email,person" - never values
HARNESS_SUBSTITUTED_FROM = "harness.model.substituted_from"
# and, per dimension (design.md D15): harness.route.<intent|domain|difficulty>.method / .model

SDK_CONSTANT_NAMES = (
    "GEN_AI_REQUEST_MODEL",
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
    "GEN_AI_AGENT_NAME",
    "GEN_AI_AGENT_ID",
    "GEN_AI_AGENT_DESCRIPTION",
    "GEN_AI_WORKFLOW_NAME",
    "EVAL_COST",
    "EVAL_ERROR",
    "EVAL_KIND",
    "EVAL_REASONING_TOKENS_APPROX",
)
