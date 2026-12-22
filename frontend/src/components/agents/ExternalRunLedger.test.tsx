/** add-external-test-run-ledger task 5.3: an external agent's Runs tab - its Test console runs, a router's hand-off
 * turns, and a run opened from `?tab=runs&run=<id>`. */
import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import AgentPage from '../../pages/AgentPage';
import { mockApi, renderApp } from '../../test/utils';
import ExternalRunLedger from './ExternalRunLedger';

afterEach(() => vi.unstubAllGlobals());

const RUN = {
  id: 'run0000aaaa1111',
  agent_id: 18,
  actor: 'ops',
  requested_revision: 'staged',
  traffic: 'test',
  governance_revision: 2,
  input: 'I am Maria, mail me at maria@xyz.com',
  system_prompt: 'Be brief.',
  skills: ['terse'],
  status: 'ok',
  returncode: 0,
  started_at: '2026-12-17T03:00:00Z',
  ended_at: '2026-12-17T03:00:40Z',
  has_stderr: false,
  turns: 2,
  usage: { llm_calls: 3, tool_calls: 2, tokens: 1200 },
  decisions: { allow: 2, redact: 3 },
};

const decision = (id: number, d: string, over = {}) => ({
  id,
  agent_id: 18,
  runtime: 'external',
  kind: 'model',
  turn_id: 'own-1',
  session_id: 's',
  group: 'support-agent__default',
  model: 'qwen3:8b',
  provider: 'local',
  decision: d,
  would_decision: null,
  mode: 'enforce',
  code: null,
  reason: '',
  classification: 'confidential',
  reasons: {},
  policies: [
    {
      hook: 'pre_model',
      policy_id: 'request-pii',
      source: 'agent',
      decision: d,
      meta: { types: ['email'] },
    },
  ],
  baseline_version: 1,
  tokens: 400,
  cost: null,
  governance_revision: 2,
  test_grant: 'valid',
  ts: null,
  ...over,
});

const turn = (over = {}) => ({
  turn_id: 271,
  external_id: 'own-1',
  agent_id: 18,
  agent_name: 'support-agent',
  role: 'own',
  status: 'ok',
  input: 'I am Maria',
  output: 'Dear [REDACTED_PERSON]',
  error: null,
  traffic: 'test',
  governance_revision: 2,
  governance_detail: null,
  trace_id: null,
  usage: { llm_calls: 3, tool_calls: 2, tokens: 1200 },
  decisions: [decision(1, 'redact')],
  ...over,
});

const DETAIL = {
  ...RUN,
  stderr: null,
  turns: [
    turn(),
    turn({
      turn_id: 300,
      external_id: 'child-1',
      agent_id: 4,
      agent_name: 'discovery-agent',
      role: 'handoff',
      decisions: [decision(2, 'allow', { turn_id: 'child-1', governance_revision: 1 })],
    }),
  ],
};

describe('external Runs tab', () => {
  it('lists runs with their revision and summary, and opens one with its turns', async () => {
    const api = mockApi({
      'GET /agents/18/test-runs': [RUN],
      [`GET /agents/18/test-runs/${RUN.id}`]: DETAIL,
    });
    renderApp(<ExternalRunLedger agentId={18} />);
    const table = await screen.findByRole('table', { name: 'Runs' });
    expect(within(table).getByText('staged · 2')).toBeInTheDocument();
    expect(within(table).getByText(/3 model, 2 tool calls, 1200/)).toBeInTheDocument();
    expect(within(table).getByText('redact 3')).toHaveClass('badge', 'warn');
    expect(within(table).getByText('allow 2')).toHaveClass('badge', 'good');
    await userEvent.setup().click(within(table).getByRole('button', { name: 'run0000a' }));
    const detail = await screen.findByRole('region', { name: 'Run detail' });
    expect(within(detail).getByText('Be brief.')).toBeInTheDocument();
    expect(within(detail).getByText('terse')).toBeInTheDocument();
    const own = within(detail).getByRole('region', { name: 'Turn 271' });
    expect(within(own).getByText('grant valid')).toBeInTheDocument();
    expect(within(own).getByRole('link', { name: 'Turn #271' })).toHaveAttribute(
      'href',
      '/agents/18?tab=conversations&turn=271',
    );
    // the turn of the agent it routed to: labelled, linked to that agent and to its own turn
    const child = within(detail).getByRole('region', { name: 'Turn 300' });
    expect(child).toHaveTextContent('routed to discovery-agent');
    expect(within(child).getByRole('link', { name: 'discovery-agent' })).toHaveAttribute(
      'href',
      '/agents/4',
    );
    expect(within(child).getByRole('link', { name: 'Turn #300' })).toHaveAttribute(
      'href',
      '/agents/4?tab=conversations&turn=300',
    );
    await userEvent.setup().selectOptions(screen.getByLabelText('Status'), 'error');
    await waitFor(() =>
      expect(api.calls.some((c) => c.path === '/agents/18/test-runs?limit=50&status=error')).toBe(
        true,
      ),
    );
  });

  it('lists a run another agent started that routed here, with its turn and where it came from', async () => {
    const from = { agent_id: 18, agent_name: 'support-agent', id: RUN.id, status: 'ok' };
    mockApi({
      'GET /agents/4/test-runs': [{ ...RUN, turn_ids: [300], routed_from: from }],
      // the API sends this agent's part only: its own turn, never the router's
      [`GET /agents/4/test-runs/${RUN.id}`]: {
        ...DETAIL,
        routed_from: from,
        turns: [DETAIL.turns[1]].map((t) => ({ ...t, role: 'own' })),
      },
    });
    renderApp(<ExternalRunLedger agentId={4} />);
    const table = await screen.findByRole('table', { name: 'Runs' });
    expect(within(table).getByRole('link', { name: '#300' })).toHaveAttribute(
      'href',
      '/agents/4?tab=conversations&turn=300',
    );
    await userEvent.setup().click(within(table).getByRole('button', { name: 'run0000a (routed)' }));
    const detail = await screen.findByRole('region', { name: 'Run detail' });
    const routing = within(detail).getByRole('table', { name: 'Routing' });
    expect(within(routing).getByText('Routed from')).toBeInTheDocument();
    expect(
      within(routing).getByRole('link', { name: /support-agent run run0000a/ }),
    ).toHaveAttribute('href', `/agents/18?tab=runs&run=${RUN.id}`);
    const own = within(detail).getByRole('region', { name: 'Turn 300' });
    expect(own).not.toHaveTextContent('routed to');
    expect(within(detail).queryByRole('region', { name: 'Turn 271' })).not.toBeInTheDocument();
    expect(within(detail).getByText('Turns (1)')).toBeInTheDocument();
  });

  it('marks a live run and its turn as live traffic', async () => {
    const live = { ...RUN, requested_revision: 'live', traffic: 'live', governance_revision: 2 };
    mockApi({
      'GET /agents/18/test-runs': [live],
      [`GET /agents/18/test-runs/${RUN.id}`]: {
        ...DETAIL,
        ...live,
        turns: [turn({ traffic: 'live' })],
      },
    });
    renderApp(<ExternalRunLedger agentId={18} initialRunId={RUN.id} />);
    const table = await screen.findByRole('table', { name: 'Runs' });
    expect(within(table).getByText('live')).toHaveClass('badge', 'good');
    const detail = await screen.findByRole('region', { name: 'Run detail' });
    expect(within(detail).getAllByText('live traffic')).toHaveLength(2); // the run and its turn
    const card = within(detail).getByRole('region', { name: 'Turn 271' });
    expect(within(card).getByText('live traffic')).toHaveClass('badge', 'good');
    expect(within(card).queryByText('test traffic')).not.toBeInTheDocument();
  });

  it('shows a failed run with its stderr', async () => {
    mockApi({
      'GET /agents/18/test-runs': [{ ...RUN, status: 'error', returncode: 1, has_stderr: true }],
      [`GET /agents/18/test-runs/${RUN.id}`]: {
        ...DETAIL,
        status: 'error',
        returncode: 1,
        stderr: 'Traceback: boom',
        turns: [],
      },
    });
    renderApp(<ExternalRunLedger agentId={18} initialRunId={RUN.id} />);
    expect(await screen.findByLabelText('Process stderr')).toHaveTextContent('Traceback: boom');
    expect(screen.getByText('This run recorded no turn.')).toBeInTheDocument();
  });

  it('opens a run from a ?tab=runs&run= link on an external agent', async () => {
    mockApi({
      'GET /agents/18': {
        id: 18,
        name: 'support-agent',
        kind: 'qa',
        declared_models: { default: 'qwen3:8b' },
        status: 'active',
        liveness: 'idle',
        token_prefix: 'p',
        eval_config: {
          evaluators: [],
          sample_rate: 1,
          quiet_period_s: 20,
          context_turns: 4,
          attention_threshold: 0.5,
          abandon_after_s: 600,
          retention_days: null,
        },
        rubric: null,
        provider_acks: [],
        last_seen_at: null,
        created_at: '2026-01-01T00:00:00Z',
        playground_eligible: true,
        flavor: 'qa',
        playground_gateway_key_configured: true,
        handoff_agent_names: [],
        runtime: 'external',
      },
      'GET /agents/18/test-runs': [RUN],
      [`GET /agents/18/test-runs/${RUN.id}`]: DETAIL,
    });
    renderApp(<AgentPage />, { route: `/agents/18?tab=runs&run=${RUN.id}`, path: '/agents/:id' });
    expect(await screen.findByRole('tab', { name: 'Runs' })).toHaveAttribute(
      'aria-selected',
      'true',
    );
    expect(await screen.findByRole('region', { name: 'Run detail' })).toBeInTheDocument();
  });
});
