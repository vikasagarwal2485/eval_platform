export type Category = 'classification' | 'reasoning' | 'generation';
export const CATEGORIES: Category[] = ['classification', 'reasoning', 'generation'];

export interface ModelInfo {
  name: string;
  digest: string;
  size_bytes: number | null;
  parameter_size: string | null;
  quantization: string | null;
  family: string | null;
  capabilities: string[];
  thinking: boolean;
  /** `name` is the model reference: a bare Ollama name, or `@provider/model` for enterprise models */
  source: ModelSource;
  provider: string | null;
  provider_kind: ProviderKind | null;
  display_name: string | null;
  reasoning: boolean;
  /** tagged fit for the classification task on the Models page (mirrors `reasoning`) */
  classification: boolean;
  available: boolean;
  unavailable_reason: string | null;
}
export type ModelSource = 'local' | 'cloud';
export type ProviderKind = 'openai' | 'anthropic' | 'azure-openai' | 'ollama' | 'custom';

export interface Health {
  status: string;
  ollama: { reachable: boolean; base_url: string; version: string | null; error: string | null };
  providers: { name: string; kind: ProviderKind; key_env: string | null; key_available: boolean }[];
  config: { ollama_base_url: string; db_path: string; request_timeout_s: number };
}

// ---------------------------------------------------------------- cases & suites
export interface RubricCriterion {
  name: string;
  description?: string;
}
export interface Constraints {
  max_words?: number | null;
  min_words?: number | null;
  required_keywords?: string[];
  forbidden_keywords?: string[];
}
export interface CaseIn {
  category: Category;
  title?: string;
  prompt: string;
  system_prompt?: string | null;
  expected?: string | null;
  tags?: string[];
  labels?: string[];
  comparison?: 'text' | 'numeric';
  tolerance?: number;
  constraints?: Constraints | null;
  rubric?: RubricCriterion[] | null;
}
export interface CaseOut extends CaseIn {
  id: number;
  suite_id: number;
  position: number;
}
export interface Suite {
  id: number;
  name: string;
  description: string;
  is_builtin: boolean;
  case_count: number;
  counts_by_category: Partial<Record<Category, number>>;
}
export interface SuiteDetail extends Suite {
  cases: CaseOut[];
}

// ---------------------------------------------------------------- skills (add-run-skills)
export interface Skill {
  id: number;
  name: string;
  description: string;
  instructions: string;
  created_at: string;
}
/** What a run itself recorded at run-start - not a live registry lookup (add-run-skills). */
export interface SkillSnapshot {
  id: number;
  name: string;
  instructions: string;
}

// ---------------------------------------------------------------- runs
export interface RunConfig {
  temperature: number;
  seed: number;
  max_output_tokens: number;
  num_ctx: number;
  repeats: number;
  think: boolean;
  warmup: boolean;
  request_timeout_s?: number | null;
  judge_reasoning: boolean;
  skill_ids: number[];
  skills?: SkillSnapshot[]; // present once the run has started; the frozen content it used
  judge_skill_adherence: boolean; // also judge whether the response followed the attached skill(s)
}
export const DEFAULT_RUN_CONFIG: RunConfig = {
  temperature: 0,
  seed: 42,
  max_output_tokens: 4096,
  num_ctx: 8192,
  repeats: 1,
  think: true,
  warmup: true,
  request_timeout_s: null,
  judge_reasoning: false,
  skill_ids: [],
  judge_skill_adherence: false,
};

export type JudgeMode = 'none' | 'single' | 'cross_model';

export interface RunCreate {
  name?: string;
  models: string[];
  suite_ids?: number[];
  exclude_case_ids?: number[];
  case_ids?: number[];
  adhoc_cases?: CaseIn[];
  config?: Partial<RunConfig>;
  judge_model?: string | null;
  judge_mode?: JudgeMode;
}

export type RunStatus = 'queued' | 'running' | 'completed' | 'cancelled' | 'failed';
export interface Memory {
  size: number | null;
  size_vram: number | null;
}
export interface RunModel {
  id: number;
  name: string;
  digest: string;
  parameter_size: string | null;
  quantization: string | null;
  family: string | null;
  size_bytes: number | null;
  thinking: boolean;
  memory: Memory | null;
  source: ModelSource;
  provider: string | null;
  provider_kind: ProviderKind | null;
  model_versions: string[];
}
export interface RunCase {
  id: number;
  position: number;
  category: Category;
  title: string;
  prompt: string;
  system_prompt: string | null;
  expected: string | null;
  config: Record<string, unknown>;
  rubric: RubricCriterion[] | null;
}
export interface Run {
  id: number;
  name: string;
  status: RunStatus;
  config: RunConfig;
  judge_model: string | null;
  judge_mode: JudgeMode;
  models: RunModel[];
  case_count: number;
  progress: { completed: number; total: number };
  error: string | null;
  ollama_version: string | null;
  parent_run_id: number | null;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  cases?: RunCase[];
  current?: { model?: string; case_id?: number; case_title?: string; repeat?: number };
  busy?: boolean;
}

// ---------------------------------------------------------------- summary
export interface Stat {
  n: number;
  mean: number | null;
  median: number | null;
  p95: number | null;
  min: number | null;
  max: number | null;
  stdev: number | null;
}
export interface PerfStats {
  requests: number;
  warm_requests: number;
  cold_requests: number;
  latency_ms: Stat;
  ttft_ms: Stat;
  tokens_per_s: Stat;
  output_tokens: Stat;
  cold_load_ms: Stat;
}
export interface CategoryScore {
  score: number | null;
  scored: number;
  total: number;
  errors: number;
  unparseable: number;
}
export interface ClassificationMetrics {
  n: number;
  accuracy: number | null;
  unparseable: number;
  per_label: Record<
    string,
    { precision: number | null; recall: number | null; f1: number | null; support: number }
  >;
  confusion: { labels: string[]; rows: Record<string, Record<string, number>> } | null;
}
export interface SkillAdherenceStats {
  mean_score: number | null;
  judged: number;
  errors: number;
}
export interface LeaderRow {
  model: string;
  model_id: number;
  digest: string;
  parameter_size: string | null;
  quantization: string | null;
  source: ModelSource;
  provider: string | null;
  provider_kind: ProviderKind | null;
  model_versions: string[];
  categories: Partial<Record<Category, CategoryScore>>;
  composite: number | null;
  performance: PerfStats;
  performance_by_category: Partial<Record<Category, PerfStats>>;
  memory: Memory | null;
  classification: ClassificationMetrics | null;
  constraints: { passed: number; total: number } | null;
  self_judged: boolean;
  judges_per_answer: number | null;
  /** did THIS model follow the attached skill(s)? (add-skill-adherence-scoring) - `null` when the run
   * never judged skill adherence for it (no skill attached, or the judging toggle was off). */
  skill_adherence: SkillAdherenceStats | null;
  errors: number;
}
export type Weights = Record<Category, number>;
export interface JudgeStat {
  model: string;
  judged: number;
  errors: number;
  mean_score: number | null;
  reasoning_mean_score: number | null;
  skill_adherence_mean_score: number | null;
}
export interface Judgement {
  judge_model: string;
  value: number | null;
  outcome: 'judged' | 'error';
  criteria?: Record<string, { score: number; reason: string }>;
  raw_mean?: number;
  error?: string;
}

export interface Summary {
  run_id: number;
  status: RunStatus;
  weights: Weights;
  include_cold: boolean;
  attempt: { id: number; judge_model: string | null; judge_mode: JudgeMode } | null;
  attempts: { id: number; judge_model: string | null; judge_mode: JudgeMode; created_at: string }[];
  judging: { mode: JudgeMode; judges: JudgeStat[] };
  models_count: number;
  comparable: boolean;
  /** local and enterprise models together: speed figures are not like-for-like */
  mixed_sources: boolean;
  categories_present: Category[];
  leaderboard: LeaderRow[];
}

// ---------------------------------------------------------------- results
export interface ScoreRow {
  kind: string;
  value: number | null;
  outcome: string;
  detail: Record<string, unknown>;
}
export interface ResultItem {
  id: number;
  model: string;
  model_id: number;
  case_id: number;
  category: Category;
  repeat: number;
  status: 'ok' | 'error' | 'cancelled';
  output: string;
  thinking: string | null;
  error: string | null;
  is_cold: boolean;
  sent_prompt: string;
  template_version: string;
  latency_ms: number | null;
  ttft_ms: number | null;
  tokens_per_s: number | null;
  output_tokens: number | null;
  trace_id: string | null; // add-otel-tracing
  metrics: Record<string, number | boolean | null | Record<string, unknown>>;
  source: ModelSource;
  provider: string | null;
  model_version: string | null;
  attempts: number;
  params_applied: Record<string, unknown>;
  params_ignored: { name: string; reason: string }[];
  scores: ScoreRow[];
  primary: { value: number | null; outcome: string };
}
export interface ResultsResponse {
  attempt_id: number | null;
  results: ResultItem[];
}

// ---------------------------------------------------------------- compare
export interface Delta {
  a: number | null;
  b: number | null;
  delta: number | null;
}
export interface Compare {
  judging: { a: JudgeMode; b: JudgeMode; same: boolean };
  /** skills each run attached (add-run-skills); `same` compares the two runs' skill names, not instructions */
  skills: { a: SkillSnapshot[]; b: SkillSnapshot[]; same: boolean };
  a: { id: number; name: string; status: string };
  b: { id: number; name: string; status: string };
  models: {
    model: string;
    same_digest: boolean;
    composite: Delta;
    categories: Partial<Record<Category, Delta>>;
    performance: Record<'latency_ms' | 'ttft_ms' | 'tokens_per_s', Delta>;
    /** did this model follow the attached skill(s)? `null` when neither run judged it (add-skill-adherence-scoring) */
    skill_adherence: Delta | null;
    /** plausible reasons the performance numbers differ (cold starts, digest/skill/config changes) */
    performance_notes: string[];
  }[];
  only_in_a: string[];
  only_in_b: string[];
  cases: {
    model: string;
    category: Category;
    title: string;
    a: number | null;
    b: number | null;
    delta: number | null;
  }[];
}

// ---------------------------------------------------------------- events
export interface ResultEvent {
  result_id: number;
  model: string;
  case_id: number;
  repeat: number;
  status: string;
  outcome: string | null;
  value: number | null;
  latency_ms: number | null;
  tokens_per_s: number | null;
  is_cold: boolean;
  error: string | null;
}

// ---------------------------------------------------------------- providers
export interface ProviderModel {
  id: number;
  model_id: string;
  ref: string;
  display_name: string;
  enabled: boolean;
  reasoning: boolean;
  /** only meaningful when reasoning is true; e.g. "low" | "medium" | "high" */
  reasoning_effort: string | null;
  /** tagged fit for the classification task (mirrors `reasoning`) */
  classification: boolean;
}
export interface Provider {
  id: number;
  kind: ProviderKind;
  name: string;
  /** null for `ollama` - it has no key at all; `base_url` is that server's own address instead */
  key_env: string | null;
  base_url: string | null;
  /** required for azure-openai; unused by other kinds */
  api_version: string | null;
  /** only meaningful for `custom` - the path "Test connection" calls (never a chat completion); a documented
   * default applies when unset */
  health_check_path: string | null;
  /** whether this provider is actually usable right now (`add-provider-availability-gating`): the key is
   * present (always true for `ollama`/`custom`, neither of which has one) AND its last connection test, if one
   * was ever run, didn't fail. The key itself is never exposed. */
  key_available: boolean;
  /** why `key_available` is false; null when it's true */
  unavailable_reason: string | null;
  /** the outcome of the most recent "Test connection" call; null until one is ever run */
  last_test_status: ConnectionStatus | null;
  last_test_message: string | null;
  last_test_at: string | null;
  /** never set for `ollama` - nothing is sent anywhere, so there is nothing to acknowledge */
  data_sharing_acknowledged_at: string | null;
  created_at: string;
  models: ProviderModel[];
}
export interface ProviderCreate {
  kind: ProviderKind;
  name: string;
  key_env?: string | null; // required for every kind except `ollama`/`custom`
  base_url?: string | null;
  api_version?: string | null;
  health_check_path?: string | null; // only meaningful for `custom`
  acknowledge_data_sharing: boolean;
}
export type ConnectionStatus =
  | 'working'
  | 'key_not_set'
  | 'authentication_failed'
  | 'rate_limited'
  | 'unreachable'
  | 'no_deployments'
  | 'error';
export interface ConnectionTest {
  status: ConnectionStatus;
  message: string;
  base_url: string;
}
export interface AvailableModel {
  id: string;
  already_added: boolean;
}

// ---------------------------------------------------------------- agents (live evaluation)
export type AgentKind = 'chatbot' | 'reasoning' | 'router' | 'classification' | 'qa' | 'generation';
/** add-config-first-agent-harness: `external` agents run themselves and report in; `hosted` ones run on the
 * platform from their active spec revision. */
export type AgentRuntime = 'external' | 'hosted';
export type AgentStatus = 'active' | 'paused';
export type AgentLiveness = 'live' | 'idle' | 'offline' | 'paused';

export interface EvalConfig {
  evaluators: string[];
  sample_rate: number;
  quiet_period_s: number;
  context_turns: number;
  attention_threshold: number;
  abandon_after_s: number;
  retention_days: number | null;
}
export const DEFAULT_EVAL_CONFIG: EvalConfig = {
  evaluators: [],
  sample_rate: 1,
  quiet_period_s: 20,
  context_turns: 4,
  attention_threshold: 0.5,
  abandon_after_s: 600,
  retention_days: null,
};

/** A declared model given as an object instead of a plain string, to carry generation-parameter overrides
 * (e.g. temperature) alongside the model reference (`add-gateway-model-sync`). `params` is passed through
 * opaquely to the gateway sync step - this type does not know any individual provider's valid parameter set.
 *
 * `fallback` (`add-declared-model-fallback`) is an optional second model reference the platform falls back to
 * (via its own synced gateway model group) when the primary becomes unreachable - validated the same way as
 * `model`, with no separate `params`/`fallback` of its own. */
export interface DeclaredModelSpec {
  model: string;
  params?: Record<string, unknown>;
  fallback?: string;
}
/** One or more models the agent declares it uses, keyed by the task each serves (e.g. "reasoning",
 * "generation"); an agent with one undifferentiated task uses the conventional key "default"
 * (add-agent-multi-model-registry - replaced the single `declared_model` string). A value is either a plain
 * model-reference string, or a `DeclaredModelSpec` object carrying generation-parameter overrides. */
export type DeclaredModels = Record<string, string | DeclaredModelSpec>;

/** Per-task-type result of syncing a declared model to the shared LLM gateway (`add-gateway-model-sync`) -
 * present on a create/update response only when that call touched `declared_models`; `"*"` covers the case
 * where sync could not be attempted at all (no gateway configured). Never blocks the save that produced it. */
export type GatewaySyncResult = Record<
  string,
  { status: 'ok' | 'error' | 'skipped'; detail?: string }
>;

export interface Agent {
  id: number;
  name: string;
  kind: AgentKind;
  declared_models: DeclaredModels;
  status: AgentStatus;
  liveness: AgentLiveness;
  token_prefix: string;
  eval_config: EvalConfig;
  rubric: RubricCriterion[] | null;
  provider_acks: string[];
  last_seen_at: string | null;
  created_at: string;
  /** present only on create and on token rotation - shown once, never stored client-side beyond that response */
  token?: string;
  /** present only on a create/update response that touched declared_models */
  gateway_sync?: GatewaySyncResult;
  /** add-agent-playground: whether this agent can be spawned from the Playground tab, which catalog
   * flavor it was marked eligible as, whether a gateway virtual key is currently stored for it (never
   * the key itself), and - `router`-kind only - the other registered agents it may hand off to, by
   * name. A list: the platform places no limit on how many, even though today's one reference router
   * script only ever consumes the first. */
  playground_eligible: boolean;
  flavor: string | null;
  playground_gateway_key_configured: boolean;
  handoff_agent_names: string[];
  /** absent only in fixtures predating the harness; treat missing as `external` */
  runtime?: AgentRuntime;
  active_revision_id?: number | null;
  /** add-shared-control-plane: an external agent's governance settings (null for a hosted agent) */
  governance?: AgentGovernance | null;
  governance_status?: GovernanceStatus | null;
  /** add-external-agent-policy-specs: an external agent's active and staged governance revision numbers */
  governance_revisions?: { active: number | null; staged: number | null } | null;
}

export type DataClassification = 'public' | 'internal' | 'confidential' | 'restricted';
export const DATA_CLASSIFICATIONS: DataClassification[] = [
  'public',
  'internal',
  'confidential',
  'restricted',
];
export type EnforcementMode = 'enforce' | 'monitor';

/** add-shared-control-plane: how the control plane governs an external agent. */
export interface AgentGovernance {
  data_classification: DataClassification;
  enforcement_mode: EnforcementMode;
  /** declared key -> the model used when that key's provider is not allowed for a request */
  policy_fallbacks: Record<string, string>;
  connector_allowlist: string[];
}

/** Over the last 7 days: whether every model call the agent's turns reported was decided by the control plane. */
export interface GovernanceStatus {
  status: 'governed' | 'monitored' | 'ungoverned' | 'unknown';
  enforced_by?: 'harness';
  turns?: number;
  by_governance?: Record<string, number>;
  would_deny?: number;
  last_ungoverned_turn?: {
    id: number;
    turn_id: string;
    governance: string;
    reason?: string | null;
  };
}

/** One control-plane decision (a model call, tool call, route or hand-off to a person) of an agent. */
export interface ControlDecisionRow {
  id: number;
  agent_id: number | null;
  runtime: string;
  kind: 'model' | 'tool' | 'route' | 'handoff' | 'handoff_reply';
  turn_id: string | null;
  session_id: string | null;
  group: string | null;
  model: string | null;
  provider: string | null;
  decision: 'allow' | 'substitute' | 'redact' | 'deny';
  would_decision: string | null;
  mode: 'enforce' | 'monitor' | 'harness';
  code: string | null;
  reason: string;
  classification: DataClassification | null;
  reasons: { level?: string; reasons?: { source: string; level: string; policy?: string }[] };
  policies: unknown[];
  baseline_version: number | null;
  tokens: number | null;
  cost: number | null;
  /** add-external-agent-policy-specs: the governance revision it was decided under, and the test grant */
  governance_revision?: number | null;
  test_grant?: 'valid' | 'rejected' | null;
  ts: string | null;
  /** add-human-handoff-ledger: a `handoff` decision's hand-off (types and ids, never values) */
  handoff?: {
    id: string;
    destination: string;
    channel: string | null;
    released: string[];
    withheld: { type: string; by: string }[];
    delivery: string;
    external_ref: string | null;
  } | null;
}
export interface AgentCreate {
  name: string;
  kind: AgentKind;
  declared_models: DeclaredModels;
  eval_config?: Partial<EvalConfig>;
  rubric?: RubricCriterion[] | null;
  provider_acks?: string[];
  handoff_agent_names?: string[];
  data_classification?: DataClassification;
  enforcement_mode?: EnforcementMode;
  policy_fallbacks?: Record<string, string>;
  connector_allowlist?: string[];
}
export interface AgentSettingsUpdate {
  // `undefined`/omitted leaves kind unchanged - validated server-side (playground-flavor and
  // hand-off-target consistency; never silently breaks another agent's configuration).
  kind?: AgentKind;
  declared_models?: DeclaredModels;
  eval_config?: Partial<EvalConfig>;
  rubric?: RubricCriterion[] | null;
  clear_rubric?: boolean;
  provider_acks?: string[];
  // `undefined`/omitted leaves it unchanged; `[]` explicitly clears it - a list needs no separate
  // `clear_*` escape hatch, unlike the single-name field this replaced: the empty list already
  // says exactly that, unambiguously.
  handoff_agent_names?: string[];
  // add-shared-control-plane: an external agent's governance; omitted leaves each unchanged
  data_classification?: DataClassification;
  enforcement_mode?: EnforcementMode;
  policy_fallbacks?: Record<string, string>;
  connector_allowlist?: string[];
}

/** `add-agent-playground`: one entry from the static agent-flavor catalog (`GET /agents/catalog`) - a
 * runnable script this repo ships, not a registered `Agent` row. */
export interface AgentCatalogFlavor {
  id: string;
  kind: AgentKind;
  description: string;
  task_slots: string[];
  accepts: string[];
}

export type MintStatus = { status: 'ok' | 'error' | 'skipped'; detail?: string };

/** Response shape shared by the three playground-eligibility endpoints (enable/disable/rotate). */
export interface PlaygroundCredentialsResult extends Agent {
  /** shown once, exactly like registration/rotation's own `token` field */
  token?: string;
  gateway_key_mint?: MintStatus;
}

export interface PlaygroundSpawnResult {
  status: 'ok' | 'timeout' | 'error';
  returncode?: number;
  stderr?: string;
}

export type TurnStatus = 'open' | 'ok' | 'error' | 'abandoned';
export type EvaluationStatus = 'pending' | 'running' | 'done' | 'skipped' | 'error';

/** API-facing view of one evaluator's verdict (backend `judgement_summary`) - a flat shape, not nested under a
 * `detail` key: only the aggregate `AgentEvaluation.detail` wraps things. */
export interface AgentJudgement {
  judge_model: string;
  value: number | null;
  outcome: 'judged' | 'error';
  criteria?: Record<string, { score: number; reason: string }>;
  raw_mean?: number;
  error?: string;
  attempts?: number;
  judge_metrics?: unknown;
  /** add-human-handoff-ledger: criteria the `handoff_v1` judge was not asked (a refused hand-off) */
  not_applicable?: string[];
}
export interface AgentEvaluation {
  id: number;
  attempt_no: number;
  status: EvaluationStatus;
  skip_reason: string | null;
  evaluators: string[];
  rubric: RubricCriterion[];
  value: number | null;
  detail: {
    self_judged?: boolean;
    judges_used?: number;
    judgements?: AgentJudgement[];
    [key: string]: unknown;
  };
  reference_result: {
    value: number | null;
    outcome: string;
    detail: Record<string, unknown>;
  } | null;
  created_at: string;
  finished_at: string | null;
  /** For a `no_eligible_evaluator` skip: which model of the turn each evaluator is, and whose steps used it. */
  excluded?: EvaluatorExclusion[];
}
export interface EvaluatorExclusion {
  evaluator: string;
  model: string;
  steps: { agent: string | null; step: string | null }[];
}
/** add-classifier-improvement-loop: one dimension of a router turn's routing decision, as the labeller checked it. */
export interface RoutingCheckDimension {
  dimension: 'intent' | 'domain' | 'band';
  classifier_value: string | null;
  classifier_confidence: number | null;
  classifier_confident: boolean;
  labeller_value: string | null;
  labeller_confidence: number | null;
  /** null: one side gave no value, so the dimension was not compared */
  outcome: 'agreed_confident' | 'agreed_unsure' | 'disagreed' | null;
  status: 'none' | 'auto' | 'open' | 'resolved' | 'discarded' | null;
  final_value: string | null;
}
export type RoutingCheck =
  | {
      state: 'checked' | 'failed';
      labeller: string;
      error: string | null;
      off_catalog: { dimension: string; value: string | null }[];
      latency_ms: number | null;
      checked_at: string | null;
      dimensions: RoutingCheckDimension[];
    }
  | { state: 'pending'; labeller: string | null }
  | { state: 'skipped'; reason: string }
  | { state: 'off' };
export interface AgentSpan {
  id: number;
  kind: 'llm' | 'tool';
  model: string | null;
  name: string | null;
  input: Record<string, unknown>;
  output: string;
  thinking: string | null;
  error: string | null;
  started_at: string | null;
  ended_at: string | null;
  latency_ms: number | null;
  ttft_ms: number | null;
  prompt_tokens: number | null;
  completion_tokens: number | null;
}
export interface AgentTurn {
  id: number;
  external_id: string;
  session_id: string | null;
  seq: number;
  status: TurnStatus;
  input: string;
  output: string;
  reference: string | null;
  /** The system prompt actually in effect for this turn (post skill-composition), whichever way the
   * turn was launched (terminal or the platform's own Playground) - `null` only when the agent sent
   * none at all, never omitted just because it's the script's own hardcoded default rather than an
   * explicit override (`add-agent-playground`). */
  system_prompt: string | null;
  error: string | null;
  models: string[];
  models_unknown: boolean;
  truncated: boolean;
  latency_ms: number | null;
  prompt_tokens: number | null;
  completion_tokens: number | null;
  cost: number | null; // add-otel-tracing
  trace_id: string | null; // add-otel-tracing
  started_at: string | null;
  ended_at: string | null;
  latest_evaluation: { status: EvaluationStatus; value: number | null } | null;
  /** Turn lists only: a routed turn's routing check - `checked` when the labeller answered, `disagreed` the
   * dimensions waiting for review. Absent or null for a turn that was not routed. */
  routing?: { checked: boolean; disagreed: number } | null;
  /** add-external-agent-policy-specs: `test` for a Test console turn; the governance revision it ran under */
  traffic?: 'live' | 'test';
  /** add-human-handoff-ledger D10: `person` for a reply to a hand-off (never evaluated) */
  author?: 'agent' | 'person';
  governance_revision?: number | null;
  governance?: string | null;
  governance_detail?: TurnGovernanceDetail | null;
  /** Turn lists only: the hand-offs to a person the turn ended in - its own, or one raised by an agent it routed to */
  handoffs_to_person?: HandoffBrief[];
}

/** One audit-only finding of an `output` policy on an external turn - counts, never the matched text. */
export interface OutputFinding {
  policy_id: string;
  source: 'org' | 'agent';
  action: 'redact' | 'deny';
  audit_only: true;
  types: string[];
  counts: Record<string, number>;
  reason: string;
}
export interface TurnGovernanceDetail {
  reason?: string | null;
  output_findings?: OutputFinding[];
  output_redacted?: boolean;
  output_policy_violation?: string[];
  /** add-human-handoff-ledger D10: a person's reply - the hand-off it answers and the destination that wrote it */
  handoff_id?: string;
  replied_by?: string;
  [key: string]: unknown;
}
export interface AgentTurnDetail extends AgentTurn {
  spans: AgentSpan[];
  evaluations: AgentEvaluation[];
  /** null for a turn that was not routed by a catalog router */
  routing_check?: RoutingCheck | null;
  /** add-human-handoff-ledger: the turn's hand-offs to a person, and their own (`handoff_v1`) evaluations */
  handoffs?: Handoff[];
  handoff_evaluations?: AgentEvaluation[];
  /** a router's turn: hand-offs raised by an agent it routed to (stored against that agent's turn) */
  routed_handoffs?: (Handoff & { raised_by: HandoffBrief })[];
}

// ------------------------------------------------------------------ add-human-handoff-ledger
export interface HandoffEvent {
  id: number;
  type: string;
  recipient_category: string | null;
  types: string[];
  external_ref: string | null;
  note: string | null;
  ts: string | null;
  /** a `replied` event: the turn the person's message became */
  reply_turn_id?: string | null;
  /** a `replied` event on a turn page: the reply as stored, and the (customer-facing) turn it became */
  reply?: { turn_id: number; agent_id: number; message: string };
}

export interface Handoff {
  id: string;
  runtime: 'hosted' | 'external';
  destination: string;
  channel: string | null;
  reason: string;
  summary: string;
  trigger: string;
  decision: string;
  would_decision: string | null;
  mode: string;
  code: string | null;
  classification: string | null;
  found: Record<string, number>;
  released: string[];
  withheld: { type: string; by: string }[];
  delivery: string;
  delivered_by: string;
  delivery_error: string | null;
  external_ref: string | null;
  created_at: string | null;
  events?: HandoffEvent[];
}

/** One row of an agent's hand-off list (Quality tab): `waiting` while a person still owes the customer a reply. */
export interface AgentHandoffRow extends HandoffBrief {
  reason: string;
  waiting: boolean;
  waiting_minutes: number | null;
  pickup_minutes: number | null;
  reply_minutes: number | null;
}

/** A hand-off to a person in one line, for lists: who raised it (agent, run, turn), where it went, its ticket,
 * its latest state, and the turns the person's replies became (on the customer-facing agent). */
export interface HandoffBrief {
  id: string;
  agent_id: number;
  agent_name: string | null;
  run_id: string | null;
  turn_id: number | null;
  destination: string;
  channel: string | null;
  decision: string;
  delivery: string;
  external_ref: string | null;
  /** the latest outcome event (`picked_up`, `replied`, `resolved`, ...), else `refused` or the delivery state */
  state: string;
  replies: { turn_id: number; agent_id: number }[];
  created_at: string | null;
}

export interface AgentSummarySeriesPoint {
  bucket: string;
  count: number;
  quality_mean: number | null;
}
export interface AgentEvaluatorStat {
  model: string;
  mean_score: number | null;
  judged: number;
  errors: number;
}
export interface AgentSummary {
  window: string;
  turns: { total: number; ok?: number; error?: number; open?: number; abandoned?: number };
  quality: { mean: number | null; evaluated: number; below_threshold: number; threshold: number };
  latency_ms: { p50: number | null; p95: number | null };
  error_rate: number | null;
  tokens: { prompt: number; completion: number };
  evaluators: AgentEvaluatorStat[];
  backlog: { pending: number; skipped: Record<string, number> };
  series: AgentSummarySeriesPoint[];
  /** add-human-handoff-ledger: hand-offs to a person in the window (absent from an older platform) */
  handoffs?: HandoffSummary;
}
export interface HandoffSummary {
  total: number;
  denied: number;
  rate: number | null;
  picked_up: number;
  median_pickup_minutes: number | null;
  resolved_share: number | null;
  info_requested_share: number | null;
  replied_share?: number | null;
  median_reply_minutes?: number | null;
  /** not windowed: delivered hand-offs older than 7 days with no outcome event */
  no_outcome_after_7d: number;
  score_mean: number | null;
  scored: number;
}
export interface AttentionItem {
  turn_id: number;
  value: number;
  input: string;
  output: string;
  ended_at: string | null;
}

// ------------------------------------------------------------------ add-otel-tracing: GET /api/traces/{trace_id}
// Tempo's own JSON shape for a trace (OTLP proto-JSON encoding) - passed through by the backend's proxy
// unmodified. `traceId`/`spanId`/`parentSpanId` are base64, not hex; `*TimeUnixNano` are decimal-string epoch
// nanoseconds (too large for a JS `number` without precision loss - parsed as `BigInt` in `lib/trace.ts`).
export interface TempoAttributeValue {
  stringValue?: string;
  intValue?: string | number;
  doubleValue?: number;
  boolValue?: boolean;
  arrayValue?: { values?: TempoAttributeValue[] };
}
export interface TempoAttribute {
  key: string;
  value: TempoAttributeValue;
}
export interface TempoRawSpan {
  traceId: string;
  spanId: string;
  parentSpanId?: string;
  name: string;
  kind?: string;
  startTimeUnixNano: string;
  endTimeUnixNano: string;
  attributes?: TempoAttribute[];
  events?: { timeUnixNano: string; name: string; attributes?: TempoAttribute[] }[];
  status?: { code?: string; message?: string };
}
export interface TempoScopeSpans {
  scope?: { name?: string };
  spans: TempoRawSpan[];
}
export interface TempoResourceSpans {
  resource?: { attributes?: TempoAttribute[] };
  scopeSpans: TempoScopeSpans[];
}
export interface TempoTrace {
  /** Tempo's v1 trace-by-id API */
  batches?: TempoResourceSpans[];
  /** Tempo's v2 API / plain OTLP JSON */
  resourceSpans?: TempoResourceSpans[];
}
