"""SQLAlchemy models (see design.md D8)."""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base


def utcnow() -> datetime:
    return datetime.now(UTC)


def iso_utc(dt: datetime | None) -> str | None:
    """ISO 8601 with its UTC offset. SQLite hands a `DateTime(timezone=True)` back naive (it stores UTC), and a time
    sent without an offset is read by a browser as its own local time - so a naive value is marked as UTC."""
    if dt is None:
        return None
    return (dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)).isoformat()


class ModelSnapshot(Base):
    """Immutable record of a model artifact as seen at run time."""

    __tablename__ = "model_snapshot"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200), index=True)
    digest: Mapped[str] = mapped_column(String(100), default="")
    parameter_size: Mapped[str | None] = mapped_column(String(50), nullable=True)
    quantization: Mapped[str | None] = mapped_column(String(50), nullable=True)
    family: Mapped[str | None] = mapped_column(String(100), nullable=True)
    size_bytes: Mapped[int | None] = mapped_column(Integer, nullable=True)
    capabilities: Mapped[list] = mapped_column(JSON, default=list)
    # None = Ollama; otherwise the provider kind (openai | anthropic). `name` is then the @provider/model reference.
    provider_kind: Mapped[str | None] = mapped_column(String(20), nullable=True)
    source: Mapped[str] = mapped_column(String(10), default="local", server_default="local")  # local | cloud


class Provider(Base):
    """A registered provider - an enterprise one (design D4; holds the *name* of the env var with the key, never
    the key), a local `ollama` one (`add-ollama-provider-kind`), which has no key at all, or a `custom` one
    (`add-custom-model-provider-kind`): a directly-called, non-chat-completions HTTP service, also with no key -
    `key_env` is nullable for exactly those two kinds and unused by them; `base_url` doubles as that Ollama
    server's address for `ollama`, and is the service's own address for `custom`."""

    __tablename__ = "provider"

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(20))  # openai | anthropic | azure-openai | ollama | custom
    name: Mapped[str] = mapped_column(String(40), unique=True)
    key_env: Mapped[str | None] = mapped_column(String(64), nullable=True)
    base_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    api_version: Mapped[str | None] = mapped_column(String(50), nullable=True)  # required for azure-openai
    # Only meaningful for `kind == "custom"` ("Test connection" calls this path, never a chat completion);
    # `/health` is applied at use-time when unset, not stored as a default (`add-custom-model-provider-kind`).
    health_check_path: Mapped[str | None] = mapped_column(String(200), nullable=True)
    ack_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )  # data-sharing acknowledgment
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    # The outcome of the most recent "Test connection" call (`add-provider-availability-gating`) - `None` until
    # one is ever run. A present-but-wrong key, or an Ollama server that's actually unreachable, cannot be told
    # apart from a working one by presence checks alone; this is what lets the platform refuse to offer a
    # provider's models anywhere they'd actually fail, without live-pinging it on every page load.
    last_test_status: Mapped[str | None] = mapped_column(String(30), nullable=True)
    last_test_message: Mapped[str | None] = mapped_column(String(500), nullable=True)
    last_test_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    models: Mapped[list[RegisteredModel]] = relationship(
        back_populates="provider", cascade="all, delete-orphan", order_by="RegisteredModel.id"
    )


class RegisteredModel(Base):
    __tablename__ = "registered_model"
    __table_args__ = (UniqueConstraint("provider_id", "model_id", name="uq_registered_model_provider_model"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    provider_id: Mapped[int] = mapped_column(ForeignKey("provider.id", ondelete="CASCADE"), index=True)
    model_id: Mapped[str] = mapped_column(String(200))
    display_name: Mapped[str] = mapped_column(String(200), default="")
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    reasoning: Mapped[bool] = mapped_column(Boolean, default=False)
    reasoning_effort: Mapped[str | None] = mapped_column(String(20), nullable=True)  # only meaningful if reasoning
    # Tags this model as fit for the classification task (mirrors `reasoning`; `add-model-classification-tag`).
    # Independent of `reasoning` - a model may be tagged for both, either, or neither (plain generation).
    classification: Mapped[bool] = mapped_column(Boolean, default=False)

    provider: Mapped[Provider] = relationship(back_populates="models")


class Suite(Base):
    __tablename__ = "suite"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200), unique=True)
    description: Mapped[str] = mapped_column(Text, default="")
    is_builtin: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    cases: Mapped[list[TestCase]] = relationship(
        back_populates="suite", cascade="all, delete-orphan", order_by="TestCase.position"
    )


class Skill(Base):
    """A named, Markdown-instruction bundle a run can attach to every model it evaluates
    (`add-run-skills`) - text injected into the prompt, never executed. Deliberately not a
    sub-entity of anything else (unlike `TestCase` under `Suite`): a skill stands alone and is
    referenced by id from a run's own config, not owned by a parent row."""

    __tablename__ = "skill"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200), unique=True)
    description: Mapped[str] = mapped_column(Text, default="")
    instructions: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class TestCase(Base):
    __tablename__ = "test_case"
    __test__ = False  # not a pytest class

    id: Mapped[int] = mapped_column(primary_key=True)
    suite_id: Mapped[int] = mapped_column(ForeignKey("suite.id", ondelete="CASCADE"), index=True)
    position: Mapped[int] = mapped_column(Integer, default=0)
    category: Mapped[str] = mapped_column(String(20))
    title: Mapped[str] = mapped_column(String(200), default="")
    prompt: Mapped[str] = mapped_column(Text)
    system_prompt: Mapped[str | None] = mapped_column(Text, nullable=True)
    expected: Mapped[str | None] = mapped_column(Text, nullable=True)
    # category-specific settings: labels / comparison / tolerance / constraints
    config: Mapped[dict] = mapped_column(JSON, default=dict)
    rubric: Mapped[list | None] = mapped_column(JSON, nullable=True)
    tags: Mapped[list] = mapped_column(JSON, default=list)

    suite: Mapped[Suite] = relationship(back_populates="cases")


class Run(Base):
    __tablename__ = "run"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200), default="")
    # queued | running | completed | cancelled | failed
    status: Mapped[str] = mapped_column(String(20), default="queued", index=True)
    config: Mapped[dict] = mapped_column(JSON, default=dict)
    judge_model: Mapped[str | None] = mapped_column(String(200), nullable=True)
    # none | single | cross_model (cross_model: each model is judged only by the other evaluated models)
    judge_mode: Mapped[str] = mapped_column(String(20), default="none", server_default="none")
    model_ids: Mapped[list] = mapped_column(JSON, default=list)  # ordered ModelSnapshot ids
    footprints: Mapped[dict] = mapped_column(JSON, default=dict)  # snapshot id -> {size, size_vram}
    ollama_version: Mapped[str | None] = mapped_column(String(50), nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    parent_run_id: Mapped[int | None] = mapped_column(ForeignKey("run.id", ondelete="SET NULL"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    cases: Mapped[list[RunCase]] = relationship(
        back_populates="run", cascade="all, delete-orphan", order_by="RunCase.position"
    )


class RunCase(Base):
    """Frozen copy of a test case taken when the run was created."""

    __tablename__ = "run_case"

    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("run.id", ondelete="CASCADE"), index=True)
    source_case_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    position: Mapped[int] = mapped_column(Integer, default=0)
    category: Mapped[str] = mapped_column(String(20))
    title: Mapped[str] = mapped_column(String(200), default="")
    prompt: Mapped[str] = mapped_column(Text)
    system_prompt: Mapped[str | None] = mapped_column(Text, nullable=True)
    expected: Mapped[str | None] = mapped_column(Text, nullable=True)
    config: Mapped[dict] = mapped_column(JSON, default=dict)
    rubric: Mapped[list | None] = mapped_column(JSON, nullable=True)

    run: Mapped[Run] = relationship(back_populates="cases")


class Result(Base):
    __tablename__ = "result"

    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("run.id", ondelete="CASCADE"), index=True)
    model_snapshot_id: Mapped[int] = mapped_column(ForeignKey("model_snapshot.id"), index=True)
    run_case_id: Mapped[int] = mapped_column(ForeignKey("run_case.id", ondelete="CASCADE"))
    repeat_idx: Mapped[int] = mapped_column(Integer, default=0)
    # ok | error | cancelled
    status: Mapped[str] = mapped_column(String(20), default="ok")
    sent_prompt: Mapped[str] = mapped_column(Text, default="")
    template_version: Mapped[str] = mapped_column(String(20), default="")
    output: Mapped[str] = mapped_column(Text, default="")
    thinking: Mapped[str | None] = mapped_column(Text, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_cold: Mapped[bool] = mapped_column(Boolean, default=False)
    # typed columns used for sorting/aggregation
    latency_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    ttft_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    tokens_per_s: Mapped[float | None] = mapped_column(Float, nullable=True)
    output_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # full raw Ollama counters and client timings
    metrics: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    # add-otel-tracing: this request's OTel trace id (32 lowercase hex chars), or None - never fabricated -
    # when tracing is unconfigured, unreachable, or failed; fetched live from Tempo, never stored locally
    trace_id: Mapped[str | None] = mapped_column(String(32), nullable=True)


class ScoringAttempt(Base):
    __tablename__ = "scoring_attempt"

    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("run.id", ondelete="CASCADE"), index=True)
    judge_model: Mapped[str | None] = mapped_column(String(200), nullable=True)
    judge_mode: Mapped[str] = mapped_column(String(20), default="none", server_default="none")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Score(Base):
    __tablename__ = "score"

    id: Mapped[int] = mapped_column(primary_key=True)
    result_id: Mapped[int] = mapped_column(ForeignKey("result.id", ondelete="CASCADE"), index=True)
    attempt_id: Mapped[int] = mapped_column(ForeignKey("scoring_attempt.id", ondelete="CASCADE"), index=True)
    # auto | judge | constraints
    kind: Mapped[str] = mapped_column(String(20))
    value: Mapped[float | None] = mapped_column(Float, nullable=True)  # 0..1, None = unscored
    # correct | wrong | unparseable | error | unscored | pass | fail | judged
    outcome: Mapped[str] = mapped_column(String(20))
    detail: Mapped[dict] = mapped_column(JSON, default=dict)


class Judgement(Base):
    """One judge's verdict on one answer. The per-answer `Score(kind=judge*)` row is the aggregate of these."""

    __tablename__ = "judgement"

    id: Mapped[int] = mapped_column(primary_key=True)
    attempt_id: Mapped[int] = mapped_column(ForeignKey("scoring_attempt.id", ondelete="CASCADE"), index=True)
    result_id: Mapped[int] = mapped_column(ForeignKey("result.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(20))  # judge | judge_reasoning
    judge_model: Mapped[str] = mapped_column(String(200))
    value: Mapped[float | None] = mapped_column(Float, nullable=True)  # normalized 0..1, None on error
    outcome: Mapped[str] = mapped_column(String(20))  # judged | error
    detail: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


# ------------------------------------------------------------------ live agent evaluation (design D4)
class Agent(Base):
    """A registered deployed agent. Holds only a hash of its ingest token, never the token (mirrors
    Provider/D4) - except when `playground_eligible`, where `playground_ingest_token_enc`/
    `playground_gateway_key_enc` hold an encrypted, reversible copy for the spawn code path to use
    (add-agent-playground, design.md D2); every other agent's credential handling is unchanged."""

    __tablename__ = "agent"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200), unique=True)
    kind: Mapped[str] = mapped_column(String(20))  # chatbot | reasoning
    # One or more models the agent declares it uses, keyed by the task each serves (e.g. "reasoning",
    # "generation"); an agent with one undifferentiated task uses the conventional key "default"
    # (add-agent-multi-model-registry - generalizes the single `declared_model` string this replaced, matching
    # AgentSpan.model's existing per-span granularity). Each value is either a plain model-reference string, or
    # a `{"model": ..., "params": {...}}` object carrying generation-parameter overrides
    # (add-gateway-model-sync) - use `app.schemas.declared_model_ref()` to read the reference either way.
    declared_models: Mapped[dict[str, object]] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(20), default="active")  # active | paused
    token_hash: Mapped[str] = mapped_column(String(100))
    token_prefix: Mapped[str] = mapped_column(String(16))
    eval_config: Mapped[dict] = mapped_column(JSON, default=dict)
    rubric: Mapped[list | None] = mapped_column(JSON, nullable=True)
    provider_acks: Mapped[dict] = mapped_column(JSON, default=dict)  # provider name -> ack timestamp (iso)
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    # add-agent-playground: opting an agent into being spawned (as its real catalog script) from the
    # platform's own UI, rather than only run by an operator from a terminal. `flavor` names the
    # `agents/catalog.yaml` entry this agent's script matches (e.g. "chatbot", "reasoning", "router") -
    # validated at opt-in time to share this agent's own `kind`. Deliberately NOT read anywhere outside
    # the spawn code path (see design.md D2) - a scoped, reversible-storage exception to the hash-only
    # convention every other credential in this file follows, made only because spawning a subprocess
    # requires handing it a *usable* secret, which a hash can never provide back.
    playground_eligible: Mapped[bool] = mapped_column(Boolean, default=False)
    flavor: Mapped[str | None] = mapped_column(String(40), nullable=True)
    playground_ingest_token_enc: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    playground_gateway_key_enc: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    # `router`-kind only: the OTHER registered agents (by their unique, user-facing names - never an
    # internal id an operator never sees or types) this router may hand off to. A list, not a single
    # name, and of unrestricted kind: the *platform* places no limit on how many hand-off targets a
    # router-kind agent can declare or what kind they are, even though today's one reference router
    # script (`classifier_router_agent.py`) only ever resolves at most one target of each kind it
    # actually knows how to spawn (`agents/catalog.yaml`'s `router` flavor's `handoff_kinds:
    # [reasoning, chatbot]` - a script limitation enforced at spawn time, not a registry one).
    # Required (non-empty) whenever `kind == "router"`; must be empty for every other kind.
    handoff_agent_names: Mapped[list] = mapped_column(JSON, default=list)

    # add-config-first-agent-harness (design.md D15): `external` - the only behaviour before that change - is an
    # agent the user runs themselves and that reports in through ingest; `hosted` is one the platform runs from its
    # active spec revision. `active_revision_id` is a denormalised pointer to the revision whose `status` is
    # `active` (the revision row is the source of truth) - a plain integer rather than a foreign key, so the
    # agent <-> revision pair has no circular constraint for SQLite's batch migrations or the ORM's delete order.
    # A hosted agent's scoped gateway key reuses `playground_gateway_key_enc` above ("the agent's stored scoped
    # key"), so no new credential column exists.
    runtime: Mapped[str] = mapped_column(String(10), default="external", server_default="external")
    active_revision_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # add-shared-control-plane (design.md D5, D9): an external agent's governance - its own data classification, how
    # control-plane decisions apply to it (`enforce` | `monitor`), per declared key the model to use when the key's
    # provider is not allowed for a request, and the registered connectors it may call. A hosted agent's come from
    # its active spec revision, so these stay unset for it.
    data_classification: Mapped[str | None] = mapped_column(String(20), nullable=True)
    enforcement_mode: Mapped[str | None] = mapped_column(String(10), nullable=True)
    policy_fallbacks: Mapped[dict] = mapped_column(JSON, default=dict)
    connector_allowlist: Mapped[list] = mapped_column(JSON, default=list)
    # D8: an external router's platform-held control key (encrypted), used only by `/api/control/v1/route` to run the
    # catalog routing calls on its behalf - never handed to the agent or a spawned process.
    control_key_enc: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    # add-external-agent-policy-specs (design.md D5): the staged governance revision's policy fallbacks that differ
    # from the live ones - `{"revision": n, "fallbacks": {key: ref}}` - each synced to a candidate gateway group
    # `<slug>__<key>__policy__r<n>` so a test run under the staged revision can be substituted to it.
    staged_policy_fallbacks: Mapped[dict | None] = mapped_column(JSON, nullable=True)

    sessions: Mapped[list[AgentSession]] = relationship(back_populates="agent", cascade="all, delete-orphan")
    turns: Mapped[list[AgentTurn]] = relationship(back_populates="agent", cascade="all, delete-orphan")
    spec_revisions: Mapped[list[AgentSpecRevision]] = relationship(
        back_populates="agent", cascade="all, delete-orphan", order_by="AgentSpecRevision.number"
    )
    harness_runs: Mapped[list[HarnessRun]] = relationship(cascade="all, delete-orphan", passive_deletes=True)


class AgentSession(Base):
    __tablename__ = "agent_session"
    __table_args__ = (UniqueConstraint("agent_id", "external_id", name="uq_agent_session_external"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    agent_id: Mapped[int] = mapped_column(ForeignKey("agent.id", ondelete="CASCADE"), index=True)
    external_id: Mapped[str] = mapped_column(String(200))  # the agent's own session id
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_event_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    agent: Mapped[Agent] = relationship(back_populates="sessions")
    turns: Mapped[list[AgentTurn]] = relationship(back_populates="session", cascade="all, delete-orphan")


class AgentTurn(Base):
    __tablename__ = "agent_turn"
    __table_args__ = (
        UniqueConstraint("agent_id", "external_id", name="uq_agent_turn_external"),
        Index("ix_agent_turn_agent_ended", "agent_id", "ended_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    agent_id: Mapped[int] = mapped_column(ForeignKey("agent.id", ondelete="CASCADE"), index=True)
    session_id: Mapped[int] = mapped_column(ForeignKey("agent_session.id", ondelete="CASCADE"), index=True)
    external_id: Mapped[str] = mapped_column(String(200))  # the agent's own turn id
    seq: Mapped[int] = mapped_column(Integer, default=0)  # order within the session (by first-seen)
    input: Mapped[str] = mapped_column(Text, default="")
    output: Mapped[str] = mapped_column(Text, default="")
    reference: Mapped[str | None] = mapped_column(Text, nullable=True)
    # The system prompt actually in effect for this turn (post skill-composition), reported directly
    # by `turn.start` - `None` for a pre-existing turn (recorded before this field existed) or an
    # agent that genuinely sends no system message (add-agent-playground).
    system_prompt: Mapped[str | None] = mapped_column(Text, nullable=True)
    # open (turn.start seen, no turn.end yet) | ok | error | abandoned
    status: Mapped[str] = mapped_column(String(20), default="open", index=True)
    models: Mapped[list] = mapped_column(JSON, default=list)  # distinct model refs used by this turn's llm spans
    models_unknown: Mapped[bool] = mapped_column(Boolean, default=False)  # an llm span reported no model
    truncated: Mapped[bool] = mapped_column(Boolean, default=False)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    latency_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    prompt_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    completion_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # add-otel-tracing: all three reported directly by `turn.end`, never derived or fabricated here
    cost: Mapped[float | None] = mapped_column(Float, nullable=True)
    trace_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    # add-human-handoff-ledger (D10): `person` for a reply a person wrote to a hand-off - never evaluated as an
    # agent answer, never counted in the agent's answer roll-ups
    author: Mapped[str] = mapped_column(String(10), default="agent", server_default="agent")
    thinking: Mapped[str | None] = mapped_column(Text, nullable=True)  # the turn's own reasoning trace
    # add-shared-control-plane (design.md D7): none | governed | partial | ungoverned, set when the turn ends
    governance: Mapped[str | None] = mapped_column(String(20), nullable=True)
    governance_detail: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    # add-external-agent-policy-specs (design.md D6): `test` for a turn reported under a platform-issued test grant
    # or marker (a Test console run) - never evaluated, labelled or counted in live statistics - and the governance
    # revision an external turn ran under.
    traffic: Mapped[str] = mapped_column(String(10), default="live", server_default="live")
    governance_revision: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # add-external-test-run-ledger (D2): the valid test grant this turn was reported under - its run's link
    test_grant_id: Mapped[int | None] = mapped_column(
        ForeignKey("control_test_grant.id", ondelete="SET NULL"), nullable=True, index=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    agent: Mapped[Agent] = relationship(back_populates="turns")
    session: Mapped[AgentSession] = relationship(back_populates="turns")
    spans: Mapped[list[AgentSpan]] = relationship(
        back_populates="turn", cascade="all, delete-orphan", order_by="AgentSpan.id"
    )
    evaluations: Mapped[list[TurnEvaluation]] = relationship(back_populates="turn", cascade="all, delete-orphan")


class AgentSpan(Base):
    __tablename__ = "agent_span"
    __table_args__ = (UniqueConstraint("turn_id", "external_id", name="uq_agent_span_external"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    turn_id: Mapped[int] = mapped_column(ForeignKey("agent_turn.id", ondelete="CASCADE"), index=True)
    external_id: Mapped[str] = mapped_column(String(200))
    kind: Mapped[str] = mapped_column(String(10))  # llm | tool
    model: Mapped[str | None] = mapped_column(String(300), nullable=True)
    name: Mapped[str | None] = mapped_column(String(200), nullable=True)  # tool name
    input: Mapped[dict] = mapped_column(JSON, default=dict)
    output: Mapped[str] = mapped_column(Text, default="")
    thinking: Mapped[str | None] = mapped_column(Text, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    latency_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    ttft_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    prompt_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    completion_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    turn: Mapped[AgentTurn] = relationship(back_populates="spans")


class TurnEvaluation(Base):
    """The per-turn aggregate (analogue of Score) - one current row per (turn, attempt_no)."""

    __tablename__ = "turn_evaluation"
    __table_args__ = (UniqueConstraint("turn_id", "target", "attempt_no", name="uq_turn_evaluation_attempt"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    turn_id: Mapped[int] = mapped_column(ForeignKey("agent_turn.id", ondelete="CASCADE"), index=True)
    # add-human-handoff-ledger (design.md D8): `answer` (the turn's reply) or `handoff` (its escalation to a person),
    # judged and numbered separately; every answer roll-up reads `answer` only.
    target: Mapped[str] = mapped_column(String(10), default="answer", server_default="answer")
    attempt_no: Mapped[int] = mapped_column(Integer, default=1)
    # pending | running | done | skipped | error
    status: Mapped[str] = mapped_column(String(20), default="pending", index=True)
    skip_reason: Mapped[str | None] = mapped_column(String(50), nullable=True)
    rubric: Mapped[list] = mapped_column(JSON, default=list)  # snapshotted at creation time
    evaluators: Mapped[list] = mapped_column(JSON, default=list)  # configured evaluator refs at creation time
    value: Mapped[float | None] = mapped_column(Float, nullable=True)
    detail: Mapped[dict] = mapped_column(JSON, default=dict)
    reference_result: Mapped[dict | None] = mapped_column(JSON, nullable=True)  # separate correctness check
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    turn: Mapped[AgentTurn] = relationship(back_populates="evaluations")
    judgements: Mapped[list[TurnJudgement]] = relationship(back_populates="evaluation", cascade="all, delete-orphan")


class TurnJudgement(Base):
    """One evaluator's verdict on one turn (analogue of Judgement)."""

    __tablename__ = "turn_judgement"

    id: Mapped[int] = mapped_column(primary_key=True)
    evaluation_id: Mapped[int] = mapped_column(ForeignKey("turn_evaluation.id", ondelete="CASCADE"), index=True)
    judge_model: Mapped[str] = mapped_column(String(300))
    value: Mapped[float | None] = mapped_column(Float, nullable=True)
    outcome: Mapped[str] = mapped_column(String(20))  # judged | error
    detail: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    evaluation: Mapped[TurnEvaluation] = relationship(back_populates="judgements")


# ------------------------------------------------------------------ config-first agent harness (design.md D15)
class AgentSpecRevision(Base):
    """One immutable revision of a hosted agent's spec (spec `agent-harness-governance`). `spec` is the
    normalised `harness/v1` document and is never modified once stored; only the lifecycle fields change.
    At most one `active` and one `staged` revision per agent is enforced in `app.harness.governance`."""

    __tablename__ = "agent_spec_revision"
    __table_args__ = (UniqueConstraint("agent_id", "number", name="uq_agent_spec_revision_number"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    agent_id: Mapped[int] = mapped_column(ForeignKey("agent.id", ondelete="CASCADE"), index=True)
    number: Mapped[int] = mapped_column(Integer)
    spec: Mapped[dict] = mapped_column(JSON)
    spec_hash: Mapped[str] = mapped_column(String(64), index=True)
    status: Mapped[str] = mapped_column(String(10), default="draft")  # draft | staged | active | retired
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    created_by: Mapped[str] = mapped_column(String(200), default="unknown")
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    # The latest evaluation gate's state and verdict: {status: waiting|running|passed|failed|error, pass_rate,
    # min_pass_rate, cases: [...], ...} - None until a gate is ever requested.
    gate_result: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    staged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    activated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    retired_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    agent: Mapped[Agent] = relationship(back_populates="spec_revisions")


class HarnessConnector(Base):
    """A platform-registered MCP connector (spec `agent-harness-connectors`). `credential_env` maps an
    environment variable name *inside the connector process* to the name of an environment variable of the
    platform's own process - only ever references, never values."""

    __tablename__ = "harness_connector"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100), unique=True)
    transport: Mapped[str] = mapped_column(String(20))  # mcp_stdio | mcp_http
    config: Mapped[dict] = mapped_column(JSON, default=dict)
    tools: Mapped[list] = mapped_column(JSON, default=list)  # the allowlist
    credential_env: Mapped[dict] = mapped_column(JSON, default=dict)
    timeout_s: Mapped[float] = mapped_column(Float, default=30.0)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class HarnessOrgPolicy(Base):
    """One version of the org baseline (spec `agent-harness-policies`). Each change appends a new row; the
    highest `version` is the one in force, earlier rows are the history."""

    __tablename__ = "harness_org_policy"

    id: Mapped[int] = mapped_column(primary_key=True)
    version: Mapped[int] = mapped_column(Integer, unique=True)
    policy: Mapped[dict] = mapped_column(JSON)
    policy_hash: Mapped[str] = mapped_column(String(64))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_by: Mapped[str] = mapped_column(String(200), default="unknown")


class HarnessRun(Base):
    """The run ledger (spec `agent-harness-governance`, "Every hosted run is recorded in a run ledger"): one row per
    hosted invocation, including hand-off children and test/gate runs. Test and gate runs never create
    `agent_turn` rows (design.md D15), so their input, output and span records live here instead."""

    __tablename__ = "harness_run"
    __table_args__ = (Index("ix_harness_run_agent_started", "agent_id", "started_at"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    agent_id: Mapped[int] = mapped_column(ForeignKey("agent.id", ondelete="CASCADE"), index=True)
    revision_id: Mapped[int | None] = mapped_column(
        ForeignKey("agent_spec_revision.id", ondelete="SET NULL"), nullable=True
    )
    revision_number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    spec_hash: Mapped[str] = mapped_column(String(64), default="")
    traffic: Mapped[str] = mapped_column(String(10), default="live")  # live | test | gate
    turn_external_id: Mapped[str] = mapped_column(String(200), index=True)
    session_external_id: Mapped[str] = mapped_column(String(200))
    parent_run_id: Mapped[str | None] = mapped_column(
        ForeignKey("harness_run.id", ondelete="SET NULL"), nullable=True, index=True
    )
    depth: Mapped[int] = mapped_column(Integer, default=0)
    # running | ok | error | denied | budget_exceeded | timeout
    status: Mapped[str] = mapped_column(String(20), default="running")
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    input: Mapped[str] = mapped_column(Text, default="")
    reference: Mapped[str | None] = mapped_column(Text, nullable=True)
    output: Mapped[str] = mapped_column(Text, default="")
    decisions: Mapped[list] = mapped_column(JSON, default=list)
    usage: Mapped[dict] = mapped_column(JSON, default=dict)
    spans: Mapped[list] = mapped_column(JSON, default=list)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # add-tiered-model-routing (design.md D6, D13): the run's difficulty and its source (router | estimator |
    # forced), and one entry per tiered model call - what the tier analysis and the ceiling estimate read.
    difficulty: Mapped[float | None] = mapped_column(Float, nullable=True)
    difficulty_source: Mapped[str | None] = mapped_column(String(20), nullable=True)
    tier_choices: Mapped[list | None] = mapped_column(JSON, nullable=True)
    # add-harness-task-catalog (design.md D9): a catalog router's normalised signal, shadow, decision and catalog
    # version; and, on a hand-off child, the intent and domain it was routed with.
    routing_signal: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    route_intent: Mapped[str | None] = mapped_column(String(64), nullable=True)
    route_domain: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # add-classification-aware-model-routing (design.md D8): the request's data classification and why.
    data_classification: Mapped[str | None] = mapped_column(String(20), nullable=True)
    classification_reasons: Mapped[dict | None] = mapped_column(JSON, nullable=True)


class HarnessTaskCatalog(Base):
    """A version of a task catalog (spec `agent-harness-task-catalog`, "The catalog is a versioned, audited platform
    resource"): append-only; the highest version per name is in force."""

    __tablename__ = "harness_task_catalog"
    __table_args__ = (UniqueConstraint("name", "version", name="uq_harness_task_catalog_version"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(64), index=True)
    version: Mapped[int] = mapped_column(Integer)
    document: Mapped[dict] = mapped_column(JSON)
    hash: Mapped[str] = mapped_column(String(64))
    updated_by: Mapped[str] = mapped_column(String(200), default="unknown")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class HarnessTierSweep(Base):
    """A tier sweep (spec `agent-harness-tier-learning`, "A tier sweep measures every tier on the same inputs"):
    one test suite replayed once per declared tier of one revision, forcing that tier."""

    __tablename__ = "harness_tier_sweep"

    id: Mapped[int] = mapped_column(primary_key=True)
    agent_id: Mapped[int] = mapped_column(ForeignKey("agent.id", ondelete="CASCADE"), index=True)
    revision_number: Mapped[int] = mapped_column(Integer)
    suite_id: Mapped[int | None] = mapped_column(ForeignKey("suite.id", ondelete="SET NULL"), nullable=True)
    categories: Mapped[list] = mapped_column(JSON, default=list)
    # pending | running | done | error | cancelled
    status: Mapped[str] = mapped_column(String(20), default="pending")
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    budget_usd: Mapped[float] = mapped_column(Float, default=0.0)
    spent_usd: Mapped[float] = mapped_column(Float, default=0.0)
    estimate: Mapped[dict] = mapped_column(JSON, default=dict)
    total: Mapped[int] = mapped_column(Integer, default=0)
    completed: Mapped[int] = mapped_column(Integer, default=0)
    created_by: Mapped[str] = mapped_column(String(200), default="unknown")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    cases: Mapped[list[HarnessTierSweepCase]] = relationship(
        back_populates="sweep", cascade="all, delete-orphan", passive_deletes=True
    )


class HarnessTierSweepCase(Base):
    __tablename__ = "harness_tier_sweep_case"

    id: Mapped[int] = mapped_column(primary_key=True)
    sweep_id: Mapped[int] = mapped_column(ForeignKey("harness_tier_sweep.id", ondelete="CASCADE"), index=True)
    case_id: Mapped[int | None] = mapped_column(ForeignKey("test_case.id", ondelete="SET NULL"), nullable=True)
    slot: Mapped[str | None] = mapped_column(String(64), nullable=True)
    tier: Mapped[str] = mapped_column(String(10))
    run_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="ok")
    score: Mapped[float | None] = mapped_column(Float, nullable=True)
    method: Mapped[str] = mapped_column(String(20), default="unscored")  # deterministic | judge | unscored
    cost: Mapped[float | None] = mapped_column(Float, nullable=True)
    latency_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    difficulty: Mapped[float | None] = mapped_column(Float, nullable=True)
    difficulty_source: Mapped[str | None] = mapped_column(String(20), nullable=True)

    sweep: Mapped[HarnessTierSweep] = relationship(back_populates="cases")


class HarnessTierAnalysis(Base):
    """A tier analysis (spec `agent-harness-tier-learning`): the slot x bucket x tier matrix from a sweep plus live
    observations, per-slot recommendations and findings; `applied_revision` once applied as a draft."""

    __tablename__ = "harness_tier_analysis"

    id: Mapped[int] = mapped_column(primary_key=True)
    agent_id: Mapped[int] = mapped_column(ForeignKey("agent.id", ondelete="CASCADE"), index=True)
    sweep_id: Mapped[int | None] = mapped_column(ForeignKey("harness_tier_sweep.id", ondelete="SET NULL"), nullable=True)
    source_revision: Mapped[int] = mapped_column(Integer)
    objective: Mapped[dict] = mapped_column(JSON, default=dict)
    matrix: Mapped[dict] = mapped_column(JSON, default=dict)
    live: Mapped[dict] = mapped_column(JSON, default=dict)
    recommendations: Mapped[dict] = mapped_column(JSON, default=dict)
    findings: Mapped[list] = mapped_column(JSON, default=list)
    applied_revision: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_by: Mapped[str] = mapped_column(String(200), default="unknown")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class HarnessAuditEvent(Base):
    """Append-only control-plane audit log (spec `agent-harness-governance`, "Control-plane changes are audited").
    Written only through `app.harness.audit.record`; no update or delete function exists anywhere."""

    __tablename__ = "harness_audit_event"
    __table_args__ = (Index("ix_harness_audit_target", "target_type", "target_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    actor: Mapped[str] = mapped_column(String(200), default="unknown")
    action: Mapped[str] = mapped_column(String(60))
    target_type: Mapped[str] = mapped_column(String(30))
    target_id: Mapped[str] = mapped_column(String(200))
    details: Mapped[dict] = mapped_column(JSON, default=dict)


# ------------------------------------------------------------------ add-shared-control-plane (design.md D9)
class ControlDecision(Base):
    """One control-plane decision - a model call, tool call or route - of a hosted or an external agent. High
    volume, so it lives here rather than in the audit log; it never holds message content."""

    __tablename__ = "control_decision"
    __table_args__ = (
        Index("ix_control_decision_agent_ts", "agent_id", "ts"),
        Index("ix_control_decision_turn", "agent_id", "turn_external_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    agent_id: Mapped[int | None] = mapped_column(ForeignKey("agent.id", ondelete="CASCADE"), nullable=True)
    runtime: Mapped[str] = mapped_column(String(10))  # external | hosted | unknown
    kind: Mapped[str] = mapped_column(String(16))  # model | tool | route | handoff | handoff_reply
    turn_external_id: Mapped[str | None] = mapped_column(String(200), nullable=True)
    session_external_id: Mapped[str | None] = mapped_column(String(200), nullable=True)
    group: Mapped[str | None] = mapped_column(String(300), nullable=True)  # gateway group / connector.tool / catalog
    model: Mapped[str | None] = mapped_column(String(300), nullable=True)
    provider: Mapped[str | None] = mapped_column(String(200), nullable=True)
    decision: Mapped[str] = mapped_column(String(20))  # allow | substitute | redact | deny
    would_decision: Mapped[str | None] = mapped_column(String(20), nullable=True)  # monitor mode
    mode: Mapped[str] = mapped_column(String(10))  # enforce | monitor | harness
    code: Mapped[str | None] = mapped_column(String(40), nullable=True)
    reason: Mapped[str] = mapped_column(Text, default="")
    classification: Mapped[str | None] = mapped_column(String(20), nullable=True)
    reasons: Mapped[dict] = mapped_column(JSON, default=dict)  # {level, reasons, ignored, declared?}
    policies: Mapped[list] = mapped_column(JSON, default=list)  # the engine-shaped non-allow records
    baseline_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cost: Mapped[float | None] = mapped_column(Float, nullable=True)
    # add-external-agent-policy-specs: the external agent's governance revision the decision was made under, and
    # whether a test grant selected it (`valid`) or was refused (`rejected`); None when none was presented.
    governance_revision: Mapped[int | None] = mapped_column(Integer, nullable=True)
    test_grant: Mapped[str | None] = mapped_column(String(10), nullable=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class HumanHandoff(Base):
    """add-human-handoff-ledger (design.md D2): one escalation of a turn to a person - the destination, what personal
    data was released and withheld (types and counts, never values), and its delivery. The decision itself is the
    `control_decision` row of kind `handoff`; this row holds what changes after it."""

    __tablename__ = "human_handoff"
    __table_args__ = (Index("ix_human_handoff_agent_created", "agent_id", "created_at"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    decision_id: Mapped[int | None] = mapped_column(
        ForeignKey("control_decision.id", ondelete="SET NULL"), nullable=True)
    agent_id: Mapped[int] = mapped_column(ForeignKey("agent.id", ondelete="CASCADE"), index=True)
    runtime: Mapped[str] = mapped_column(String(10))  # hosted | external
    run_id: Mapped[str | None] = mapped_column(String(32), nullable=True)  # hosted: the run that escalated
    turn_external_id: Mapped[str | None] = mapped_column(String(200), nullable=True, index=True)
    session_external_id: Mapped[str | None] = mapped_column(String(200), nullable=True)
    trace_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    traffic: Mapped[str] = mapped_column(String(10), default="live")  # live | test
    destination: Mapped[str] = mapped_column(String(64))
    channel: Mapped[str] = mapped_column(String(10))
    reason: Mapped[str] = mapped_column(Text, default="")
    summary: Mapped[str] = mapped_column(Text, default="")  # the agent's handover summary, redacted
    trigger: Mapped[str] = mapped_column(String(20), default="tool")  # tool | catalog | sdk
    decision: Mapped[str] = mapped_column(String(10))  # allow | redact | deny
    would_decision: Mapped[str | None] = mapped_column(String(10), nullable=True)
    mode: Mapped[str] = mapped_column(String(10))  # enforce | monitor | harness
    code: Mapped[str | None] = mapped_column(String(60), nullable=True)
    classification: Mapped[str | None] = mapped_column(String(20), nullable=True)
    found: Mapped[dict] = mapped_column(JSON, default=dict)  # {type: count}
    released: Mapped[list] = mapped_column(JSON, default=list)  # [type]
    withheld: Mapped[list] = mapped_column(JSON, default=list)  # [{type, by}]  by: destination | agent | org
    revision: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # pending | delivered | delivery_failed | reported | denied
    delivery: Mapped[str] = mapped_column(String(20), default="pending")
    delivered_by: Mapped[str] = mapped_column(String(10))  # platform | agent
    delivery_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    external_ref: Mapped[str | None] = mapped_column(String(200), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    events: Mapped[list[HumanHandoffEvent]] = relationship(
        back_populates="handoff", cascade="all, delete-orphan", order_by="HumanHandoffEvent.ts")


class HumanHandoffEvent(Base):
    """An outcome a destination reported for a hand-off. Append-only: no API edits or deletes one."""

    __tablename__ = "human_handoff_event"

    id: Mapped[int] = mapped_column(primary_key=True)
    handoff_id: Mapped[str] = mapped_column(ForeignKey("human_handoff.id", ondelete="CASCADE"), index=True)
    type: Mapped[str] = mapped_column(String(20))
    recipient_category: Mapped[str | None] = mapped_column(String(20), nullable=True)
    types: Mapped[list] = mapped_column(JSON, default=list)
    external_ref: Mapped[str | None] = mapped_column(String(200), nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)  # scanned and redacted on arrival
    # a `replied` event: the external id of the turn the person's message became (the message itself is the turn's)
    turn_external_id: Mapped[str | None] = mapped_column(String(200), nullable=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    received_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    handoff: Mapped[HumanHandoff] = relationship(back_populates="events")


class HandoffDestinationToken(Base):
    """A destination's outcome-reporting token (design.md D6) - only its hash; rotating it writes no baseline
    version."""

    __tablename__ = "handoff_destination_token"

    destination: Mapped[str] = mapped_column(String(64), primary_key=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    token_prefix: Mapped[str] = mapped_column(String(8))
    rotated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    rotated_by: Mapped[str | None] = mapped_column(String(200), nullable=True)


class PlatformCredential(Base):
    """A gateway key the platform holds for its own model calls (route-live-evaluation-through-gateway D3), encrypted
    with EVAL_SECRET_KEY and never returned by any API."""

    __tablename__ = "platform_credential"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100), unique=True)
    key_enc: Mapped[bytes] = mapped_column(LargeBinary)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    rotated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ControlTurnUsage(Base):
    """An external turn's running usage, for the org's per-turn caps (design.md D4 step 5)."""

    __tablename__ = "control_turn_usage"
    __table_args__ = (UniqueConstraint("agent_id", "turn_external_id", name="uq_control_turn_usage"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    agent_id: Mapped[int] = mapped_column(ForeignKey("agent.id", ondelete="CASCADE"))
    turn_external_id: Mapped[str] = mapped_column(String(200))
    llm_calls: Mapped[int] = mapped_column(Integer, default=0)
    tool_calls: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    tokens: Mapped[int] = mapped_column(Integer, default=0)
    cost: Mapped[float] = mapped_column(Float, default=0.0)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ControlTestGrant(Base):
    """A platform-issued, short-lived grant for one Test console spawn of an external agent (add-external-agent-
    policy-specs D4). Only a call carrying a valid grant is decided under `revision_id` (the staged revision); a
    grant with no revision is the live-mode test marker, which only marks the turn as test traffic. The token is
    stored hashed and is never returned after issuance."""

    __tablename__ = "control_test_grant"

    id: Mapped[int] = mapped_column(primary_key=True)
    agent_id: Mapped[int] = mapped_column(ForeignKey("agent.id", ondelete="CASCADE"), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    revision_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_by: Mapped[str] = mapped_column(String(200), default="unknown")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # add-external-test-run-ledger: the run this grant was issued for (a router's run owns its hand-off grants too)
    test_run_id: Mapped[str | None] = mapped_column(
        ForeignKey("external_test_run.id", ondelete="CASCADE"), nullable=True, index=True
    )
    # test | live: a live-revision Test console run without an instructions override is live traffic (D9)
    traffic: Mapped[str] = mapped_column(String(10), default="test", server_default="test")


class ExternalTestRun(Base):
    """One Test console run of an external agent (add-external-test-run-ledger D1): a spawn of its script, which
    reports zero or more turns - its own and, for a router, its hand-off children's - linked through the run's
    grants. Written `running` before the spawn and completed when it returns."""

    __tablename__ = "external_test_run"
    __table_args__ = (Index("ix_external_test_run_agent_started", "agent_id", "started_at"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    agent_id: Mapped[int] = mapped_column(ForeignKey("agent.id", ondelete="CASCADE"))
    actor: Mapped[str] = mapped_column(String(200), default="unknown")
    requested_revision: Mapped[str] = mapped_column(String(10))  # live | staged
    traffic: Mapped[str] = mapped_column(String(10), default="test", server_default="test")  # test | live
    revision_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    governance_revision: Mapped[int | None] = mapped_column(Integer, nullable=True)
    input: Mapped[str] = mapped_column(Text, default="")
    system_prompt: Mapped[str | None] = mapped_column(Text, nullable=True)
    skills: Mapped[list] = mapped_column(JSON, default=list)
    # running | ok | error | timeout | spawn_failed | abandoned
    status: Mapped[str] = mapped_column(String(20), default="running")
    returncode: Mapped[int | None] = mapped_column(Integer, nullable=True)
    stderr: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


# ------------------------------------------------------------------ add-classifier-improvement-loop (design.md D5)
class HarnessImprovementConfig(Base):
    """A catalog router's classifier improvement loop (spec `classifier-improvement-loop`): its settings and how far
    collection has read the router's live runs."""

    __tablename__ = "harness_improvement_config"

    agent_id: Mapped[int] = mapped_column(ForeignKey("agent.id", ondelete="CASCADE"), primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    schedule_days: Mapped[int] = mapped_column(Integer, default=7)
    audit_rate: Mapped[float] = mapped_column(Float, default=0.02)
    max_classification: Mapped[str] = mapped_column(String(20), default="confidential")
    # design.md D13: the labeller, one of the router's configured evaluators (migration 0029)
    labeller: Mapped[str | None] = mapped_column(String(300), nullable=True)
    # collection watermark: the last live run compared, by (started_at, id)
    watermark_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    watermark_run_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    last_report_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_by: Mapped[str] = mapped_column(String(200), default="unknown")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class HarnessLabellerReport(Base):
    """An uploaded llms `route_eval` report for a labeller model (design.md D9): the gates it met, for one taxonomy."""

    __tablename__ = "harness_labeller_report"

    id: Mapped[int] = mapped_column(primary_key=True)
    model: Mapped[str] = mapped_column(String(300), index=True)
    taxonomy_hash: Mapped[str] = mapped_column(String(100))
    gates: Mapped[dict] = mapped_column(JSON, default=dict)  # target -> {value, needed, met}
    passed: Mapped[bool] = mapped_column(Boolean, default=False)
    report: Mapped[dict] = mapped_column(JSON, default=dict)  # the matched backend's fields, as uploaded
    uploaded_by: Mapped[str] = mapped_column(String(200), default="unknown")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class HarnessRunLabel(Base):
    """The loop's labeller's answer for one routed run (design.md D3): its value and confidence per dimension
    (`{"intent" | "domain" | "band": {"value", "confidence"}}`), the values it gave outside the catalog, or the error
    that left the run unlabelled."""

    __tablename__ = "harness_run_label"

    run_id: Mapped[str] = mapped_column(ForeignKey("harness_run.id", ondelete="CASCADE"), primary_key=True)
    agent_id: Mapped[int] = mapped_column(ForeignKey("agent.id", ondelete="CASCADE"), index=True)
    model: Mapped[str] = mapped_column(String(300))
    label: Mapped[dict] = mapped_column(JSON, default=dict)
    off_catalog: Mapped[list] = mapped_column(JSON, default=list)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    latency_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    prompt_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    completion_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class HarnessLabelItem(Base):
    """One compared dimension of one routed run: the classifier's own answer, the labeller's, the outcome and - for a
    queued item - its review. A training row is an `agreed_unsure` item or a resolved item with destination `train`."""

    __tablename__ = "harness_label_item"
    __table_args__ = (UniqueConstraint("run_id", "dimension", name="uq_label_item_run_dimension"),
                      Index("ix_label_item_agent_status", "agent_id", "status"))

    id: Mapped[int] = mapped_column(primary_key=True)
    agent_id: Mapped[int] = mapped_column(ForeignKey("agent.id", ondelete="CASCADE"))
    run_id: Mapped[str] = mapped_column(ForeignKey("harness_run.id", ondelete="CASCADE"))
    dimension: Mapped[str] = mapped_column(String(20))  # intent | domain | band
    outcome: Mapped[str] = mapped_column(String(20))  # agreed_confident | agreed_unsure | disagreed
    queue_reason: Mapped[str | None] = mapped_column(String(20), nullable=True)  # disagreed | audit
    # none (nothing to do) | auto (a training row from agreement) | open | resolved | discarded
    status: Mapped[str] = mapped_column(String(20))
    classifier_value: Mapped[str] = mapped_column(String(100))
    classifier_confidence: Mapped[float | None] = mapped_column(Float, nullable=True)
    classifier_confident: Mapped[bool] = mapped_column(Boolean)
    labeller_value: Mapped[str] = mapped_column(String(100))
    labeller_confidence: Mapped[float | None] = mapped_column(Float, nullable=True)
    catalog_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    final_value: Mapped[str | None] = mapped_column(String(100), nullable=True)
    destination: Mapped[str | None] = mapped_column(String(10), nullable=True)  # train | gold
    resolved_by: Mapped[str | None] = mapped_column(String(200), nullable=True)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class HarnessGoldTurn(Base):
    """A routed turn a reviewer sent to the router's fresh gold set, with its resolved labels. A turn here is never
    training data (spec `classifier-improvement-loop`, "Disagreements and audit samples are reviewed by a person")."""

    __tablename__ = "harness_gold_turn"

    id: Mapped[int] = mapped_column(primary_key=True)
    agent_id: Mapped[int] = mapped_column(ForeignKey("agent.id", ondelete="CASCADE"), index=True)
    run_id: Mapped[str] = mapped_column(ForeignKey("harness_run.id", ondelete="CASCADE"), unique=True)
    labels: Mapped[dict] = mapped_column(JSON, default=dict)  # intent / domain / band -> catalog value
    catalog_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    added_by: Mapped[str] = mapped_column(String(200), default="unknown")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class HarnessClassifierReport(Base):
    """A classifier health report (spec `classifier-improvement-loop`, "A scheduled health report says where the
    classifier is weak")."""

    __tablename__ = "harness_classifier_report"

    id: Mapped[int] = mapped_column(primary_key=True)
    agent_id: Mapped[int] = mapped_column(ForeignKey("agent.id", ondelete="CASCADE"), index=True)
    window_start: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    window_end: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    trigger: Mapped[str] = mapped_column(String(20))  # schedule | manual
    body: Mapped[dict] = mapped_column(JSON, default=dict)
    findings: Mapped[list] = mapped_column(JSON, default=list)
    created_by: Mapped[str] = mapped_column(String(200), default="unknown")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class HarnessClassifierRelease(Base):
    """A candidate classifier for a custom-kind classifier provider (spec `classifier-release`): its evaluation
    against the current one, its gates, recommended thresholds, and - once promoted - what it replaced."""

    __tablename__ = "harness_classifier_release"

    id: Mapped[int] = mapped_column(primary_key=True)
    agent_id: Mapped[int] = mapped_column(ForeignKey("agent.id", ondelete="CASCADE"), index=True)  # whose data
    provider: Mapped[str] = mapped_column(String(200))  # the production classifier provider it would replace
    candidate_provider: Mapped[str] = mapped_column(String(200))
    endpoint: Mapped[str] = mapped_column(String(500))
    version: Mapped[str | None] = mapped_column(String(100), nullable=True)
    training_cutoff: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    frozen_gold: Mapped[dict | None] = mapped_column(JSON, nullable=True)  # an attached route_eval report
    evaluation: Mapped[dict] = mapped_column(JSON, default=dict)
    gates: Mapped[dict] = mapped_column(JSON, default=dict)
    recommended: Mapped[dict] = mapped_column(JSON, default=dict)  # signal head -> min_confidence
    # registered | passed | failed | promoted | superseded | rolled_back
    status: Mapped[str] = mapped_column(String(20), default="registered")
    previous_release_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    previous_base_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    previous_thresholds: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    catalog_version: Mapped[int | None] = mapped_column(Integer, nullable=True)  # saved on promotion
    created_by: Mapped[str] = mapped_column(String(200), default="unknown")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    promoted_by: Mapped[str | None] = mapped_column(String(200), nullable=True)
    promoted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class HarnessSuiteBatch(Base):
    """A suite batch: test suites replayed through one hosted agent, one suite (batch) after another and one case at
    a time, in `live` (the active revision; recorded, evaluated and labelled like any turn) or `test` mode (the staged
    revision; ledger only)."""

    __tablename__ = "harness_suite_batch"

    id: Mapped[int] = mapped_column(primary_key=True)
    agent_id: Mapped[int] = mapped_column(ForeignKey("agent.id", ondelete="CASCADE"), index=True)
    mode: Mapped[str] = mapped_column(String(10), default="live")
    suite_ids: Mapped[list] = mapped_column(JSON, default=list)  # in run order
    format_prompts: Mapped[bool] = mapped_column(Boolean, default=True)
    # pending | running | done | cancelled | error | interrupted
    status: Mapped[str] = mapped_column(String(20), default="pending")
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    total: Mapped[int] = mapped_column(Integer, default=0)
    completed: Mapped[int] = mapped_column(Integer, default=0)
    current_suite_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cancel_requested: Mapped[bool] = mapped_column(Boolean, default=False)
    created_by: Mapped[str] = mapped_column(String(200), default="unknown")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    cases: Mapped[list[HarnessSuiteBatchCase]] = relationship(
        back_populates="batch", cascade="all, delete-orphan", passive_deletes=True,
        order_by="HarnessSuiteBatchCase.id",
    )


class HarnessSuiteBatchCase(Base):
    """One replayed case of a suite batch, with its deterministic score when the case allows one."""

    __tablename__ = "harness_suite_batch_case"

    id: Mapped[int] = mapped_column(primary_key=True)
    batch_id: Mapped[int] = mapped_column(ForeignKey("harness_suite_batch.id", ondelete="CASCADE"), index=True)
    suite_id: Mapped[int | None] = mapped_column(ForeignKey("suite.id", ondelete="SET NULL"), nullable=True)
    case_id: Mapped[int | None] = mapped_column(ForeignKey("test_case.id", ondelete="SET NULL"), nullable=True)
    title: Mapped[str] = mapped_column(String(200), default="")
    category: Mapped[str] = mapped_column(String(20))
    run_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    turn_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    status: Mapped[str] = mapped_column(String(20))  # the run's status, or `rejected`
    result: Mapped[str] = mapped_column(String(20), default="unscored")  # passed | failed | unscored
    score: Mapped[float | None] = mapped_column(Float, nullable=True)
    outcome: Mapped[str | None] = mapped_column(String(40), nullable=True)
    latency_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    batch: Mapped[HarnessSuiteBatch] = relationship(back_populates="cases")
