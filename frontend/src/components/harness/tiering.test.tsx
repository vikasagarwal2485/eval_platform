/** add-tiered-model-routing tasks 8.2-8.4: tiered slots on the Harness tab, tier chips on runs, the Tiering tab
 * (estimate, budget-confirmed sweep, analysis with findings first, draft revision) and the quality tier filter. */
import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { mockApi, renderApp } from '../../test/utils';
import AgentQualityPanel from '../agents/AgentQualityPanel';
import HarnessPanel from './HarnessPanel';
import RunLedger from './RunLedger';
import TieringPanel from './Tiering';

afterEach(() => vi.unstubAllGlobals());

const rev = (number: number, status: string, over = {}) => ({
  id: number,
  agent_id: 7,
  number,
  status,
  spec_hash: `hash${number}`.padEnd(64, '0'),
  created_at: '2026-01-01T00:00:00Z',
  created_by: 'alice',
  note: null,
  gate_result: null,
  staged_at: null,
  activated_at: null,
  retired_at: null,
  ...over,
});

const hosted = {
  id: 7,
  name: 'tiered-bot',
  kind: 'chatbot',
  declared_models: { default__low: 'qwen2.5:0.5b', default__medium: 'qwen3:8b' },
  status: 'active',
  runtime: 'hosted',
  active_revision: rev(1, 'active'),
  staged_revision: null,
  revision_count: 1,
};

const TIERED_SPEC = {
  name: 'tiered-bot',
  models: {
    default: {
      tiers: { low: 'qwen2.5:0.5b', medium: 'qwen3:8b', high: { model: '@azure-openai/gpt-5' } },
      default: 'medium',
      thresholds: [0.35, 1.0],
    },
  },
};

// ------------------------------------------------------------------ 8.2 harness tab and runs
describe('tiered slots', () => {
  it('shows each tier with its model, difficulty range and the default', async () => {
    mockApi({
      'GET /harness/agents/7': hosted,
      'GET /harness/agents/7/revisions': [rev(1, 'active')],
      'GET /harness/agents/7/revisions/1': {
        ...rev(1, 'active'),
        spec: TIERED_SPEC,
        spec_yaml: 'x',
      },
    });
    renderApp(<HarnessPanel agentId={7} />);
    const table = await screen.findByRole('table', { name: 'Tiers of default' });
    const rows = within(table).getAllByRole('row').slice(1);
    expect(rows.map((r) => r.textContent)).toEqual([
      'lowqwen2.5:0.5b0.00-0.35',
      'mediumqwen3:8b0.35-1.00default',
      'high@azure-openai/gpt-5unreachable',
    ]);
  });

  it('shows no tier table for an untiered spec', async () => {
    mockApi({
      'GET /harness/agents/7': hosted,
      'GET /harness/agents/7/revisions': [rev(1, 'active')],
      'GET /harness/agents/7/revisions/1': {
        ...rev(1, 'active'),
        spec: { models: { default: 'qwen3:8b' } },
        spec_yaml: 'x',
      },
    });
    renderApp(<HarnessPanel agentId={7} />);
    await screen.findByLabelText('Active spec YAML');
    expect(screen.queryByLabelText('Model tiers')).not.toBeInTheDocument();
  });

  it('shows the tier each call used, and a cost-ceiling step-down', async () => {
    const run = {
      id: 'run1aaaaaaaa',
      agent_id: 7,
      revision: 1,
      spec_hash: 'h'.repeat(64),
      traffic: 'live',
      turn_external_id: 't',
      session_id: 's',
      parent_run_id: null,
      depth: 0,
      status: 'ok',
      error: null,
      usage: { llm_calls: 2, tool_calls: 0, total_tokens: 30, cost: null, duration_ms: 5 },
      decision_count: 0,
      difficulty: 0.9,
      difficulty_source: 'router',
      tier_choices: [],
      started_at: '2026-01-01T00:00:00Z',
      ended_at: null,
    };
    mockApi({
      'GET /harness/agents/7/runs': [run],
      'GET /harness/agents/7/runs/run1aaaaaaaa': {
        ...run,
        input: 'q',
        reference: null,
        output: 'a',
        decisions: [],
        agent_name: 'tiered-bot',
        turn_id: null,
        children: [],
        spans: [
          {
            name: 'gen_ai.chat',
            type: 'llm',
            model: 'ollama_chat/qwen3:8b',
            harness: {
              'harness.tier.slot': 'default',
              'harness.tier.selected': 'high',
              'harness.tier.used': 'medium',
              'harness.tier.difficulty': 0.9,
              'harness.tier.difficulty_source': 'router',
              'harness.tier.stepdown_reason': 'cost_ceiling',
            },
          },
          { name: 'gen_ai.chat', type: 'llm', model: 'x', kind: 'plan' },
        ],
      },
    });
    renderApp(<RunLedger agentId={7} />);
    expect(
      within(screen.getByLabelText('Traffic')).getByRole('option', { name: 'Sweep' }),
    ).toBeInTheDocument();
    const user = userEvent.setup();
    await user.click(await screen.findByRole('button', { name: 'run1aaaa' }));
    // the tier sits in each span's detail, opened from the span table
    const spans = await screen.findByRole('table', { name: 'Spans' });
    for (const b of within(spans).getAllByRole('button', { name: 'gen_ai.chat' }))
      await user.click(b);
    const chip = await screen.findByLabelText('tier medium');
    expect(chip).toHaveTextContent('medium <- high, cost_ceiling');
    expect(chip.title).toContain('difficulty 0.90');
    expect(screen.getByText('Difficulty').nextSibling).toHaveTextContent('0.90 (router)');
    expect(screen.getAllByLabelText(/^tier /)).toHaveLength(1);
  });
});

// ------------------------------------------------------------------ 8.3 the Tiering tab
const ESTIMATE = {
  tiers: {
    low: { runs: 2, calls: 2, cost_usd: 0, unpriced: [] },
    high: { runs: 2, calls: 2, cost_usd: 0.012, unpriced: [] },
  },
  total_cost_usd: 0.012,
  runs: 4,
  difficulty_runs: 0,
  difficulty_source: 'case_config',
  unpriced: [],
};

const ANALYSIS = {
  id: 3,
  agent_id: 7,
  sweep_id: 5,
  source_revision: 1,
  objective: { quality_floor: 0.8, max_cost_per_turn_usd: 0.02 },
  matrix: {},
  live: { observations: 0, slots: {} },
  recommendations: {
    default: {
      thresholds: [0.6],
      default: 'low',
      current: { thresholds: [0.35], default: 'medium' },
      buckets: [0, 1, 2, 3, 4].map((b) => ({
        bucket: b,
        range: [b / 5, (b + 1) / 5],
        choice: b < 3 ? 'low' : 'high',
        reason: b === 4 ? 'floor_unmet' : 'meets_objective',
        cells: {
          low: { n: 3, score: b < 3 ? 0.9 : 0.4, cost: 0 },
          high: { n: 3, score: 0.95, cost: 0.03 },
        },
      })),
    },
  },
  findings: [
    {
      type: 'floor_unmet',
      slot: 'default',
      bucket: 4,
      range: [0.8, 1],
      quality_floor: 0.8,
      ceiling: 0.02,
      best_tier_within_ceiling: 'low',
      best_score_within_ceiling: 0.4,
      tier_meeting_floor: 'high',
      tier_meeting_floor_cost: 0.03,
      tier_meeting_floor_score: 0.95,
    },
  ],
  applied_revision: null,
  created_by: 'alice',
  created_at: '2026-01-01T00:00:00Z',
};

describe('tiering tab', () => {
  it('estimates, requires a budget covering the estimate, then sweeps and analyses', async () => {
    const sweep = {
      id: 5,
      agent_id: 7,
      revision: 1,
      suite_id: 1,
      categories: [],
      budget_usd: 0.05,
      spent_usd: 0.012,
      estimate: ESTIMATE,
      total: 4,
      completed: 4,
      created_by: 'alice',
      created_at: '2026-01-01T00:00:00Z',
      finished_at: null,
    };
    const { calls } = mockApi({
      'GET /harness/agents/7': hosted,
      'GET /suites': [
        { id: 1, name: 'tier-suite', case_count: 2, description: '', is_builtin: false },
      ],
      'GET /harness/agents/7/tiering/sweeps': [],
      'GET /harness/agents/7/tiering/analyses': [],
      'POST /harness/agents/7/tiering/estimate': ESTIMATE,
      'POST /harness/agents/7/tiering/sweeps': { ...sweep, status: 'pending', completed: 0 },
      'GET /harness/agents/7/tiering/sweeps/5': { ...sweep, status: 'done' },
      'POST /harness/agents/7/tiering/analyses': ANALYSIS,
    });
    renderApp(<TieringPanel agentId={7} />);
    const user = userEvent.setup();
    await screen.findByRole('option', { name: 'tier-suite (2)' });
    await user.selectOptions(screen.getByLabelText('Suite'), 'tier-suite');
    await user.click(screen.getByRole('button', { name: 'Estimate' }));
    const est = await screen.findByLabelText('Sweep estimate');
    expect(est).toHaveTextContent('4 run(s), estimated $0.0120');
    const startBtn = screen.getByRole('button', { name: 'Start sweep' });
    await user.type(screen.getByLabelText('Budget (USD)'), '0.01');
    expect(startBtn).toBeDisabled();
    expect(screen.getByText('The budget must cover the estimate.')).toBeInTheDocument();
    await user.clear(screen.getByLabelText('Budget (USD)'));
    await user.type(screen.getByLabelText('Budget (USD)'), '0.05');
    await user.click(startBtn);
    expect(
      calls.find((c) => c.path === '/harness/agents/7/tiering/sweeps' && c.method === 'POST')?.body,
    ).toEqual({
      revision: 1,
      suite: 'tier-suite',
      confirm_budget_usd: 0.05,
    });
    await user.click(await screen.findByRole('button', { name: 'Analyse' }));
    const analysis = await screen.findByLabelText('Analysis 3');
    const findings = within(analysis).getByRole('list', { name: 'Findings' });
    expect(findings).toHaveTextContent('needs the high tier at $0.0300 per turn');
    expect(findings).toHaveTextContent('the best within the $0.0200 ceiling is low at 40%');
    // findings come before the recommendation table
    const table = within(analysis).getByRole('table', { name: 'Recommendation for default' });
    expect(findings.compareDocumentPosition(table) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(analysis).toHaveTextContent('0.35 -> 0.6');
  });

  it('turns an analysis into a draft revision', async () => {
    const { calls } = mockApi({
      'GET /harness/agents/7': hosted,
      'GET /suites': [],
      'GET /harness/agents/7/tiering/sweeps': [],
      'GET /harness/agents/7/tiering/analyses': [ANALYSIS],
      'POST /harness/agents/7/tiering/analyses/3/apply': {
        revision: rev(2, 'draft'),
        created: true,
        analysis: { ...ANALYSIS, applied_revision: 2 },
      },
    });
    renderApp(<TieringPanel agentId={7} />);
    const user = userEvent.setup();
    await user.click(await screen.findByRole('button', { name: 'Create draft revision' }));
    expect(await screen.findByText(/Draft revision/)).toHaveTextContent(
      'Draft revision 2 was created',
    );
    expect(calls.some((c) => c.method === 'POST' && c.path.endsWith('/analyses/3/apply'))).toBe(
      true,
    );
  });

  it('shows an empty state with no analysis', async () => {
    mockApi({
      'GET /harness/agents/7': hosted,
      'GET /suites': [],
      'GET /harness/agents/7/tiering/sweeps': [],
      'GET /harness/agents/7/tiering/analyses': [],
    });
    renderApp(<TieringPanel agentId={7} />);
    expect(await screen.findByText('No analysis yet')).toBeInTheDocument();
  });
});

// ------------------------------------------------------------------ 8.4 quality filtered by tier
const SUMMARY = {
  window: '24h',
  turns: { total: 3 },
  quality: { mean: 0.8, evaluated: 3, below_threshold: 0, threshold: 0.5 },
  latency_ms: { p50: 10, p95: 20 },
  error_rate: 0,
  tokens: { prompt: 1, completion: 1 },
  evaluators: [],
  backlog: { pending: 0, skipped: {} },
  series: [],
};

describe('quality tier filter', () => {
  it('narrows a hosted agent’s figures to one tier', async () => {
    const { calls } = mockApi({ 'GET /agents/7/summary': SUMMARY, 'GET /agents/7/attention': [] });
    renderApp(<AgentQualityPanel agentId={7} hosted />);
    await userEvent.setup().selectOptions(await screen.findByLabelText('Model tier'), 'low');
    await waitFor(() =>
      expect(calls.some((c) => c.path === '/agents/7/summary?window=24h&tier=low')).toBe(true),
    );
  });

  it('is not offered for an external agent', async () => {
    mockApi({ 'GET /agents/7/summary': SUMMARY, 'GET /agents/7/attention': [] });
    renderApp(<AgentQualityPanel agentId={7} />);
    await screen.findByText('Overview');
    expect(screen.queryByLabelText('Model tier')).not.toBeInTheDocument();
  });
});
