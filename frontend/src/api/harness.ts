/** Types and react-query hooks for the config-first agent harness (`/api/harness/**`,
 * add-config-first-agent-harness design.md D16). Kept in one module, separate from the main `types.ts`/`hooks.ts`,
 * so the harness surface can be read (and grow) on its own. */
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { api } from './client';
import { keys as baseKeys } from './hooks';
import type {
  Agent,
  ControlDecisionRow,
  MintStatus,
  GatewaySyncResult,
  HandoffBrief,
  TurnGovernanceDetail,
} from './types';

// ------------------------------------------------------------------ types
export interface SpecIssue {
  path: string;
  message: string;
  rule: string;
}

export interface ValidationReport {
  ok: boolean;
  errors: SpecIssue[];
  spec_hash: string | null;
}

export type RevisionStatus = 'draft' | 'staged' | 'active' | 'retired';
export type GateStatus = 'waiting' | 'running' | 'passed' | 'failed' | 'error';

export interface GateCase {
  case_id: number;
  title: string;
  category: string;
  verdict: 'passed' | 'failed' | 'unscored';
  value: number | null;
  outcome: string;
  status: string;
  run_id: string | null;
  error: string | null;
}

export interface GateResult {
  status: GateStatus;
  suite?: string | null;
  categories?: string[];
  min_pass_rate?: number | null;
  pass_rate?: number | null;
  scored?: number;
  passed?: number;
  unscored?: number;
  reason?: string;
  error?: string;
  cases?: GateCase[];
  promoted?: boolean;
}

export interface Revision {
  id: number;
  agent_id: number;
  number: number;
  status: RevisionStatus;
  spec_hash: string;
  created_at: string | null;
  created_by: string;
  note: string | null;
  gate_result: GateResult | null;
  staged_at: string | null;
  activated_at: string | null;
  retired_at: string | null;
  spec?: Record<string, unknown>;
  spec_yaml?: string;
}

export interface HostedAgent extends Agent {
  active_revision: Revision | null;
  staged_revision: Revision | null;
  revision_count: number;
}

export interface RegisterHostedResult extends HostedAgent {
  token: string;
  gateway_sync: GatewaySyncResult;
  gateway_key_mint: MintStatus;
  gate?: { status: GateStatus };
}

export type InvokeStatus = 'ok' | 'error' | 'denied' | 'budget_exceeded' | 'timeout';
export type Traffic = 'live' | 'test' | 'gate' | 'sweep';

export interface PolicyDecision {
  hook: string;
  policy_id: string;
  source: string;
  decision: string;
  reason: string;
  ts: string;
  meta: Record<string, unknown>;
}

export interface RunUsage {
  llm_calls: number;
  tool_calls: number;
  prompt_tokens: number;
  completion_tokens: number;
  total_tokens: number;
  cost: number | null;
  duration_ms: number | null;
  policies_evaluated?: number;
}

export interface InvokeResult {
  status: InvokeStatus;
  output: string;
  error: string | null;
  run_id: string;
  turn_id: number | null;
  turn_external_id: string;
  session_id: string;
  revision: number;
  spec_hash: string;
  traffic: Traffic;
  usage: RunUsage;
  decisions: PolicyDecision[];
  child_run_ids: string[];
}

export interface RunSpan {
  name: string;
  type: 'llm' | 'tool';
  /** a tool span's tool name */
  tool?: string | null;
  started_at?: string | null;
  ended_at?: string | null;
  kind?: string | null;
  model?: string | null;
  output?: string;
  result?: string | null;
  args?: Record<string, unknown>;
  thinking?: string | null;
  error?: string | null;
  prompt_tokens?: number | null;
  completion_tokens?: number | null;
  /** add-tiered-model-routing: additive `harness.*` attributes (tier choice, routing difficulty), when present. */
  harness?: Record<string, string | number | boolean>;
  /** a model call's messages as sent - after the `pre_model` policies (recorded since this field was added) */
  input_messages?: { role: string; content?: string | null }[];
}

export interface RunLink {
  id: string;
  agent_id: number;
  agent_name: string | null;
  status: string;
}

export interface HarnessRun {
  id: string;
  agent_id: number;
  revision: number | null;
  spec_hash: string;
  traffic: Traffic;
  turn_external_id: string;
  session_id: string;
  parent_run_id: string | null;
  depth: number;
  status: InvokeStatus | 'running';
  error: string | null;
  usage: RunUsage;
  decision_count: number;
  difficulty?: number | null;
  difficulty_source?: DifficultySource | null;
  tier_choices?: TierChoice[];
  /** add-classification-aware-model-routing: the request's data classification and why. */
  data_classification?: DataClassification | null;
  classification_reasons?: ClassificationReasons | null;
  started_at: string | null;
  ended_at: string | null;
  /** the turn the run answered (`null` when it left none, e.g. a gate run) */
  turn_id?: number | null;
  /** run lists: the agents this run routed the request to */
  routed_to?: string[];
  /** hand-offs to a person raised by this run or by a run it routed to */
  handoffs_to_person?: HandoffBrief[];
  /** run lists: decision counts by outcome over the run and the runs it routed to (control plane and policies) */
  decision_counts?: Record<string, number>;
}

export interface HarnessRunDetail extends HarnessRun {
  routing_signal?: RoutingRecord | null;
  route_intent?: string | null;
  route_domain?: string | null;
  input: string;
  reference: string | null;
  output: string;
  decisions: PolicyDecision[];
  spans: RunSpan[];
  agent_name: string | null;
  turn_id: number | null;
  children: RunLink[];
  parent?: RunLink | null;
  /** the run's turns - its own and those of the runs it routed to - shaped as an external run's turns */
  turns?: RunTurn[];
}

/** One turn of a run, hosted or external: the agent's own (`own`) or one it routed to (`handoff`). A hosted turn adds
 * its run id, the spans the runtime recorded (messages as sent) and its policy decisions. */
export interface RunTurn extends ExternalTestRunTurn {
  turn_id: number;
  run_id?: string | null;
  spans?: RunSpan[];
  policy_decisions?: PolicyDecision[];
}

export interface Connector {
  id: number;
  name: string;
  transport: 'mcp_stdio' | 'mcp_http';
  stdio?: { interpreter: string | null; command: string | null; args: string[]; cwd: string };
  http?: { url: string };
  tools: string[];
  credential_env: Record<string, string>;
  timeout_s: number;
  enabled: boolean;
  used_by?: string[];
}

export interface ConnectorIn {
  name: string;
  transport: 'mcp_stdio' | 'mcp_http';
  stdio?: { interpreter?: string | null; command?: string | null; args?: string[]; cwd?: string };
  http?: { url: string };
  tools: string[];
  credential_env?: Record<string, string>;
  timeout_s?: number;
  enabled?: boolean;
}

export interface ConnectorTool {
  name: string;
  description: string;
  allowed: boolean;
}

export interface OrgPolicy {
  version: number;
  policy: Record<string, unknown>;
  policy_yaml: string;
  policy_hash: string;
  updated_at: string | null;
  updated_by: string;
}

export interface ComplianceReport {
  version: number;
  out_of_compliance: {
    agent_id: number;
    agent: string;
    revision: number;
    status: string;
    issues: SpecIssue[];
  }[];
  orphaned_candidate_groups: string[] | null;
}

export interface AuditEvent {
  id: number;
  ts: string | null;
  actor: string;
  action: string;
  target_type: string;
  target_id: string;
  details: Record<string, unknown>;
}

// ------------------------------------------------------------------ add-tiered-model-routing
export type Tier = 'low' | 'medium' | 'high';
export const TIERS: Tier[] = ['low', 'medium', 'high'];
export type DifficultySource = 'router' | 'estimator' | 'default' | 'forced';

/** One tiered model call of a run: the tier difficulty selected, the tier actually used (after any cost-ceiling
 * step-down), and why. */
export interface TierChoice {
  slot: string;
  selected: Tier;
  used: Tier;
  difficulty: number | null;
  source: DifficultySource;
  stepdown_reason: string | null;
  estimated_cost?: number | null;
  model?: string | null;
  cost?: number | null;
}

export type SlotModel =
  string | { model: string; fallback?: string; params?: Record<string, unknown> };

/** A tiered model slot in a spec (`models.<slot>` with `tiers`). */
export interface TieredSlotSpec {
  tiers: Partial<Record<Tier, SlotModel>>;
  default: Tier;
  thresholds: number[];
}

export function isTieredSlot(v: unknown): v is TieredSlotSpec {
  return typeof v === 'object' && v !== null && 'tiers' in v;
}

export function slotModelRef(m: SlotModel | undefined): string {
  return typeof m === 'string' ? m : (m?.model ?? '');
}

/** The difficulty range each declared tier of a slot covers, in low < medium < high order (`null` = unreachable). */
export function tierRanges(
  slot: TieredSlotSpec,
): { tier: Tier; from: number; to: number; reachable: boolean }[] {
  const tiers = TIERS.filter((t) => t in slot.tiers);
  return tiers.map((tier, i) => {
    const from = i === 0 ? 0 : slot.thresholds[i - 1];
    const to = i < slot.thresholds.length ? slot.thresholds[i] : 1;
    return { tier, from, to, reachable: i === tiers.length - 1 ? from < 1 : from < to };
  });
}

export interface SweepTierEstimate {
  runs: number;
  calls: number;
  cost_usd: number;
  unpriced: string[];
}

export interface SweepEstimate {
  tiers: Partial<Record<Tier, SweepTierEstimate>>;
  total_cost_usd: number;
  runs: number;
  difficulty_runs: number;
  difficulty_source: 'router' | 'estimator' | 'case_config';
  unpriced: string[];
}

export type SweepStatus = 'pending' | 'running' | 'done' | 'stopped' | 'error';

export interface TierSweepCase {
  case_id: number | null;
  tier: Tier;
  run_id: string | null;
  status: string;
  score: number | null;
  method: 'deterministic' | 'judge' | 'unscored' | 'run_failed';
  cost: number | null;
  latency_ms: number | null;
  difficulty: number | null;
  difficulty_source: string | null;
}

export interface TierSweep {
  id: number;
  agent_id: number;
  revision: number;
  suite_id: number | null;
  categories: string[];
  status: SweepStatus;
  error: string | null;
  budget_usd: number;
  spent_usd: number;
  estimate: SweepEstimate;
  total: number;
  completed: number;
  created_by: string;
  created_at: string | null;
  finished_at: string | null;
  cases?: TierSweepCase[];
}

export interface TierCell {
  n: number;
  score: number | null;
  cost: number | null;
}

export interface BucketRecommendation {
  bucket: number;
  range: [number, number];
  choice: Tier | null;
  reason: 'meets_objective' | 'floor_unmet' | 'ceiling_unmet' | 'insufficient' | null;
  cells: Partial<Record<Tier, TierCell>>;
  smoothed?: boolean;
  inherited?: boolean;
  note?: string;
}

export interface SlotRecommendation {
  buckets: BucketRecommendation[];
  thresholds: number[] | null;
  default: Tier | null;
  current: { thresholds: number[]; default: Tier };
}

export interface TierFinding {
  type: 'floor_unmet' | 'ceiling_unmet' | 'insufficient' | 'live_divergence';
  slot: string;
  bucket?: number;
  range?: [number, number];
  quality_floor?: number | null;
  ceiling?: number | null;
  best_tier_within_ceiling?: Tier;
  best_score_within_ceiling?: number;
  tier_meeting_floor?: Tier | null;
  tier_meeting_floor_cost?: number | null;
  tier_meeting_floor_score?: number | null;
  cheapest_cost?: number;
  tier?: Tier;
  live_score?: number;
  observations?: number;
  message?: string;
}

export interface TierAnalysis {
  id: number;
  agent_id: number;
  sweep_id: number | null;
  source_revision: number;
  objective: { quality_floor: number | null; max_cost_per_turn_usd: number | null };
  matrix: Record<string, Record<string, Partial<Record<Tier, TierCell>>>>;
  live: { observations: number; slots: Record<string, unknown> };
  recommendations: Record<string, SlotRecommendation>;
  findings: TierFinding[];
  applied_revision: number | null;
  created_by: string;
  created_at: string | null;
}

/** The structured `detail` of a 422 `invalid_spec` response: every issue, each with its path. */
export function specIssues(detail: unknown): SpecIssue[] {
  const d = detail as { errors?: SpecIssue[] } | undefined;
  return Array.isArray(d?.errors) ? d!.errors : [];
}

// ------------------------------------------------------------------ keys and hooks
export const hkeys = {
  hosted: (id: number) => ['harness-agent', id] as const,
  revisions: (id: number) => ['harness-revisions', id] as const,
  revision: (id: number, n: number) => ['harness-revision', id, n] as const,
  gate: (id: number, n: number) => ['harness-gate', id, n] as const,
  runs: (id: number, traffic: string) => ['harness-runs', id, traffic] as const,
  run: (id: number, runId: string) => ['harness-run', id, runId] as const,
  turnRun: (id: number, turnId: number) => ['harness-turn-run', id, turnId] as const,
  connectors: ['harness-connectors'] as const,
  connectorTools: (name: string) => ['harness-connector-tools', name] as const,
  orgPolicy: ['harness-org-policy'] as const,
  compliance: ['harness-compliance'] as const,
  audit: (targetType: string) => ['harness-audit', targetType] as const,
  sweeps: (id: number) => ['harness-tier-sweeps', id] as const,
  catalog: (name: string) => ['harness-catalog', name] as const,
  catalogVersions: (name: string) => ['harness-catalog-versions', name] as const,
  agreement: (id: number, window: string) => ['harness-routing-agreement', id, window] as const,
  sweep: (id: number, sid: number) => ['harness-tier-sweep', id, sid] as const,
  analyses: (id: number) => ['harness-tier-analyses', id] as const,
};

export const useHostedAgent = (id: number, enabled = true) =>
  useQuery({
    queryKey: hkeys.hosted(id),
    queryFn: () => api.get<HostedAgent>(`/harness/agents/${id}`),
    enabled,
  });

export const useRevisions = (id: number) =>
  useQuery({
    queryKey: hkeys.revisions(id),
    queryFn: () => api.get<Revision[]>(`/harness/agents/${id}/revisions`),
  });

export const useRevision = (id: number, n: number | null) =>
  useQuery({
    queryKey: hkeys.revision(id, n ?? -1),
    queryFn: () => api.get<Revision>(`/harness/agents/${id}/revisions/${n}`),
    enabled: n !== null,
  });

export const useGate = (id: number, n: number | null, poll: boolean) =>
  useQuery({
    queryKey: hkeys.gate(id, n ?? -1),
    queryFn: () =>
      api.get<{ revision: number; status: RevisionStatus; gate: GateResult | null }>(
        `/harness/agents/${id}/revisions/${n}/gate`,
      ),
    enabled: n !== null,
    refetchInterval: poll ? 1000 : false,
  });

export const useRuns = (id: number, traffic: string, status = '') =>
  useQuery({
    queryKey: [...hkeys.runs(id, traffic), status] as const,
    queryFn: () => {
      const q = new URLSearchParams();
      if (traffic) q.set('traffic', traffic);
      if (status) q.set('status', status);
      const qs = q.toString();
      return api.get<HarnessRun[]>(`/harness/agents/${id}/runs${qs ? `?${qs}` : ''}`);
    },
  });

export const useRun = (id: number, runId: string | null) =>
  useQuery({
    queryKey: hkeys.run(id, runId ?? ''),
    queryFn: () => api.get<HarnessRunDetail>(`/harness/agents/${id}/runs/${runId}`),
    enabled: runId !== null,
  });

export const useTurnRun = (id: number, turnId: number | null, enabled: boolean) =>
  useQuery({
    queryKey: hkeys.turnRun(id, turnId ?? -1),
    queryFn: () => api.get<HarnessRunDetail>(`/harness/agents/${id}/turns/${turnId}/run`),
    enabled: enabled && turnId !== null,
    retry: false,
  });

function useInvalidateAgent(id: number) {
  const qc = useQueryClient();
  return () => {
    qc.invalidateQueries({ queryKey: hkeys.hosted(id) });
    qc.invalidateQueries({ queryKey: hkeys.revisions(id) });
    qc.invalidateQueries({ queryKey: baseKeys.agent(id) });
    qc.invalidateQueries({ queryKey: baseKeys.agents });
  };
}

export const useValidateSpec = () =>
  useMutation({
    mutationFn: (spec: string) => api.post<ValidationReport>('/harness/validate', { spec }),
  });

export const useRegisterHosted = () => {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (spec: string) => api.post<RegisterHostedResult>('/harness/agents', { spec }),
    onSuccess: () => qc.invalidateQueries({ queryKey: baseKeys.agents }),
  });
};

export const useCreateRevision = (id: number) => {
  const invalidate = useInvalidateAgent(id);
  return useMutation({
    mutationFn: (body: { spec: string; note?: string }) =>
      api.post<Revision & { created: boolean }>(`/harness/agents/${id}/revisions`, body),
    onSuccess: invalidate,
  });
};

export type LifecycleOp = 'stage' | 'unstage' | 'promote' | 'rollback';
export interface LifecycleResult {
  status?: string;
  revision?: Revision;
  gateway_sync?: GatewaySyncResult;
  gateway_key_mint?: MintStatus;
}

export const useRevisionAction = (id: number) => {
  const invalidate = useInvalidateAgent(id);
  return useMutation({
    mutationFn: ({
      op,
      number,
      gate,
      providerAcks,
    }: {
      op: LifecycleOp;
      number: number;
      gate?: boolean;
      /** Providers whose data sharing is acknowledged along with the action (answers a 422 `ack_required`). */
      providerAcks?: string[];
    }) => {
      const acks = providerAcks?.length ? { provider_acks: providerAcks } : {};
      const body =
        op === 'promote' ? { gate: !!gate, ...acks } : providerAcks?.length ? acks : undefined;
      return api.post<LifecycleResult>(`/harness/agents/${id}/revisions/${number}/${op}`, body);
    },
    onSuccess: invalidate,
  });
};

export const useInvoke = (id: number) => {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: {
      input: string;
      session_id?: string;
      reference?: string;
      mode: 'live' | 'test';
      force_tier?: Tier;
      force_difficulty?: number;
      /** replace the revision's system prompt / skills for this run - always recorded as test traffic */
      system_prompt?: string;
      skills?: string[];
    }) => api.post<InvokeResult>(`/harness/agents/${id}/invoke`, body),
    onSuccess: () => qc.invalidateQueries({ queryKey: ['harness-runs', id] }),
  });
};

export const useConnectors = () =>
  useQuery({
    queryKey: hkeys.connectors,
    queryFn: () => api.get<Connector[]>('/harness/connectors'),
  });

export const useConnectorTools = (name: string | null) =>
  useQuery({
    queryKey: hkeys.connectorTools(name ?? ''),
    queryFn: () =>
      api.get<{ connector: string; tools: ConnectorTool[] }>(`/harness/connectors/${name}/tools`),
    enabled: name !== null,
    retry: false,
  });

export const useSaveConnector = () => {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ body, existing }: { body: ConnectorIn; existing: boolean }) =>
      existing
        ? api.put<Connector>(`/harness/connectors/${body.name}`, body)
        : api.post<Connector>('/harness/connectors', body),
    onSuccess: () => qc.invalidateQueries({ queryKey: hkeys.connectors }),
  });
};

export const useConnectorAction = () => {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async ({ name, op }: { name: string; op: 'enable' | 'disable' | 'delete' }) => {
      if (op === 'delete') await api.delete(`/harness/connectors/${name}`);
      else await api.post<Connector>(`/harness/connectors/${name}/${op}`);
    },
    onSuccess: () => qc.invalidateQueries({ queryKey: hkeys.connectors }),
  });
};

export const useOrgPolicy = () =>
  useQuery({ queryKey: hkeys.orgPolicy, queryFn: () => api.get<OrgPolicy>('/harness/org-policy') });

export const useCompliance = () =>
  useQuery({
    queryKey: hkeys.compliance,
    queryFn: () => api.get<ComplianceReport>('/harness/org-policy/compliance'),
  });

export const useSaveOrgPolicy = () => {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (policy: string) =>
      api.put<OrgPolicy & { compliance: ComplianceReport }>('/harness/org-policy', { policy }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: hkeys.orgPolicy });
      qc.invalidateQueries({ queryKey: hkeys.compliance });
      qc.invalidateQueries({ queryKey: ['harness-audit'] });
      qc.invalidateQueries({ queryKey: ['harness-handoff-destinations'] });
    },
  });
};

// ------------------------------------------------------------------ add-human-handoff-ledger
export type HandoffChannel = 'ticket' | 'email' | 'phone' | 'chat';

/** A human hand-off destination declared in the org baseline, with its outcome-reporting token's status. */
export interface HandoffDestination {
  id: string;
  channel: HandoffChannel;
  max_classification: string;
  unredacted: string[];
  delivery: string;
  description: string;
  customer_reply?: string | null;
  token: { token_prefix: string; rotated_at: string | null; rotated_by: string | null } | null;
}

export const useHandoffDestinations = () =>
  useQuery({
    queryKey: ['harness-handoff-destinations'],
    queryFn: () => api.get<HandoffDestination[]>('/harness/org-policy/destinations'),
  });

/** Issues or rotates a destination's outcome-reporting token. The raw token is in the answer, once. */
export const useRotateDestinationToken = () => {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: string) =>
      api.post<{ destination: string; token: string; token_prefix: string }>(
        `/harness/org-policy/destinations/${encodeURIComponent(id)}/rotate-token`,
        {},
      ),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['harness-handoff-destinations'] });
      qc.invalidateQueries({ queryKey: ['harness-audit'] });
    },
  });
};

export const useAudit = (targetType = '') =>
  useQuery({
    queryKey: hkeys.audit(targetType),
    queryFn: () =>
      api.get<AuditEvent[]>(
        // `action:<prefix>` filters by action (add-shared-control-plane: "agent.governance"); anything else
        // is a target type
        `/harness/audit${
          targetType.startsWith('action:')
            ? `?action=${targetType.slice('action:'.length)}`
            : targetType
              ? `?target_type=${targetType}`
              : ''
        }`,
      ),
  });

// ------------------------------------------------------------------ add-tiered-model-routing: sweeps and analyses
export interface SweepTargetIn {
  revision: number;
  suite: string;
  categories?: string[];
}

export const useTierSweeps = (id: number) =>
  useQuery({
    queryKey: hkeys.sweeps(id),
    queryFn: () => api.get<TierSweep[]>(`/harness/agents/${id}/tiering/sweeps`),
  });

const SWEEP_FINISHED: SweepStatus[] = ['done', 'stopped', 'error'];

/** One sweep, polled every second until it finishes. */
export const useTierSweep = (id: number, sid: number | null) =>
  useQuery({
    queryKey: hkeys.sweep(id, sid ?? -1),
    queryFn: () => api.get<TierSweep>(`/harness/agents/${id}/tiering/sweeps/${sid}`),
    enabled: sid !== null,
    refetchInterval: (query) =>
      query.state.data && SWEEP_FINISHED.includes(query.state.data.status) ? false : 1000,
  });

export const useTierAnalyses = (id: number) =>
  useQuery({
    queryKey: hkeys.analyses(id),
    queryFn: () => api.get<TierAnalysis[]>(`/harness/agents/${id}/tiering/analyses`),
  });

export const useEstimateSweep = (id: number) =>
  useMutation({
    mutationFn: (body: SweepTargetIn) =>
      api.post<SweepEstimate>(`/harness/agents/${id}/tiering/estimate`, body),
  });

export const useStartSweep = (id: number) => {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: SweepTargetIn & { confirm_budget_usd: number }) =>
      api.post<TierSweep>(`/harness/agents/${id}/tiering/sweeps`, body),
    onSuccess: () => qc.invalidateQueries({ queryKey: hkeys.sweeps(id) }),
  });
};

export const useAnalyseSweep = (id: number) => {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (sweepId: number) =>
      api.post<TierAnalysis>(`/harness/agents/${id}/tiering/analyses`, { sweep_id: sweepId }),
    onSuccess: () => qc.invalidateQueries({ queryKey: hkeys.analyses(id) }),
  });
};

export const useApplyAnalysis = (id: number) => {
  const invalidate = useInvalidateAgent(id);
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (analysisId: number) =>
      api.post<{ revision: Revision; created: boolean; analysis: TierAnalysis }>(
        `/harness/agents/${id}/tiering/analyses/${analysisId}/apply`,
      ),
    onSuccess: () => {
      invalidate();
      qc.invalidateQueries({ queryKey: hkeys.analyses(id) });
    },
  });
};

// ------------------------------------------------------------------ add-harness-task-catalog
/** How a signal value was obtained (design.md D15) - never the router's role. */
export type ProducerMethod =
  'classifier_head' | 'llm_classification' | 'llm_estimate' | 'heuristic' | 'default';

export interface Producer {
  method: ProducerMethod;
  step: 'classify' | 'complete' | 'fallback' | string;
  model?: string;
  head?: string;
  label?: string;
  tool?: string;
}

export interface SignalValue {
  value: string | null;
  confidence?: number | null;
  producer: Producer;
}

export interface NormalisedSignal {
  guards: Record<
    string,
    { triggered: boolean; confidence: number | null; producer: Producer | null }
  >;
  intent: SignalValue | null;
  domain: SignalValue | null;
  difficulty: {
    value: number | null;
    band?: string | null;
    confidence?: number | null;
    producer: Producer;
  } | null;
  discarded: {
    dimension: string;
    value: unknown;
    reason: string;
    confidence?: number | null;
    producer?: Producer | null;
  }[];
  unmapped: { head: string; label: string | null }[];
}

export interface RouteDecision {
  action: 'handoff' | 'short_circuit' | 'error';
  guard?: string;
  response?: string;
  reason?: string;
  intent?: string | null;
  domain?: string | null;
  band?: string | null;
  difficulty?: number | null;
  catalog_kind?: string;
  routed_kind?: string;
  target_agent?: string;
}

/** What a catalog-routed run records (`harness_run.routing_signal`). */
export interface RoutingRecord {
  signal: NormalisedSignal;
  shadow?: {
    classifier: string | null;
    signal?: NormalisedSignal;
    error?: string;
    skipped?: string;
  } | null;
  decision: RouteDecision;
  catalog: { name: string; version: number; hash: string };
  prompt_hash: string;
  classifier: string | null;
}

export interface CatalogVersion {
  name: string;
  version: number;
  hash: string;
  updated_by: string;
  updated_at: string | null;
  document?: Record<string, unknown>;
  document_yaml?: string;
}

export interface CatalogImpactEntry {
  agent_id: number;
  agent: string;
  revision: number;
  problems: string[];
}

export interface CatalogValidation {
  ok: boolean;
  errors: SpecIssue[];
  hash: string | null;
  impact: CatalogImpactEntry[];
}

export interface AgreementDimension {
  compared: number;
  agreed: number;
  not_covered: number;
  agreement: number | null;
  covered: boolean;
  confusion: Record<string, Record<string, number>>;
  methods?: Record<string, number>;
  shadow_methods?: Record<string, number>;
}

export interface AgreementReport {
  window: string;
  runs: number;
  classifier: string | null;
  shadow: string | null;
  dimensions: Record<string, AgreementDimension>;
  /** Whether the router's active revision runs a `shadow_classifier`; a router the improvement loop checks has none. */
  shadow_configured?: boolean;
}

export const useCatalog = (name = 'tasks') =>
  useQuery({
    queryKey: hkeys.catalog(name),
    queryFn: () => api.get<CatalogVersion>(`/harness/catalog/${name}`),
  });

export const useCatalogVersions = (name = 'tasks') =>
  useQuery({
    queryKey: hkeys.catalogVersions(name),
    queryFn: () => api.get<CatalogVersion[]>(`/harness/catalog/${name}/versions`),
  });

export const useValidateCatalog = (name = 'tasks') =>
  useMutation({
    mutationFn: (catalog: string) =>
      api.post<CatalogValidation>(`/harness/catalog/${name}/validate`, { catalog }),
  });

export const useSaveCatalog = (name = 'tasks') => {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ catalog, acceptImpact }: { catalog: string; acceptImpact?: boolean }) =>
      api.put<CatalogVersion & { created: boolean; impact: CatalogImpactEntry[] }>(
        `/harness/catalog/${name}`,
        { catalog, accept_impact: !!acceptImpact },
      ),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: hkeys.catalog(name) });
      qc.invalidateQueries({ queryKey: hkeys.catalogVersions(name) });
      qc.invalidateQueries({ queryKey: ['harness-audit'] });
    },
  });
};

export const useRoutingAgreement = (id: number, window = '7d') =>
  useQuery({
    queryKey: hkeys.agreement(id, window),
    queryFn: () =>
      api.get<AgreementReport>(`/harness/agents/${id}/routing/agreement?window=${window}`),
  });

/** The labelled-dataset export's download URL (JSONL), keeping only labels produced by `method` (and `model`). */
export const routingExportUrl = (id: number, window: string, method: string, model?: string) =>
  `/api/harness/agents/${id}/routing/export?window=${window}&method=${method}` +
  (model ? `&model=${encodeURIComponent(model)}` : '');

// ------------------------------------------------------------------ add-classification-aware-model-routing
export type DataClassification = 'public' | 'internal' | 'confidential' | 'restricted';

export interface ClassificationReasons {
  level: DataClassification;
  reasons: {
    source: 'agent' | 'caller' | 'policy' | 'parent';
    level: DataClassification;
    policy?: string;
  }[];
  ignored: { source: string; level: DataClassification; reason: string }[];
  /** The caller's label as sent, whether it raised the level, matched it or was ignored. */
  declared?: DataClassification;
}

// ------------------------------------------------------------------ add-classifier-improvement-loop
export interface UnmetCondition {
  condition: string;
  message: string;
  report_id?: number;
}

export interface ImprovementLoop {
  enabled: boolean;
  schedule_days?: number;
  audit_rate?: number;
  max_classification?: DataClassification;
  updated_by?: string;
  last_report_at?: string | null;
  /** Conditions that stop the loop from being enabled (empty when it may be). */
  unmet: UnmetCondition[];
  classifier?: string | null;
  /** The loop's labeller: one of the router's evaluators (when enabled, the one in use; otherwise the one that would
   * be chosen). */
  labeller?: string | null;
  /** The router's configured evaluators, among which the labeller is chosen. */
  evaluators?: string[];
  routing?: string | null;
  taxonomy_hash?: string | null;
  labeller_report_id?: number;
}

export interface LoopSettings {
  enabled: boolean;
  /** One of the router's evaluators; omitted: the first with a passing labeller report. */
  labeller?: string;
  schedule_days?: number;
  audit_rate?: number;
  max_classification?: DataClassification;
}

export interface LabellerReport {
  id: number;
  model: string;
  taxonomy_hash: string;
  gates: Record<string, { value: number | null; needed: number; met: boolean }>;
  passed: boolean;
  uploaded_by: string;
  created_at: string;
}

export interface ReviewItem {
  id: number;
  run_id: string;
  dimension: 'intent' | 'domain' | 'band';
  outcome: 'agreed_confident' | 'agreed_unsure' | 'disagreed';
  queue_reason: 'disagreed' | 'audit' | null;
  status: string;
  text: string | null;
  classifier: { value: string; confidence: number | null; confident: boolean };
  labeller: { value: string; confidence: number | null };
  catalog_version: number | null;
  final_value: string | null;
  destination: 'train' | 'gold' | null;
}

export interface ResolveBody {
  action: 'accept_classifier' | 'accept_labeller' | 'choose' | 'discard';
  value?: string;
  destination?: 'train' | 'gold';
}

export interface HealthFinding {
  type: 'low_agreement' | 'recall_drop' | 'calibration_gap' | 'uncovered';
  message: string;
  dimension?: string;
  cells: { intent: string | null; label: string | null; level: string | null }[];
}

export interface HealthReport {
  id: number;
  trigger: 'schedule' | 'manual';
  window_start: string | null;
  window_end: string;
  body: {
    runs: number;
    decided_share: Record<string, { turns: number; decided: number; share: number | null }>;
    queue: {
      open: number;
      resolved_in_window: number;
      classifier_right: number;
      labeller_right: number;
    };
    suggested_build: string | null;
  } & Record<string, unknown>;
  findings: HealthFinding[];
  created_at: string;
}

export interface ImprovementExport {
  cutoff: string;
  train: { csv: string; rows: number; by_origin: Record<string, number> };
  gold: { csv: string; rows: number; by_origin: Record<string, number> };
  excluded: Record<string, number>;
  catalog: { name: string; version: number };
  taxonomy_hash: string | null;
}

export type ReleaseStatus =
  'registered' | 'passed' | 'failed' | 'insufficient' | 'promoted' | 'superseded' | 'rolled_back';

export interface ReleaseGate {
  result: 'met' | 'missed' | 'insufficient';
  candidate?: number;
  current?: number;
  tolerance?: number;
  rows?: number;
  reason?: string;
}

/** What decides a release on evaluation: the router's reviewed gold turns, the attached llms frozen-gold reports, or
 * both. */
export type ReleaseBasis = 'fresh_gold' | 'frozen_gold' | 'both';

export interface ClassifierRelease {
  id: number;
  provider: string;
  candidate_provider: string;
  endpoint: string;
  version: string | null;
  training_cutoff: string;
  status: ReleaseStatus;
  gates: Record<string, ReleaseGate>;
  recommended: Record<string, number>;
  catalog_version: number | null;
  has_frozen_gold: boolean;
  has_frozen_baseline: boolean;
  basis: ReleaseBasis | null;
  created_by: string;
  promoted_by: string | null;
  affected_routers?: string[];
}

export const ikeys = {
  loop: (id: number) => ['improvement-loop', id] as const,
  queue: (id: number) => ['improvement-queue', id] as const,
  reports: (id: number) => ['improvement-reports', id] as const,
  releases: (id: number) => ['classifier-releases', id] as const,
  labellerReports: ['labeller-reports'] as const,
};

export const useImprovementLoop = (id: number) =>
  useQuery({
    queryKey: ikeys.loop(id),
    queryFn: () => api.get<ImprovementLoop>(`/harness/agents/${id}/improvement`),
  });

export const useSetImprovementLoop = (id: number) => {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: LoopSettings) =>
      api.put<ImprovementLoop>(`/harness/agents/${id}/improvement`, body),
    onSuccess: () => qc.invalidateQueries({ queryKey: ikeys.loop(id) }),
  });
};

export const useLabellerReports = () =>
  useQuery({
    queryKey: ikeys.labellerReports,
    queryFn: () => api.get<LabellerReport[]>(`/harness/improvement/labeller-reports`),
  });

export const useUploadLabellerReport = () => {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: { report: unknown; model?: string }) =>
      api.post<LabellerReport>(`/harness/improvement/labeller-reports`, body),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ikeys.labellerReports });
      qc.invalidateQueries({ queryKey: ['improvement-loop'] });
    },
  });
};

export const useReviewQueue = (id: number) =>
  useQuery({
    queryKey: ikeys.queue(id),
    queryFn: () => api.get<ReviewItem[]>(`/harness/agents/${id}/improvement/queue`),
  });

export const useResolveItem = (id: number) => {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ itemId, ...body }: ResolveBody & { itemId: number }) =>
      api.post<ReviewItem>(`/harness/agents/${id}/improvement/queue/${itemId}`, body),
    onSuccess: () => qc.invalidateQueries({ queryKey: ikeys.queue(id) }),
  });
};

export const useHealthReports = (id: number) =>
  useQuery({
    queryKey: ikeys.reports(id),
    queryFn: () => api.get<HealthReport[]>(`/harness/agents/${id}/improvement/reports`),
  });

export const useRunHealthReport = (id: number) => {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () => api.post<HealthReport>(`/harness/agents/${id}/improvement/reports`, {}),
    onSuccess: () => qc.invalidateQueries({ queryKey: ikeys.reports(id) }),
  });
};

export const useImprovementExport = (id: number) =>
  useMutation({
    mutationFn: () => api.get<ImprovementExport>(`/harness/agents/${id}/improvement/export`),
  });

export const useReleases = (id: number) =>
  useQuery({
    queryKey: ikeys.releases(id),
    queryFn: () => api.get<ClassifierRelease[]>(`/harness/agents/${id}/releases`),
  });

function useReleaseMutation<T, R>(id: number, fn: (body: T) => Promise<R>) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: fn,
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ikeys.releases(id) });
      qc.invalidateQueries({ queryKey: ['harness-catalog'] });
      qc.invalidateQueries({ queryKey: ['harness-audit'] });
    },
  });
}

export const useRegisterRelease = (id: number) =>
  useReleaseMutation(id, (body: { candidate_provider: string; training_cutoff: string }) =>
    api.post<ClassifierRelease>(`/harness/agents/${id}/releases`, body),
  );

export const useEvaluateRelease = (id: number) =>
  useReleaseMutation(id, ({ releaseId, basis }: { releaseId: number; basis: ReleaseBasis }) =>
    api.post<ClassifierRelease>(`/harness/agents/${id}/releases/${releaseId}/evaluate`, { basis }),
  );

/** Attach the llms `route_eval` reports a frozen-gold evaluation compares (the current classifier's is optional once a
 * promoted release holds one). */
export const useAttachFrozenGold = (id: number) =>
  useReleaseMutation(
    id,
    ({
      releaseId,
      frozen_gold,
      baseline_frozen_gold,
    }: {
      releaseId: number;
      frozen_gold: unknown;
      baseline_frozen_gold?: unknown;
    }) =>
      api.put<ClassifierRelease>(`/harness/agents/${id}/releases/${releaseId}/frozen-gold`, {
        frozen_gold,
        baseline_frozen_gold,
      }),
  );

export const usePromoteRelease = (id: number) =>
  useReleaseMutation(
    id,
    ({ releaseId, thresholds }: { releaseId: number; thresholds: Record<string, number> }) =>
      api.post<ClassifierRelease & { routers: string[] }>(
        `/harness/agents/${id}/releases/${releaseId}/promote`,
        { thresholds },
      ),
  );

export const useRollbackRelease = (id: number) =>
  useReleaseMutation(id, () => api.post<unknown>(`/harness/agents/${id}/releases/rollback`, {}));

// ---------------------------------------------------------------- suite batches
// Test suites replayed through a hosted agent, one suite after another and one case at a time
// (`/harness/agents/{id}/batches`, backend `app/harness/suite_batch.py`).
export type BatchStatus = 'pending' | 'running' | 'done' | 'cancelled' | 'error' | 'interrupted';
export const BATCH_ACTIVE: BatchStatus[] = ['pending', 'running'];

export interface BatchSummary {
  run: number;
  passed: number;
  failed: number;
  unscored: number;
  errors: number;
  accuracy: number | null;
}

export interface BatchSuite extends BatchSummary {
  suite_id: number;
  name: string;
  cases: number;
}

export interface BatchCase {
  id: number;
  suite_id: number | null;
  case_id: number | null;
  title: string;
  category: string;
  run_id: string | null;
  turn_id: number | null;
  status: string;
  result: 'passed' | 'failed' | 'unscored';
  score: number | null;
  outcome: string | null;
  latency_ms: number | null;
  error: string | null;
}

export interface SuiteBatch {
  id: number;
  agent_id: number;
  mode: 'live' | 'test';
  format_prompts: boolean;
  status: BatchStatus;
  error: string | null;
  total: number;
  completed: number;
  current_suite_id: number | null;
  cancel_requested: boolean;
  suites: BatchSuite[];
  summary: BatchSummary;
  created_by: string;
  created_at: string;
  finished_at: string | null;
  cases?: BatchCase[];
}

export interface BatchIn {
  suite_ids: number[];
  mode: 'live' | 'test';
  format_prompts: boolean;
}

const bkeys = {
  list: (id: number) => ['harness', 'agent', id, 'batches'] as const,
  one: (id: number, bid: number) => ['harness', 'agent', id, 'batches', bid] as const,
};

/** The agent's recent batches, polled every two seconds while one is under way. */
export const useSuiteBatches = (id: number) =>
  useQuery({
    queryKey: bkeys.list(id),
    queryFn: () => api.get<SuiteBatch[]>(`/harness/agents/${id}/batches`),
    refetchInterval: (query) =>
      query.state.data?.some((b) => BATCH_ACTIVE.includes(b.status)) ? 2000 : false,
  });

/** One batch with its cases, polled every second until it finishes. */
export const useSuiteBatch = (id: number, bid: number | null) =>
  useQuery({
    queryKey: bkeys.one(id, bid ?? -1),
    queryFn: () => api.get<SuiteBatch>(`/harness/agents/${id}/batches/${bid}`),
    enabled: bid !== null,
    refetchInterval: (query) =>
      query.state.data && !BATCH_ACTIVE.includes(query.state.data.status) ? false : 1000,
  });

export const useStartBatch = (id: number) => {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: BatchIn) => api.post<SuiteBatch>(`/harness/agents/${id}/batches`, body),
    onSuccess: () => qc.invalidateQueries({ queryKey: bkeys.list(id) }),
  });
};

export const useCancelBatch = (id: number) => {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (bid: number) =>
      api.post<SuiteBatch>(`/harness/agents/${id}/batches/${bid}/cancel`, {}),
    onSuccess: () => qc.invalidateQueries({ queryKey: bkeys.list(id) }),
  });
};

// ------------------------------------------------------------------ add-external-agent-policy-specs
/** What checking an external agent's governance spec returns: every problem, and its audit-only policies. */
export interface GovernanceSpecReport {
  ok: boolean;
  errors: SpecIssue[];
  audit_only_policies: string[];
}

export const useValidateGovernanceSpec = (id: number) =>
  useMutation({
    mutationFn: (spec: string) =>
      api.post<GovernanceSpecReport>(`/harness/agents/${id}/governance-spec/validate`, { spec }),
  });

export interface TestRunResult {
  status: 'ok' | 'timeout' | 'error';
  revision: 'live' | 'staged';
  governance_revision: number | null;
  /** add-external-test-run-ledger: the recorded run, opened at `?tab=runs&run=<id>` */
  run_id: string;
  /** `live` for a live-revision run with no prompt or skills override: its turn is an ordinary live turn */
  traffic?: 'live' | 'test';
  turn_ids: number[];
  returncode?: number;
  stderr?: string;
}

/** The Test console of an external agent: spawns its script under a platform-issued grant (live or staged). */
export const useTestRun = (id: number) => {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: {
      input: string;
      revision: 'live' | 'staged';
      system_prompt?: string | null;
      skills?: string[];
    }) => api.post<TestRunResult>(`/agents/${id}/test-runs`, body),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ['agent-decisions', id] });
      qc.invalidateQueries({ queryKey: ['external-test-runs', id] });
    },
  });
};

/** The control-plane decisions of one turn (its model, tool and route calls). */
export const useTurnDecisions = (id: number, turnExternalId: string | null) =>
  useQuery({
    queryKey: ['agent-decisions', id, 'turn', turnExternalId ?? ''] as const,
    queryFn: () =>
      api.get<ControlDecisionRow[]>(
        `/agents/${id}/control/decisions?turn_id=${encodeURIComponent(turnExternalId ?? '')}`,
      ),
    enabled: !!turnExternalId,
  });

// ------------------------------------------------------------------ add-external-test-run-ledger
export type ExternalTestRunStatus =
  'running' | 'ok' | 'error' | 'timeout' | 'spawn_failed' | 'abandoned';

export interface TestRunUsage {
  llm_calls: number;
  tool_calls: number;
  tokens: number;
}

/** One Test console run of an external agent, with a summary over its turns (the Runs list). */
export interface ExternalTestRun {
  id: string;
  agent_id: number;
  actor: string;
  requested_revision: 'live' | 'staged';
  traffic: 'live' | 'test';
  governance_revision: number | null;
  input: string;
  system_prompt: string | null;
  skills: string[];
  status: ExternalTestRunStatus;
  returncode: number | null;
  started_at: string | null;
  ended_at: string | null;
  has_stderr: boolean;
  turns: number;
  usage: TestRunUsage;
  /** control-plane decision counts by outcome (allow, redact, deny, …) */
  decisions: Record<string, number>;
  /** the agent's own turns, the agents it routed to, and hand-offs to a person - as a hosted run's row */
  turn_ids?: number[];
  routed_to?: string[];
  handoffs_to_person?: HandoffBrief[];
  /** a run another agent started that routed to this one: that agent and its run (this row is this agent's part) */
  routed_from?: { agent_id: number; agent_name: string | null; id: string; status: string } | null;
}

/** One turn of a run: the agent's own, or a router's hand-off child's. */
export interface ExternalTestRunTurn {
  turn_id: number;
  external_id: string;
  agent_id: number;
  agent_name: string | null;
  role: 'own' | 'handoff';
  status: string;
  input: string;
  output: string;
  error: string | null;
  traffic: string;
  governance_revision: number | null;
  governance_detail: TurnGovernanceDetail | null;
  trace_id: string | null;
  usage: TestRunUsage;
  decisions: ControlDecisionRow[];
}

export interface ExternalTestRunDetail extends Omit<
  ExternalTestRun,
  'turns' | 'usage' | 'decisions' | 'has_stderr'
> {
  stderr: string | null;
  turns: ExternalTestRunTurn[];
  /** how the router routed the run (its `route` decision), as a hosted run's `routing_signal` */
  routing_signal?: RoutingRecord | null;
  handoffs_to_person?: HandoffBrief[];
}

export const useExternalTestRuns = (agentId: number, status?: string, traffic?: string) =>
  useQuery({
    queryKey: ['external-test-runs', agentId, status ?? '', traffic ?? ''] as const,
    queryFn: () =>
      api.get<ExternalTestRun[]>(
        `/agents/${agentId}/test-runs?limit=50${status ? `&status=${encodeURIComponent(status)}` : ''}${
          traffic ? `&traffic=${encodeURIComponent(traffic)}` : ''
        }`,
      ),
  });

export const useExternalTestRun = (agentId: number, runId: string | null) =>
  useQuery({
    queryKey: ['external-test-run', agentId, runId ?? ''] as const,
    queryFn: () => api.get<ExternalTestRunDetail>(`/agents/${agentId}/test-runs/${runId}`),
    enabled: runId !== null,
  });

/** How the control plane governed one external turn - the external counterpart of a hosted turn's run: its revision
 * and traffic, the Test console run it belongs to (if any), its usage and every decision. */
export interface ExternalTurnControl {
  turn_id: number;
  traffic: 'live' | 'test';
  governance_revision: number | null;
  test_run_id: string | null;
  usage: TestRunUsage & { cost: number | null };
  decision_counts: Record<string, number>;
  decisions: ControlDecisionRow[];
}

export const useTurnControl = (agentId: number, turnId: number, enabled: boolean) =>
  useQuery({
    queryKey: ['turn-control', agentId, turnId] as const,
    queryFn: () => api.get<ExternalTurnControl>(`/agents/${agentId}/turns/${turnId}/control`),
    enabled,
    retry: false,
  });
