"""The `harness/v1` agent spec (spec `agent-harness-spec`) as Pydantic models.

These models are the single source of truth for the spec's structure: structural validation, defaults, the
normalised form that is hashed and stored, and the published JSON Schema (`harness/schema/agent-spec.v1.json`,
`make harness-schema`) all come from them. Every model forbids unknown fields, so a typo such as `polices` is an
error naming its path rather than a silently ignored (and therefore disabled) section.

Cross-field rules that need the whole document (profile/driver agreement, slot usage, template variables, ...)
live in `validate.py`, which reports every violation at once with its path.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Discriminator, Field, Tag, field_validator, model_validator

from app.schemas import DeclaredModelSpec

API_VERSION = "harness/v1"
PROFILES: tuple[str, ...] = ("chatbot", "reasoning", "router", "classification", "qa", "generation")
HOOKS: tuple[str, ...] = ("input", "pre_model", "post_model", "pre_tool", "post_tool", "output")
DATA_CLASSIFICATIONS: tuple[str, ...] = ("public", "internal", "confidential", "restricted")

Profile = Literal["chatbot", "reasoning", "router", "classification", "qa", "generation"]
Hook = Literal["input", "pre_model", "post_model", "pre_tool", "post_tool", "output"]
DataClassification = Literal["public", "internal", "confidential", "restricted"]

# Which drivers each profile may use (spec: "A spec declares one of a fixed set of profiles").
PROFILE_DRIVERS: dict[str, tuple[str, ...]] = {
    "chatbot": ("single_shot",),
    "classification": ("single_shot",),
    "generation": ("single_shot",),
    "reasoning": ("pipeline",),
    "qa": ("pipeline",),
    "router": ("router",),
}

_ID_PATTERN = r"^[A-Za-z_][A-Za-z0-9_-]{0,63}$"
_NAME_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9 ._-]{0,199}$"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ------------------------------------------------------------------ instructions
class Instructions(_Strict):
    """The agent's system prompt and skills. Skills' instructions are prepended, in declared order, ahead of the
    system prompt, joined by blank lines - exactly the scripts' `compose_system_prompt`."""

    system_prompt: str | None = None
    skills: list[str] = []


# ------------------------------------------------------------------ drivers
class HistoryConfig(_Strict):
    enabled: bool = False
    max_turns: int = Field(default=20, ge=1, le=200)


class SingleShotDriver(_Strict):
    type: Literal["single_shot"]
    model: str = Field(default="default", min_length=1, description="The model slot every call uses.")
    # `None` = the profile's default: enabled (20 turns) for `chatbot`, disabled otherwise.
    history: HistoryConfig | None = None
    kind: str | None = Field(default=None, description="Optional `eval.kind` label recorded on the call's span.")
    # Off by default: the chatbot script records no thinking text for its single call.
    record_thinking: bool = False


class LlmStep(_Strict):
    id: str = Field(pattern=_ID_PATTERN)
    type: Literal["llm"]
    model: str = Field(min_length=1, description="The model slot this step calls.")
    prompt: str = Field(min_length=1, description="Template: {input}, {steps.<id>.output}, {history} (the conversation "
                        "so far); {{ and }} escape braces.")
    system_prompt: bool = Field(default=True, description="Whether the composed system prompt is sent.")
    record_thinking: bool = Field(default=True, description="Whether the call's thinking text is recorded.")
    kind: str | None = Field(default=None, description="The `eval.kind` span label; defaults to the step id.")


class ToolStep(_Strict):
    id: str = Field(pattern=_ID_PATTERN)
    type: Literal["tool"]
    connector: str = Field(min_length=1)
    tool: str = Field(min_length=1)
    # Every string value (at any depth) is a template, rendered like an llm step's prompt.
    arguments: dict[str, Any] = {}


PipelineStep = Annotated[LlmStep | ToolStep, Field(discriminator="type")]


class PipelineDriver(_Strict):
    type: Literal["pipeline"]
    steps: list[PipelineStep] = Field(min_length=1)
    output: str | None = Field(default=None, description="The step whose output is the turn's output; default last.")
    workflow_name: str | None = None

    def output_step(self) -> str:
        return self.output or self.steps[-1].id


class RoutingInstructions(_Strict):
    """Optional additions to the catalog's generated routing call."""

    system_prompt: str = Field(min_length=1, description="Appended to the generated routing contract as additional "
                               "instructions; never replaces it.")
    retry_prompt: str = Field(min_length=1, description="The corrective message sent when no tool call is found.")
    max_attempts: int = Field(default=2, ge=1, le=5)


class CatalogRules(_Strict):
    """add-harness-task-catalog (design.md D4, D7): routes are resolved in-process from the named shared task catalog."""

    catalog: str = Field(min_length=1, description="Name of the task catalog (e.g. `tasks`).")


class RouterDriver(_Strict):
    """A router routes by the shared task catalog only (add-harness-task-catalog): classify, complete what the
    classifier cannot say with one forced routing call, resolve guards -> intent -> band override -> `kind_map`, then
    short-circuit or hand off with the difficulty, intent and domain."""

    type: Literal["router"]
    classifier: str = Field(
        min_length=1, description="Model slot of the classifier: a custom-kind model, or a chat model.",
    )
    routing_model: str = Field(min_length=1, description="Model slot of the routing call.")
    # The routing contract is generated from the catalog; these only add to it.
    routing: RoutingInstructions | None = Field(default=None, exclude_if=lambda v: v is None)
    rules: CatalogRules
    handoff_targets: list[str] = Field(default=[], description="Registered names of the hosted hand-off targets.")
    workflow_name: str | None = None
    # add-harness-task-catalog (design.md D4, D7, D8): `kind_map` binds a catalog target kind to one of this router's
    # own kinds (or `error`), and `shadow_classifier` names a slot whose signal is recorded for comparison but never
    # used. Both are omitted from the normalised form while unset.
    kind_map: dict[str, str] = Field(
        default_factory=dict, exclude_if=lambda v: not v,
        description="Catalog kind -> this router's kind (or `error`), e.g. {qa: chatbot}.",
    )
    shadow_classifier: str | None = Field(
        default=None, exclude_if=lambda v: v is None,
        description="A classifier measured alongside, never used for routing: a model reference, or a model slot.",
    )

    @model_validator(mode="before")
    @classmethod
    def _drop_retired_defaults(cls, data: Any) -> Any:
        """Catalog routers stored before classic rules routing was removed carry `handoff_kinds: []` (and possibly
        `emit_difficulty: false`); those defaults mean nothing now and are dropped. A real value is still rejected."""
        if isinstance(data, dict):
            data = dict(data)
            if data.get("handoff_kinds") == []:
                data.pop("handoff_kinds")
            if data.get("emit_difficulty") is False:
                data.pop("emit_difficulty")
        return data


Driver = Annotated[SingleShotDriver | PipelineDriver | RouterDriver, Field(discriminator="type")]


# ------------------------------------------------------------------ connectors
class ConnectorUse(_Strict):
    name: str = Field(min_length=1)
    tools: list[str] = Field(min_length=1, description="The tools of this connector the spec may call.")


# ------------------------------------------------------------------ policies
class _PolicyBase(_Strict):
    id: str = Field(pattern=_ID_PATTERN)
    hooks: list[Hook] = Field(min_length=1)
    enabled: bool = True


class InputLengthConfig(_Strict):
    max_chars: int = Field(ge=1)


class InputLengthPolicy(_PolicyBase):
    type: Literal["input_length"]
    action: Literal["deny"] = "deny"
    config: InputLengthConfig


class PatternGuardConfig(_Strict):
    patterns: list[str] = Field(min_length=1)
    replacement: str = "[REDACTED]"
    ignore_case: bool = True


class PatternGuardPolicy(_PolicyBase):
    type: Literal["pattern_guard"]
    # `classify` (add-classification-aware-model-routing, design.md D1): detect only - never deny or redact - so the
    # match can raise the request's data classification through `classify_as`.
    action: Literal["deny", "redact", "classify"] = "deny"
    config: PatternGuardConfig
    classify_as: DataClassification | None = Field(
        default=None, exclude_if=lambda v: v is None,
        description="A match on the input raises the request's data classification to at least this level.",
    )


# add-pii-entity-detection: `person` and `address` are found by an in-process entity model and are opt-in - the default
# `types` stay the five pattern-based ones, so no existing policy changes behaviour.
PiiType = Literal["email", "phone", "card", "ip", "national_id", "person", "address"]
ENTITY_PII_TYPES = ("person", "address")


class PiiConfig(_Strict):
    types: list[PiiType] = ["email", "phone", "card", "ip", "national_id"]


class PiiPolicy(_PolicyBase):
    type: Literal["pii"]
    action: Literal["deny", "redact", "classify"] = "redact"
    config: PiiConfig = PiiConfig()
    classify_as: DataClassification | None = Field(
        default=None, exclude_if=lambda v: v is None,
        description="A match on the input raises the request's data classification to at least this level.",
    )


class OutputSchemaConfig(_Strict):
    # Neither given: the spec's `output.labels` / `output.json_schema` are used.
    labels: list[str] | None = None
    json_schema: dict[str, Any] | None = None
    on_fail: Literal["deny", "retry_once"] = "deny"
    retry_prompt: str | None = None


class OutputSchemaPolicy(_PolicyBase):
    type: Literal["output_schema"]
    action: Literal["deny"] = "deny"
    config: OutputSchemaConfig = OutputSchemaConfig()


Policy = Annotated[
    InputLengthPolicy | PatternGuardPolicy | PiiPolicy | OutputSchemaPolicy, Field(discriminator="type")
]

# Which hooks each policy type supports (spec: "rejected at validation if it names a hook point its type does
# not support").
POLICY_HOOKS: dict[str, tuple[str, ...]] = {
    "input_length": ("input",),
    "pattern_guard": HOOKS,
    "pii": HOOKS,
    "output_schema": ("post_model", "output"),
}


# ------------------------------------------------------------------ budgets, output, governance
class Budgets(_Strict):
    """Per-turn budgets; any omitted budget takes the platform default (`budgets.PLATFORM_DEFAULTS`), and every
    budget is bounded by the org baseline's cap."""

    max_llm_calls: int | None = Field(default=None, ge=1)
    max_tool_calls: int | None = Field(default=None, ge=0)
    max_total_tokens: int | None = Field(default=None, ge=1)
    max_cost_usd: float | None = Field(default=None, gt=0)
    timeout_s: float | None = Field(default=None, gt=0)
    max_handoff_depth: int | None = Field(default=None, ge=0)
    # Per agent, not per turn: how many invocations of this agent may run at once.
    max_concurrent_turns: int | None = Field(default=None, ge=1)


class OutputSpec(_Strict):
    labels: list[str] | None = None
    json_schema: dict[str, Any] | None = None


class EvalGate(_Strict):
    suite: str = Field(min_length=1, description="Name of the test suite to replay.")
    categories: list[str] = []
    min_pass_rate: float = Field(ge=0, le=1)


class Governance(_Strict):
    owner: str | None = None
    data_classification: DataClassification = "internal"
    eval_gate: EvalGate | None = None
    # Deprecated (add-classification-aware-model-routing D3): slot -> slot. Declare `policy_fallback` on the slot's
    # model instead; this is still honoured for stored revisions but rejected for new ones.
    policy_fallbacks: dict[str, str] = Field(
        default_factory=dict, exclude_if=lambda v: not v,
        description="Deprecated: declare `policy_fallback` on the slot's model instead.",
    )


class Escalation(_Strict):
    """add-human-handoff-ledger: where the agent may escalate a conversation to a person (org-baseline destination
    ids) and which personal-data types it may release unredacted. The destination's own allowance and org policy
    can only narrow `release`, never widen it."""

    destinations: list[str] = Field(min_length=1, description="Org-baseline destination ids the agent may use.")
    release: list[PiiType] = Field(default=[], description="Personal-data types the agent may release unredacted.")
    fallback_reply: str = Field(
        default="I couldn't pass this to a colleague right now. Please try again shortly or contact us directly.",
        description="The reply when a hand-off is denied or cannot be delivered.")
    tool: bool = Field(default=True, description="Offer the built-in `handoff_to_human` tool to the agent's model.")


# ------------------------------------------------------------------ model tiers (add-tiered-model-routing)
TIERS: tuple[str, ...] = ("low", "medium", "high")
Tier = Literal["low", "medium", "high"]


class ModelObject(DeclaredModelSpec):
    """A model given as an object in a harness spec (a slot's or a tier's): the registry's `DeclaredModelSpec` with
    its unset optional fields omitted from the normalised form, so a stored revision shows only what was declared."""

    params: dict[str, Any] | None = Field(default=None, exclude_if=lambda v: v is None)
    fallback: str | None = Field(default=None, min_length=1, max_length=300, exclude_if=lambda v: v is None)


SlotModel = str | ModelObject

# add-classification-aware-model-routing (design.md D3): a slot's inline policy fallback and a model-reference shadow
# classifier get implicit declared keys. `__` is reserved in slot names, so they can never collide with a slot.
POLICY_SUFFIX = "__policy"
SHADOW_KEY = "driver__shadow"


def policy_key(slot: str) -> str:
    return f"{slot}{POLICY_SUFFIX}"


class HarnessModelSpec(ModelObject):
    """A slot's model object in a harness spec: the registry's `DeclaredModelSpec` (model, params, gateway fallback)
    plus `policy_fallback` - the model used instead when the org baseline does not allow this model's provider for a
    request's data classification. Omitted from the normalised form while unset."""

    policy_fallback: str | None = Field(
        default=None, min_length=1, max_length=300, exclude_if=lambda v: v is None,
        description="Model used instead when this model's provider is not allowed for the request's classification.",
    )


class TieredSlot(_Strict):
    """A slot whose model is chosen per call from its tiers by difficulty (design.md D1). `thresholds[i]` is the
    difficulty from which the (i+1)-th declared tier (in low < medium < high order) applies; a threshold of 1 makes
    the tiers above it unreachable by difficulty while still declared."""

    tiers: dict[Tier, SlotModel] = Field(min_length=2, description="Two or more of low / medium / high.")
    default: Tier = Field(description="The tier used when the run has no difficulty.")
    thresholds: list[float] = Field(description="One per adjacent pair of declared tiers, non-decreasing in (0, 1].")
    policy_fallback: str | None = Field(
        default=None, min_length=1, max_length=300, exclude_if=lambda v: v is None,
        description="Model used when no tier's provider is allowed for the request's classification.",
    )

    def ordered_tiers(self) -> list[str]:
        return [t for t in TIERS if t in self.tiers]

    def select(self, difficulty: float | None) -> str:
        """The lowest tier whose upper threshold exceeds `difficulty` (spec "agent that owns the models selects a
        tier per call"); `default` when there is no difficulty."""
        if difficulty is None:
            return self.default
        tiers = self.ordered_tiers()
        for tier, upper in zip(tiers, self.thresholds, strict=False):
            if difficulty < upper:
                return tier
        # Above every threshold: the highest tier reachable by difficulty (a threshold of 1 cannot be reached,
        # since difficulty is at most 1).
        reachable = [tiers[0]] + [t for t, th in zip(tiers[1:], self.thresholds, strict=False) if th < 1]
        return reachable[-1]


class TieringObjective(_Strict):
    quality_floor: float | None = Field(default=None, ge=0, le=1, description="Target evaluation score.")
    max_cost_per_turn_usd: float | None = Field(default=None, gt=0, description="Hard per-turn cost ceiling.")


class TieringEstimator(_Strict):
    model: str = Field(min_length=1, description="An untiered slot that rates the input's difficulty.")


class Tiering(_Strict):
    objective: TieringObjective = TieringObjective()
    estimator: TieringEstimator | None = None
    expected_completion_tokens: int = Field(
        default=512, ge=1, description="Completion tokens assumed by the cost-ceiling estimate without history."
    )


def _slot_shape(value: Any) -> str:
    if isinstance(value, str):
        return "slot_ref"
    if isinstance(value, TieredSlot) or (isinstance(value, dict) and "tiers" in value):
        return "slot_tiers"
    return "slot_object"


# A slot is a model reference, a model object (`DeclaredModelSpec`) or a tier table. Discriminated by shape so a
# malformed tier table reports only its own errors, not also "unknown field 'tiers'" from the model-object branch.
SlotEntry = Annotated[
    Annotated[str, Tag("slot_ref")] | Annotated[HarnessModelSpec, Tag("slot_object")] | Annotated[TieredSlot, Tag("slot_tiers")],
    Discriminator(_slot_shape),
]


def tier_key(slot: str, tier: str) -> str:
    """The `declared_models` key (and so the gateway group suffix) of one tier of a slot (design.md D2)."""
    return f"{slot}__{tier}"


# ------------------------------------------------------------------ the document
class AgentSpec(_Strict):
    apiVersion: str = Field(description=f"Always `{API_VERSION}`.")
    kind: Literal["AgentSpec"]
    name: str = Field(pattern=_NAME_PATTERN)
    description: str = ""
    profile: Profile
    models: dict[str, SlotEntry] = Field(min_length=1)
    instructions: Instructions = Instructions()
    driver: Driver
    connectors: list[ConnectorUse] = []
    policies: list[Policy] = []
    budgets: Budgets = Budgets()
    output: OutputSpec = OutputSpec()
    governance: Governance = Governance()
    # add-tiered-model-routing: omitted from the normalised form when absent, so untiered specs hash as before.
    tiering: Tiering | None = Field(default=None, exclude_if=lambda v: v is None)
    # add-human-handoff-ledger: omitted from the normalised form when absent, so existing specs hash as before.
    escalation: Escalation | None = Field(default=None, exclude_if=lambda v: v is None)

    @field_validator("apiVersion")
    @classmethod
    def _supported_version(cls, v: str) -> str:
        if v != API_VERSION:
            raise ValueError(f"unsupported apiVersion {v!r}; the supported version is {API_VERSION!r}")
        return v

    # ---------------------------------------------------------------- helpers used across the harness
    def tiered_slots(self) -> dict[str, TieredSlot]:
        return {slot: entry for slot, entry in self.models.items() if isinstance(entry, TieredSlot)}

    def model_entries(self) -> list[tuple[str, str, SlotModel]]:
        """Every concrete model of the spec as `(path, declared key, entry)`: an untiered slot as itself, each tier
        of a tiered slot as `<slot>__<tier>` (design.md D2). Every per-model check and the registry's
        `declared_models` read this, so a tier model is checked exactly like an untiered slot's model."""
        out: list[tuple[str, str, SlotModel]] = []
        for slot, entry in self.models.items():
            if isinstance(entry, TieredSlot):
                for tier in entry.ordered_tiers():
                    out.append((f"models.{slot}.tiers.{tier}", tier_key(slot, tier), entry.tiers[tier]))  # type: ignore[index]
            else:
                out.append((f"models.{slot}", slot, entry))
            fallback = getattr(entry, "policy_fallback", None)
            if fallback is not None:
                # add-classification-aware-model-routing: the inline policy fallback is a model of its own - checked,
                # synced to its own gateway group and covered by the scoped key like any other.
                out.append((f"models.{slot}.policy_fallback", policy_key(slot), fallback))
        shadow = self.shadow_model()
        if shadow is not None:
            out.append(("driver.shadow_classifier", SHADOW_KEY, shadow))
        return out

    def shadow_model(self) -> str | None:
        """A router's shadow classifier given as a model reference (not a slot name) - its implicit key's model."""
        shadow = getattr(self.driver, "shadow_classifier", None)
        if shadow is None or shadow in self.models:
            return None
        return shadow

    def shadow_key(self) -> str | None:
        """The declared key a router's shadow classifier is called through: its slot, or the implicit shadow key."""
        shadow = getattr(self.driver, "shadow_classifier", None)
        if shadow is None:
            return None
        return shadow if shadow in self.models else SHADOW_KEY

    def policy_fallback_key(self, slot: str) -> str | None:
        """The key a slot falls back to when its provider is not allowed: its inline `policy_fallback`, or (stored
        revisions only - deprecated) its `governance.policy_fallbacks` slot."""
        entry = self.models.get(slot)
        if getattr(entry, "policy_fallback", None) is not None:
            return policy_key(slot)
        return self.governance.policy_fallbacks.get(slot)

    def declared_models(self) -> dict[str, str | dict[str, Any]]:
        """The `models` map in the registry's stored `declared_models` shape (design.md D5), tiers flattened, each
        inline policy fallback and a model-reference shadow under their implicit keys."""
        return {
            key: (v if isinstance(v, str) else v.model_dump(exclude_none=True, exclude={"policy_fallback"}))
            for _, key, v in self.model_entries()
        }

    def normalized(self) -> dict[str, Any]:
        """The canonical stored form: defaults filled in, JSON-compatible. Hashing uses this."""
        return self.model_dump(mode="json")

    def history(self) -> HistoryConfig:
        driver = self.driver
        if isinstance(driver, SingleShotDriver) and driver.history is not None:
            return driver.history
        return HistoryConfig(enabled=self.profile == "chatbot")


# ------------------------------------------------------------------ external agents (add-external-agent-policy-specs)
EnforcementMode = Literal["enforce", "monitor"]
EXTERNAL_SPEC_KIND = "ExternalAgentSpec"
# The kind before its rename: a document written with it is still read, and saved under the new name.
LEGACY_EXTERNAL_SPEC_KIND = "ExternalGovernanceSpec"
# Hooks the platform cannot enforce for an external agent: `post_model` is never seen by the control plane (out of
# scope), and `output` is checked only when the turn is reported - accepted, but audit only (D8).
EXTERNAL_UNENFORCED_HOOKS: tuple[str, ...] = ("post_model",)
EXTERNAL_AUDIT_ONLY_HOOKS: tuple[str, ...] = ("output",)


class ExternalBudgets(_Strict):
    """Per-turn budgets the control plane can count across an external agent's calls - no wall-clock timeout or
    hand-off depth, which only a runtime that runs the whole turn can enforce. Each is bounded by the org's cap."""

    max_llm_calls: int | None = Field(default=None, ge=1, exclude_if=lambda v: v is None)
    max_tool_calls: int | None = Field(default=None, ge=0, exclude_if=lambda v: v is None)
    max_total_tokens: int | None = Field(default=None, ge=1, exclude_if=lambda v: v is None)
    max_cost_usd: float | None = Field(default=None, gt=0, exclude_if=lambda v: v is None)


class ExternalAgentSpec(_Strict):
    """An external agent's versioned governance (spec `external-agent-governance-specs`): only what the control plane
    enforces for it. Declared models, hand-off agents, evaluators and the kind stay in the agent's settings."""

    apiVersion: str = Field(description=f"Always `{API_VERSION}`.")
    kind: Literal["ExternalAgentSpec"]
    data_classification: DataClassification = "internal"
    enforcement_mode: EnforcementMode = "enforce"
    policy_fallbacks: dict[str, str] = Field(
        default_factory=dict, description="Declared key -> the model used when the key's provider is not allowed.")
    connectors: list[str] = Field(default_factory=list, description="Registered connectors the agent may use.")
    policies: list[Policy] = []
    budgets: ExternalBudgets = ExternalBudgets()
    escalation: Escalation | None = Field(default=None, exclude_if=lambda v: v is None)

    @field_validator("apiVersion")
    @classmethod
    def _supported_version(cls, v: str) -> str:
        if v != API_VERSION:
            raise ValueError(f"unsupported apiVersion {v!r}; the supported version is {API_VERSION!r}")
        return v

    @field_validator("kind", mode="before")
    @classmethod
    def _legacy_kind(cls, v):
        return EXTERNAL_SPEC_KIND if v == LEGACY_EXTERNAL_SPEC_KIND else v

    def audit_only_policies(self) -> list[str]:
        """Ids of the policies with an `output` hook: checked when the turn is reported, never enforced."""
        return [p.id for p in self.policies if set(p.hooks) & set(EXTERNAL_AUDIT_ONLY_HOOKS)]
