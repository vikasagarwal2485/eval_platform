import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { api, getPaginated } from './client';
import type {
  AgentHandoffRow,
  CaseIn,
  CaseOut,
  AttentionItem,
  AvailableModel,
  Agent,
  ControlDecisionRow,
  AgentCatalogFlavor,
  AgentCreate,
  AgentSettingsUpdate,
  AgentSummary,
  AgentTurn,
  AgentTurnDetail,
  Compare,
  ConnectionTest,
  Health,
  JudgeMode,
  ModelInfo,
  PlaygroundCredentialsResult,
  PlaygroundSpawnResult,
  Provider,
  ProviderCreate,
  ProviderModel,
  ResultsResponse,
  Run,
  RunCreate,
  RubricCriterion,
  Skill,
  Suite,
  SuiteDetail,
  Summary,
  TempoTrace,
  Weights,
} from './types';

export const ACTIVE_STATUSES = ['queued', 'running'];

/** The limit passed by every call site that wants "effectively everything" (pickers: hand-off
 * agent selection, suite/skill multi-select, etc.) now that `/runs`/`/agents`/`/skills`/`/suites`
 * default to a 50-row page (add-uplift-frontend-ux) - a generous ceiling, not a cap any real
 * picker use case should ever actually hit. */
const UNPAGINATED_LIMIT = 1000;

export const keys = {
  health: ['health'] as const,
  models: ['models'] as const,
  suites: ['suites'] as const,
  // Nested under the same 'suites' prefix (not a sibling top-level key) so the existing
  // `invalidateQueries({ queryKey: keys.suites })` after a create/update/delete also invalidates
  // this paginated variant via react-query's default prefix matching - found live: a separate
  // top-level key silently never refetched the list view after a mutation.
  suitesPage: (limit: number, offset: number) => ['suites', 'page', limit, offset] as const,
  suite: (id: number) => ['suite', id] as const,
  skills: ['skills'] as const,
  skillsPage: (limit: number, offset: number) => ['skills', 'page', limit, offset] as const,
  providers: ['providers'] as const,
  agents: ['agents'] as const,
  agentsPage: (limit: number, offset: number) => ['agents', 'page', limit, offset] as const,
  agent: (id: number) => ['agent', id] as const,
  agentTurns: (id: number, sessionId?: string | null, status?: string | null) =>
    ['agent-turns', id, sessionId ?? '', status ?? ''] as const,
  agentTurn: (agentId: number, turnId: number) => ['agent-turn', agentId, turnId] as const,
  agentSummary: (id: number, window: string) => ['agent-summary', id, window] as const,
  agentAttention: (id: number, window: string) => ['agent-attention', id, window] as const,
  agentCatalog: ['agent-catalog'] as const,
  runs: ['runs'] as const,
  runsPage: (limit: number, offset: number) => ['runs', 'page', limit, offset] as const,
  run: (id: number) => ['run', id] as const,
  summary: (id: number, w?: string, cold?: boolean, attempt?: number | null) =>
    ['summary', id, w ?? '', !!cold, attempt ?? null] as const,
  results: (id: number, attempt?: number | null) => ['results', id, attempt ?? null] as const,
  compare: (a: number, b: number) => ['compare', a, b] as const,
  trace: (traceId: string) => ['trace', traceId] as const,
};

export function weightsParam(w?: Weights | null): string | undefined {
  return w
    ? Object.entries(w)
        .map(([k, v]) => `${k}:${v}`)
        .join(',')
    : undefined;
}

export const useHealth = () =>
  useQuery({
    queryKey: keys.health,
    queryFn: () => api.get<Health>('/health'),
    refetchInterval: 15_000,
  });

export const useModels = () =>
  useQuery({ queryKey: keys.models, queryFn: () => api.get<ModelInfo[]>('/models') });

export function useRefreshModels() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () => api.get<ModelInfo[]>('/models?refresh=1'),
    onSuccess: (models) => {
      qc.setQueryData(keys.models, models);
      qc.invalidateQueries({ queryKey: keys.health });
    },
  });
}

export const useSuites = () =>
  useQuery({
    queryKey: keys.suites,
    queryFn: () => api.get<Suite[]>(`/suites?limit=${UNPAGINATED_LIMIT}`),
  });

/** The Suites *list view*'s own paginated page, distinct from `useSuites()` above - every picker
 * (`SuitePicker`, `SaveToSuite`) needs the full list to choose from, so it keeps using
 * `useSuites()`; only the dedicated list view paginates (spec `frontend-design-system`). */
export const useSuitesPage = ({ limit, offset }: { limit: number; offset: number }) =>
  useQuery({
    queryKey: keys.suitesPage(limit, offset),
    queryFn: () => getPaginated<Suite>('/suites', { limit, offset }),
    placeholderData: (prev) => prev,
  });

export const useSuite = (id: number | null) =>
  useQuery({
    queryKey: keys.suite(id ?? -1),
    queryFn: () => api.get<SuiteDetail>(`/suites/${id}`),
    enabled: id !== null,
  });

export const useRuns = () =>
  useQuery({
    queryKey: keys.runs,
    queryFn: () => api.get<Run[]>(`/runs?limit=${UNPAGINATED_LIMIT}`),
    refetchInterval: (q) =>
      q.state.data?.some((r) => ACTIVE_STATUSES.includes(r.status)) ? 3000 : false,
  });

/** The History page's own paginated page (spec `frontend-design-system`) - `useRuns()` above is
 * `/runs`'s only other consumer, and it genuinely wants everything (to compute "is anything
 * active" for its own polling), so it keeps its high explicit limit rather than paginating too. */
export const useRunsPage = ({ limit, offset }: { limit: number; offset: number }) =>
  useQuery({
    queryKey: keys.runsPage(limit, offset),
    queryFn: () => getPaginated<Run>('/runs', { limit, offset }),
    placeholderData: (prev) => prev,
    refetchInterval: (q) =>
      q.state.data?.items.some((r) => ACTIVE_STATUSES.includes(r.status)) ? 3000 : false,
  });

/** Polls while the run is active: the DB is the source of truth, SSE only adds immediacy. */
export const useRun = (id: number) =>
  useQuery({
    queryKey: keys.run(id),
    queryFn: () => api.get<Run>(`/runs/${id}`),
    refetchInterval: (q) => {
      const r = q.state.data;
      return r && (ACTIVE_STATUSES.includes(r.status) || r.busy) ? 2500 : false;
    },
  });

export const useSummary = (
  id: number,
  opts: {
    weights?: Weights | null;
    includeCold?: boolean;
    attempt?: number | null;
    enabled?: boolean;
  } = {},
) => {
  const w = weightsParam(opts.weights);
  return useQuery({
    queryKey: keys.summary(id, w, opts.includeCold, opts.attempt),
    queryFn: () => {
      const p = new URLSearchParams();
      if (w) p.set('weights', w);
      if (opts.includeCold) p.set('include_cold', 'true');
      if (opts.attempt) p.set('attempt', String(opts.attempt));
      const qs = p.toString();
      return api.get<Summary>(`/runs/${id}/summary${qs ? `?${qs}` : ''}`);
    },
    enabled: opts.enabled ?? true,
    placeholderData: (prev) => prev, // keep the table on screen while weights change
  });
};

export const useResults = (id: number, attempt?: number | null, enabled = true) =>
  useQuery({
    queryKey: keys.results(id, attempt),
    queryFn: () =>
      api.get<ResultsResponse>(`/runs/${id}/results${attempt ? `?attempt=${attempt}` : ''}`),
    enabled,
  });

export const useCompare = (a: number | null, b: number | null) =>
  useQuery({
    queryKey: keys.compare(a ?? -1, b ?? -1),
    queryFn: () => api.get<Compare>(`/runs/compare?a=${a}&b=${b}`),
    enabled: a !== null && b !== null,
  });

// ---------------------------------------------------------------- mutations
export function useCreateRun() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: RunCreate) => api.post<Run>('/runs', body),
    onSuccess: () => qc.invalidateQueries({ queryKey: keys.runs }),
  });
}

export function useRunActions(id: number) {
  const qc = useQueryClient();
  const refresh = () => {
    qc.invalidateQueries({ queryKey: keys.run(id) });
    qc.invalidateQueries({ queryKey: keys.runs });
  };
  return {
    cancel: useMutation({ mutationFn: () => api.post(`/runs/${id}/cancel`), onSuccess: refresh }),
    rescore: useMutation({
      mutationFn: (b: {
        judge_model: string | null;
        judge_mode?: JudgeMode;
        judge_reasoning?: boolean;
        judge_skill_adherence?: boolean;
      }) => api.post(`/runs/${id}/rescore`, b),
      onSuccess: refresh,
    }),
  };
}

export function useRunMutations() {
  const qc = useQueryClient();
  const refresh = () => qc.invalidateQueries({ queryKey: keys.runs });
  return {
    rerun: useMutation({
      mutationFn: (id: number) => api.post<Run>(`/runs/${id}/rerun`),
      onSuccess: refresh,
    }),
    remove: useMutation({
      mutationFn: (id: number) => api.delete(`/runs/${id}`),
      onSuccess: refresh,
    }),
  };
}

export function useSuiteMutations() {
  const qc = useQueryClient();
  const refresh = (id?: number) => {
    qc.invalidateQueries({ queryKey: keys.suites });
    if (id) qc.invalidateQueries({ queryKey: keys.suite(id) });
  };
  return {
    create: useMutation({
      mutationFn: (b: { name: string; description?: string; cases?: CaseIn[] }) =>
        api.post<SuiteDetail>('/suites', b),
      onSuccess: () => refresh(),
    }),
    update: useMutation({
      mutationFn: ({ id, ...b }: { id: number; name?: string; description?: string }) =>
        api.patch<SuiteDetail>(`/suites/${id}`, b),
      onSuccess: (s) => refresh(s.id),
    }),
    remove: useMutation({
      mutationFn: (id: number) => api.delete(`/suites/${id}`),
      onSuccess: () => refresh(),
    }),
    duplicate: useMutation({
      mutationFn: (id: number) => api.post<SuiteDetail>(`/suites/${id}/duplicate`),
      onSuccess: () => refresh(),
    }),
    addCase: useMutation({
      mutationFn: ({ suiteId, c }: { suiteId: number; c: CaseIn }) =>
        api.post<CaseOut>(`/suites/${suiteId}/cases`, c),
      onSuccess: (_r, v) => refresh(v.suiteId),
    }),
    updateCase: useMutation({
      mutationFn: ({ id, c }: { id: number; c: CaseIn; suiteId: number }) =>
        api.put<CaseOut>(`/cases/${id}`, c),
      onSuccess: (_r, v) => refresh(v.suiteId),
    }),
    deleteCase: useMutation({
      mutationFn: ({ id }: { id: number; suiteId: number }) => api.delete(`/cases/${id}`),
      onSuccess: (_r, v) => refresh(v.suiteId),
    }),
    importSuite: useMutation({
      mutationFn: (b: { content: string; name?: string }) =>
        api.post<SuiteDetail>('/suites/import', b),
      onSuccess: () => refresh(),
    }),
    saveAdhoc: useMutation({
      mutationFn: (b: { case: CaseIn; suite_id?: number; new_suite_name?: string }) =>
        api.post<CaseOut>('/suites/save-adhoc', b),
      onSuccess: () => refresh(),
    }),
  };
}

// ---------------------------------------------------------------- skills (add-run-skills)
export const useSkills = () =>
  useQuery({
    queryKey: keys.skills,
    queryFn: () => api.get<Skill[]>(`/skills?limit=${UNPAGINATED_LIMIT}`),
  });

/** The Skills list view's own paginated page - every picker (`RunSetupPage`, the Test consoles)
 * needs the full list to choose from, so it keeps using `useSkills()` above; only the dedicated
 * list view paginates (spec `frontend-design-system`). */
export const useSkillsPage = ({ limit, offset }: { limit: number; offset: number }) =>
  useQuery({
    queryKey: keys.skillsPage(limit, offset),
    queryFn: () => getPaginated<Skill>('/skills', { limit, offset }),
    placeholderData: (prev) => prev,
  });

export function useSkillMutations() {
  const qc = useQueryClient();
  const refresh = () => qc.invalidateQueries({ queryKey: keys.skills });
  return {
    create: useMutation({
      mutationFn: (b: { name: string; description?: string; instructions: string }) =>
        api.post<Skill>('/skills', b),
      onSuccess: refresh,
    }),
    update: useMutation({
      mutationFn: ({
        id,
        ...b
      }: {
        id: number;
        name?: string;
        description?: string;
        instructions?: string;
      }) => api.patch<Skill>(`/skills/${id}`, b),
      onSuccess: refresh,
    }),
    remove: useMutation({
      mutationFn: (id: number) => api.delete(`/skills/${id}`),
      onSuccess: refresh,
    }),
    importSkill: useMutation({
      mutationFn: (b: { content: string; filename?: string; content_type?: string }) =>
        api.post<Skill>('/skills/import', b),
      onSuccess: refresh,
    }),
  };
}

// ---------------------------------------------------------------- providers (enterprise models)
export const useProviders = () =>
  useQuery({ queryKey: keys.providers, queryFn: () => api.get<Provider[]>('/providers') });

/** Anything that changes providers or their models also changes what Run setup can offer. */
function useProviderRefresh() {
  const qc = useQueryClient();
  return () => {
    qc.invalidateQueries({ queryKey: keys.providers });
    qc.invalidateQueries({ queryKey: keys.models });
    qc.invalidateQueries({ queryKey: keys.health });
  };
}

export function useProviderMutations() {
  const refresh = useProviderRefresh();
  return {
    create: useMutation({
      mutationFn: (b: ProviderCreate) => api.post<Provider>('/providers', b),
      onSuccess: refresh,
    }),
    update: useMutation({
      mutationFn: ({
        id,
        ...b
      }: {
        id: number;
        key_env?: string;
        base_url?: string;
        api_version?: string;
      }) => api.patch<Provider>(`/providers/${id}`, b),
      onSuccess: refresh,
    }),
    remove: useMutation({
      mutationFn: (id: number) => api.delete(`/providers/${id}`),
      onSuccess: refresh,
    }),
    addModel: useMutation({
      mutationFn: ({
        providerId,
        ...b
      }: {
        providerId: number;
        model_id: string;
        display_name?: string;
        reasoning?: boolean;
        reasoning_effort?: string | null;
        classification?: boolean;
        enabled?: boolean;
      }) => api.post<ProviderModel>(`/providers/${providerId}/models`, b),
      onSuccess: refresh,
    }),
    updateModel: useMutation({
      mutationFn: ({
        providerId,
        modelId,
        ...b
      }: {
        providerId: number;
        modelId: number;
        enabled?: boolean;
        reasoning?: boolean;
        reasoning_effort?: string | null;
        classification?: boolean;
        display_name?: string;
      }) => api.patch<ProviderModel>(`/providers/${providerId}/models/${modelId}`, b),
      onSuccess: refresh,
    }),
    removeModel: useMutation({
      mutationFn: ({ providerId, modelId }: { providerId: number; modelId: number }) =>
        api.delete(`/providers/${providerId}/models/${modelId}`),
      onSuccess: refresh,
    }),
    test: useMutation({
      mutationFn: (id: number) => api.post<ConnectionTest>(`/providers/${id}/test`),
    }),
    fetchModels: useMutation({
      mutationFn: (id: number) =>
        api.get<{ models: AvailableModel[] }>(`/providers/${id}/available-models`),
    }),
  };
}

// ---------------------------------------------------------------- agents (live evaluation)
export const useAgents = () =>
  useQuery({
    queryKey: keys.agents,
    queryFn: () => api.get<Agent[]>(`/agents?limit=${UNPAGINATED_LIMIT}`),
    refetchInterval: 15_000, // rolling status/quality figures drift slowly; no SSE on the list page
  });

/** The Agents list view's own paginated page - the hand-off-agent picker (`AgentsPage`'s
 * registration form, `AgentSettingsPanel`) needs the full list to choose from, so it keeps using
 * `useAgents()` above; only the dedicated list view paginates (spec `frontend-design-system`). */
export const useAgentsPage = ({ limit, offset }: { limit: number; offset: number }) =>
  useQuery({
    queryKey: keys.agentsPage(limit, offset),
    queryFn: () => getPaginated<Agent>('/agents', { limit, offset }),
    placeholderData: (prev) => prev,
    refetchInterval: 15_000,
  });

export const useAgent = (id: number) =>
  useQuery({ queryKey: keys.agent(id), queryFn: () => api.get<Agent>(`/agents/${id}`) });

/** add-shared-control-plane: an agent's control-plane decisions, newest first. */
export const useAgentDecisions = (
  id: number,
  filters: { decision?: string; classification?: string; kind?: ControlDecisionRow['kind'] } = {},
) =>
  useQuery({
    queryKey: [
      'agent-decisions',
      id,
      filters.decision ?? '',
      filters.classification ?? '',
      filters.kind ?? '',
    ] as const,
    queryFn: () => {
      const p = new URLSearchParams({ limit: '100' });
      if (filters.kind) p.set('kind', filters.kind);
      if (filters.decision) p.set('decision', filters.decision);
      if (filters.classification) p.set('classification', filters.classification);
      return api.get<ControlDecisionRow[]>(`/agents/${id}/control/decisions?${p.toString()}`);
    },
    refetchInterval: 15_000,
  });

export const useAgentTurns = (
  id: number,
  sessionId?: string | null,
  status?: string | null,
  traffic: 'live' | 'test' = 'live',
) =>
  useQuery({
    queryKey:
      traffic === 'test'
        ? [...keys.agentTurns(id, sessionId, status), 'test']
        : keys.agentTurns(id, sessionId, status),
    queryFn: () => {
      const p = new URLSearchParams();
      if (sessionId) p.set('session_id', sessionId);
      if (status) p.set('status', status);
      // add-external-agent-policy-specs: Test console turns are listed only when asked for
      if (traffic === 'test') p.set('traffic', 'test');
      const qs = p.toString();
      return api.get<AgentTurn[]>(`/agents/${id}/turns${qs ? `?${qs}` : ''}`);
    },
  });

export const useAgentTurn = (agentId: number, turnId: number | null) =>
  useQuery({
    queryKey: keys.agentTurn(agentId, turnId ?? -1),
    queryFn: () => api.get<AgentTurnDetail>(`/agents/${agentId}/turns/${turnId}`),
    enabled: turnId !== null,
  });

/** add-human-handoff-ledger: the hand-offs an agent raised, waiting for a person first */
export const useAgentHandoffs = (id: number) =>
  useQuery({
    queryKey: ['agent-handoffs', id] as const,
    queryFn: () => api.get<AgentHandoffRow[]>(`/agents/${id}/handoffs`),
    refetchInterval: 15_000,
  });

export const useAgentSummary = (id: number, window = '24h', tier?: string) =>
  useQuery({
    // add-tiered-model-routing: `tier` narrows a hosted agent's figures to turns that used that model tier.
    queryKey: tier ? [...keys.agentSummary(id, window), tier] : keys.agentSummary(id, window),
    queryFn: () =>
      api.get<AgentSummary>(`/agents/${id}/summary?window=${window}${tier ? `&tier=${tier}` : ''}`),
    refetchInterval: 15_000,
  });

export const useAgentAttention = (id: number, window = '24h') =>
  useQuery({
    queryKey: keys.agentAttention(id, window),
    queryFn: () => api.get<AttentionItem[]>(`/agents/${id}/attention?window=${window}`),
  });

function useAgentRefresh(id?: number) {
  const qc = useQueryClient();
  return () => {
    qc.invalidateQueries({ queryKey: keys.agents });
    if (id !== undefined) {
      qc.invalidateQueries({ queryKey: keys.agent(id) });
      qc.invalidateQueries({ queryKey: ['agent-turns', id] });
      qc.invalidateQueries({ queryKey: ['agent-summary', id] });
      qc.invalidateQueries({ queryKey: ['agent-attention', id] });
    }
  };
}

export function useCreateAgent() {
  const refresh = useAgentRefresh();
  return useMutation({
    mutationFn: (b: AgentCreate) => api.post<Agent>('/agents', b),
    onSuccess: refresh,
  });
}

export function useAgentMutations(id: number) {
  const refresh = useAgentRefresh(id);
  return {
    update: useMutation({
      mutationFn: (b: AgentSettingsUpdate) => api.patch<Agent>(`/agents/${id}`, b),
      onSuccess: refresh,
    }),
    pause: useMutation({
      mutationFn: () => api.post<Agent>(`/agents/${id}/pause`),
      onSuccess: refresh,
    }),
    resume: useMutation({
      mutationFn: () => api.post<Agent>(`/agents/${id}/resume`),
      onSuccess: refresh,
    }),
    rotateToken: useMutation({
      mutationFn: () => api.post<Agent>(`/agents/${id}/rotate-token`),
      onSuccess: refresh,
    }),
    remove: useMutation({
      mutationFn: () => api.delete(`/agents/${id}`),
      onSuccess: refresh,
    }),
  };
}

// ---------------------------------------------------------------- add-agent-playground
export const useAgentCatalog = () =>
  useQuery({
    queryKey: keys.agentCatalog,
    queryFn: () => api.get<AgentCatalogFlavor[]>('/agents/catalog'),
    staleTime: Infinity, // static, repo-shipped reference data - never changes while the app is open
  });

export function usePlaygroundMutations(id: number) {
  const refresh = useAgentRefresh(id);
  return {
    enable: useMutation({
      mutationFn: (flavor: string) =>
        api.post<PlaygroundCredentialsResult>(`/agents/${id}/playground/enable`, { flavor }),
      onSuccess: refresh,
    }),
    disable: useMutation({
      mutationFn: () => api.post<Agent>(`/agents/${id}/playground/disable`),
      onSuccess: refresh,
    }),
    rotate: useMutation({
      mutationFn: () => api.post<PlaygroundCredentialsResult>(`/agents/${id}/playground/rotate`),
      onSuccess: refresh,
    }),
    spawn: useMutation({
      mutationFn: (body: { system_prompt?: string | null; skills: string[]; task: string }) =>
        api.post<PlaygroundSpawnResult>(`/agents/${id}/playground/spawn`, body),
    }),
  };
}

export function useEvaluateTurn(agentId: number) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({
      turnId,
      evaluators,
      rubric,
    }: {
      turnId: number;
      evaluators?: string[];
      rubric?: RubricCriterion[];
    }) => api.post(`/agents/${agentId}/turns/${turnId}/evaluate`, { evaluators, rubric }),
    onSuccess: (_r, v) => {
      qc.invalidateQueries({ queryKey: keys.agentTurn(agentId, v.turnId) });
      qc.invalidateQueries({ queryKey: ['agent-turns', agentId] });
      qc.invalidateQueries({ queryKey: ['agent-summary', agentId] });
    },
  });
}

export function useReevaluateAgent(agentId: number) {
  const refresh = useAgentRefresh(agentId);
  return useMutation({
    mutationFn: (b: {
      since?: string;
      until?: string;
      below_score?: number;
      evaluators?: string[];
    }) => api.post<{ queued: number }>(`/agents/${agentId}/reevaluate`, b),
    onSuccess: refresh,
  });
}

// ---------------------------------------------------------------- add-otel-tracing: span-tree drill-down
// `enabled` lets a caller fetch only once the user actually opens the trace section (e.g. a <details> disclosure),
// rather than fetching every visible result/turn's trace up front - most never get opened.
export const useTrace = (traceId: string | null, enabled = true) =>
  useQuery({
    queryKey: keys.trace(traceId ?? ''),
    queryFn: () => api.get<TempoTrace>(`/traces/${traceId}`),
    enabled: traceId !== null && enabled,
    retry: false, // a 404/502/503 here is a normal, expected outcome, not a transient failure to retry
  });
