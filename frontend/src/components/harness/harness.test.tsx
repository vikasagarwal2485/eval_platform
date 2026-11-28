/** add-config-first-agent-harness tasks 11.2-11.6: hosted registration, runtime badges and hosted tabs, the Harness
 * tab's promotion flow and gate display, the test console, and the run ledger. */
import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { jsonError, mockApi, renderApp } from '../../test/utils';
import AgentPage from '../../pages/AgentPage';
import AgentsPage from '../../pages/AgentsPage';
import HarnessPanel from './HarnessPanel';
import HostedAgentForm from './HostedAgentForm';
import RunLedger from './RunLedger';
import TestConsole from './TestConsole';

afterEach(() => vi.unstubAllGlobals());

const EVAL = {
  evaluators: [],
  sample_rate: 1,
  quiet_period_s: 20,
  context_turns: 4,
  attention_threshold: 0.5,
  abandon_after_s: 600,
  retention_days: null,
};

const agent = (over = {}) => ({
  id: 7,
  name: 'support-bot',
  kind: 'chatbot',
  declared_models: { default: 'qwen3:8b' },
  status: 'active',
  liveness: 'idle',
  token_prefix: 'abcd1234',
  eval_config: EVAL,
  rubric: null,
  provider_acks: [],
  last_seen_at: null,
  created_at: '2026-01-01T00:00:00Z',
  playground_eligible: false,
  flavor: null,
  playground_gateway_key_configured: true,
  handoff_agent_names: [],
  runtime: 'hosted',
  active_revision_id: 1,
  ...over,
});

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
  activated_at: status === 'active' || status === 'retired' ? '2026-01-01T00:00:00Z' : null,
  retired_at: null,
  ...over,
});

const hosted = (over = {}) => ({
  ...agent(),
  active_revision: rev(1, 'active'),
  staged_revision: rev(2, 'staged'),
  revision_count: 2,
  ...over,
});

const usage = {
  llm_calls: 1,
  tool_calls: 0,
  prompt_tokens: 10,
  completion_tokens: 5,
  total_tokens: 15,
  cost: null,
  duration_ms: 12,
};

// ------------------------------------------------------------------ 11.2 registration
describe('hosted registration', () => {
  it('lists every validation error with its path', async () => {
    mockApi({
      'POST /harness/agents': () =>
        jsonError(422, {
          code: 'invalid_spec',
          message: 'the spec is not valid',
          errors: [
            {
              path: 'polices',
              message: "unknown field 'polices' (not part of harness/v1)",
              rule: 'unknown_field',
            },
            {
              path: 'instructions.skills[0]',
              message: "no skill named 'x' exists",
              rule: 'unknown_skill',
            },
          ],
        }),
    });
    renderApp(<HostedAgentForm />);
    const user = userEvent.setup();
    await user.click(screen.getByRole('button', { name: /register a hosted agent/i }));
    await user.type(screen.getByLabelText('Spec'), 'name: x');
    await user.click(screen.getByRole('button', { name: 'Register' }));
    const list = await screen.findByRole('list', { name: 'Spec problems' });
    expect(within(list).getByText('polices')).toBeInTheDocument();
    expect(within(list).getByText('instructions.skills[0]')).toBeInTheDocument();
    expect(screen.getByText(/2 problems/)).toBeInTheDocument();
  });

  it('registers and shows the token once with a link to the agent', async () => {
    const { calls } = mockApi({
      'POST /harness/agents': {
        ...hosted({ staged_revision: null }),
        token: 'tok-123',
        gateway_sync: {},
        gateway_key_mint: { status: 'ok' },
      },
    });
    renderApp(<HostedAgentForm />);
    const user = userEvent.setup();
    await user.click(screen.getByRole('button', { name: /register a hosted agent/i }));
    await user.type(screen.getByLabelText('Spec'), 'apiVersion: harness/v1');
    await user.click(screen.getByRole('button', { name: 'Register' }));
    expect(await screen.findByText('tok-123')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'support-bot' })).toHaveAttribute('href', '/agents/7');
    expect(calls.find((c) => c.method === 'POST')?.body).toEqual({
      spec: 'apiVersion: harness/v1',
    });
  });
});

// ------------------------------------------------------------------ 11.3 badges and tabs
describe('runtime badges', () => {
  it('marks hosted agents in the list and offers hosted registration', async () => {
    mockApi({
      'GET /agents': [agent(), agent({ id: 8, name: 'ext-bot', runtime: 'external', kind: 'qa' })],
    });
    renderApp(<AgentsPage />, { route: '/agents', path: '/agents' });
    const hostedCard = await screen.findByRole('link', { name: /support-bot/ });
    expect(within(hostedCard).getByText('hosted')).toBeInTheDocument();
    const extCard = screen.getByRole('link', { name: /ext-bot/ });
    expect(within(extCard).getByText('external')).toBeInTheDocument();
    expect(within(extCard).getByText('qa')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /register a hosted agent/i })).toBeInTheDocument();
  });

  it('gives a hosted agent harness tabs instead of the playground', async () => {
    mockApi({ 'GET /agents/7': agent(), 'GET /agents/7/turns': [] });
    renderApp(<AgentPage />, { route: '/agents/7', path: '/agents/:id' });
    const tabs = await screen.findByRole('tablist', { name: 'Agent views' });
    const names = within(tabs)
      .getAllByRole('tab')
      .map((t) => t.textContent);
    expect(names).toEqual([
      'Live',
      'Conversations',
      'Quality',
      'Harness',
      'Test console',
      'Runs',
      'Tiering',
      'Settings',
    ]);
    expect(screen.getAllByText('hosted').length).toBeGreaterThan(0);
  });

  it('keeps the playground for an external agent', async () => {
    mockApi({ 'GET /agents/7': agent({ runtime: 'external' }), 'GET /agents/7/turns': [] });
    renderApp(<AgentPage />, { route: '/agents/7', path: '/agents/:id' });
    expect(await screen.findByRole('tab', { name: 'Playground' })).toBeInTheDocument();
    expect(screen.queryByRole('tab', { name: 'Harness' })).not.toBeInTheDocument();
  });
});

// ------------------------------------------------------------------ 11.4 harness tab
describe('harness tab', () => {
  function setup(revisions: unknown[], routes: Record<string, unknown> = {}) {
    const api = mockApi({
      'GET /harness/agents/7': hosted(),
      'GET /harness/agents/7/revisions': revisions,
      'GET /harness/agents/7/revisions/1': {
        ...rev(1, 'active'),
        spec_yaml: 'apiVersion: harness/v1\nname: support-bot\n',
      },
      ...routes,
    });
    renderApp(<HarnessPanel agentId={7} />);
    return { ...api, user: userEvent.setup() };
  }

  it('shows the active spec read-only and the revisions with their states', async () => {
    setup([rev(1, 'active'), rev(2, 'staged')]);
    expect(await screen.findByLabelText('Active spec YAML')).toHaveTextContent('name: support-bot');
    const table = screen.getByRole('table');
    expect(within(table).getByText('staged')).toBeInTheDocument();
    expect(within(table).getByText('active')).toBeInTheDocument();
  });

  it('promotes a staged revision', async () => {
    const { user, calls } = setup([rev(1, 'active'), rev(2, 'staged')], {
      'POST /harness/agents/7/revisions/2/promote': {
        status: 'promoted',
        revision: rev(2, 'active'),
      },
    });
    await user.click(await screen.findByRole('button', { name: 'Promote' }));
    expect(await screen.findByText(/Revision 2: promoted/)).toBeInTheDocument();
    expect(calls.find((c) => c.path.endsWith('/promote'))?.body).toEqual({ gate: false });
  });

  it('asks for a data-sharing acknowledgment and retries with it', async () => {
    let attempts = 0;
    const { user, calls } = setup([rev(1, 'active'), rev(2, 'staged')], {
      'POST /harness/agents/7/revisions/2/promote': () =>
        attempts++ === 0
          ? jsonError(422, {
              code: 'ack_required',
              message: "Using 'azure-main' sends this agent's live conversations to it",
              provider: 'azure-main',
            })
          : { status: 'promoted', revision: rev(2, 'active') },
    });
    await user.click(await screen.findByRole('button', { name: 'Promote' }));
    const retry = await screen.findByRole('button', { name: 'Acknowledge and promote' });
    expect(screen.getByText('azure-main')).toBeInTheDocument();
    await user.click(retry);
    expect(await screen.findByText(/Revision 2: promoted/)).toBeInTheDocument();
    const bodies = calls.filter((c) => c.path.endsWith('/promote')).map((c) => c.body);
    expect(bodies).toEqual([{ gate: false }, { gate: false, provider_acks: ['azure-main'] }]);
  });

  it('explains a gated promotion', async () => {
    const { user } = setup([rev(1, 'active'), rev(2, 'staged')], {
      'POST /harness/agents/7/revisions/2/promote': () =>
        new Response(JSON.stringify({ status: 'gating', revision: rev(2, 'staged') }), {
          status: 202,
        }),
    });
    await user.click(await screen.findByRole('button', { name: 'Promote' }));
    expect(await screen.findByText(/evaluation gate is running/)).toBeInTheDocument();
  });

  it('shows a failing gate with its per-case results', async () => {
    const gate = {
      status: 'failed',
      pass_rate: 0.6,
      min_pass_rate: 0.8,
      scored: 10,
      passed: 6,
      unscored: 1,
      cases: [
        {
          case_id: 1,
          title: 'Speed',
          category: 'reasoning',
          verdict: 'failed',
          value: 0,
          outcome: 'wrong',
          status: 'ok',
          run_id: 'r',
          error: null,
        },
      ],
    };
    setup([rev(1, 'active'), rev(2, 'staged', { gate_result: gate })]);
    const block = await screen.findByLabelText('Gate for revision 2');
    expect(within(block).getByText('gate failed')).toBeInTheDocument();
    expect(block).toHaveTextContent('pass rate 60% (min 80%), 6/10 scored, 1 unscored');
    expect(within(block).getByText('Speed')).toBeInTheDocument();
  });

  it('offers rollback only for a previously active revision', async () => {
    setup([rev(1, 'retired'), rev(2, 'active'), rev(3, 'draft', { activated_at: null })]);
    expect(await screen.findAllByRole('button', { name: 'Roll back to this' })).toHaveLength(1);
    expect(screen.getByRole('button', { name: 'Stage' })).toBeInTheDocument();
  });

  it('saves an edited spec as a new draft revision', async () => {
    const { user, calls } = setup([rev(1, 'active')], {
      'POST /harness/agents/7/revisions': { ...rev(2, 'draft'), created: true },
    });
    await user.click(await screen.findByRole('button', { name: 'Edit as new revision' }));
    await user.type(screen.getByLabelText('Note'), 'tweak');
    await user.click(screen.getByRole('button', { name: 'Save as draft' }));
    await waitFor(() =>
      expect(calls.some((c) => c.method === 'POST' && c.path.endsWith('/revisions'))).toBe(true),
    );
    expect(calls.find((c) => c.method === 'POST')?.body.note).toBe('tweak');
  });
});

// ------------------------------------------------------------------ 11.5 test console
describe('test console', () => {
  const result = (status: string, over = {}) => ({
    status,
    output: status === 'ok' ? 'Hello!' : '',
    error: status === 'ok' ? null : `${status}: because`,
    run_id: `run-${status}-0000`,
    turn_id: status === 'ok' ? 31 : null,
    turn_external_id: 't',
    session_id: 'sess-1234abcd',
    revision: 1,
    spec_hash: 'h',
    traffic: 'live',
    usage,
    decisions: [],
    child_run_ids: [],
    ...over,
  });

  it.each(['ok', 'error', 'denied', 'budget_exceeded', 'timeout'])(
    'invokes and renders status %s',
    async (status) => {
      const { calls } = mockApi({
        'GET /harness/agents/7': hosted(),
        'POST /harness/agents/7/invoke': result(status),
      });
      renderApp(<TestConsole agentId={7} />);
      const user = userEvent.setup();
      await user.type(screen.getByLabelText('Input'), 'hi');
      await user.click(screen.getByRole('button', { name: 'Send' }));
      const turns = await screen.findByRole('list', { name: 'Console turns' });
      expect(within(turns).getByText(status)).toBeInTheDocument();
      if (status === 'ok') expect(within(turns).getByText('Hello!')).toBeInTheDocument();
      else expect(within(turns).getByText(`${status}: because`)).toBeInTheDocument();
      expect(calls.find((c) => c.method === 'POST')?.body).toEqual({ input: 'hi', mode: 'live' });
    },
  );

  it('keeps the session across turns and sends test mode', async () => {
    const { calls } = mockApi({
      'GET /harness/agents/7': hosted(),
      'POST /harness/agents/7/invoke': (req: { body: { mode: string } }) =>
        result('ok', { run_id: `run-${calls.length}`, traffic: req.body.mode }),
    });
    renderApp(<TestConsole agentId={7} />);
    const user = userEvent.setup();
    await user.click(screen.getByLabelText(/Test \(staged/));
    await user.type(screen.getByLabelText('Input'), 'one');
    await user.click(screen.getByRole('button', { name: 'Send' }));
    await screen.findByText('session sess-123');
    await user.type(screen.getByLabelText('Input'), 'two');
    await user.click(screen.getByRole('button', { name: 'Send' }));
    await waitFor(() => expect(calls.filter((c) => c.method === 'POST')).toHaveLength(2));
    const posts = calls.filter((c) => c.method === 'POST');
    expect(posts[0].body.mode).toBe('test');
    expect(posts[1].body.session_id).toBe('sess-1234abcd');
  });

  it('shows why an invocation was rejected', async () => {
    mockApi({
      'GET /harness/agents/7': hosted(),
      'POST /harness/agents/7/invoke': () =>
        jsonError(403, { code: 'agent_paused', message: "agent 'support-bot' is paused" }),
    });
    renderApp(<TestConsole agentId={7} />);
    const user = userEvent.setup();
    await user.type(screen.getByLabelText('Input'), 'hi');
    await user.click(screen.getByRole('button', { name: 'Send' }));
    expect(await screen.findByText(/Not run \(agent_paused\)/)).toBeInTheDocument();
  });
});

// ------------------------------------------------------------------ 11.6 run ledger
describe('run ledger', () => {
  const run = (id: string, over = {}) => ({
    id,
    agent_id: 7,
    revision: 1,
    spec_hash: 'abcdef1234567890',
    traffic: 'live',
    turn_external_id: 't',
    session_id: 's',
    parent_run_id: null,
    depth: 0,
    status: 'ok',
    error: null,
    usage,
    decision_count: 1,
    started_at: '2026-01-01T00:00:00Z',
    ended_at: '2026-01-01T00:00:01Z',
    ...over,
  });
  const detail = (id: string, over = {}) => ({
    ...run(id),
    input: 'hi',
    reference: null,
    output: 'x',
    decisions: [
      {
        hook: 'output',
        policy_id: 'pii',
        source: 'agent',
        decision: 'redact',
        reason: 'redacted personal data (email)',
        ts: '',
        meta: {},
      },
    ],
    spans: [{ name: 'gen_ai.chat', type: 'llm', kind: 'plan', model: 'ollama_chat/qwen3:8b' }],
    agent_name: 'router',
    turn_id: 5,
    children: [{ id: 'child-run-1', agent_id: 9, agent_name: 'reasoner', status: 'ok' }],
    parent: null,
    ...over,
  });

  it('filters by traffic type, and shows decisions, usage and hand-off links', async () => {
    const { calls } = mockApi({
      'GET /harness/agents/7/runs': [run('run-aaaa1111')],
      'GET /harness/agents/7/runs?traffic=test': [run('run-test2222', { traffic: 'test' })],
      'GET /harness/agents/7/runs/run-aaaa1111': detail('run-aaaa1111'),
      'GET /harness/agents/9/runs/child-run-1': detail('child-run-1', {
        agent_id: 9,
        children: [],
        parent: { id: 'run-aaaa1111', agent_id: 7, agent_name: 'router', status: 'ok' },
      }),
    });
    renderApp(<RunLedger agentId={7} />);
    const user = userEvent.setup();
    await user.click(await screen.findByRole('button', { name: 'run-aaaa' }));
    const decisions = await screen.findByRole('list', { name: 'Policy decisions' });
    expect(within(decisions).getByText('pii')).toBeInTheDocument();
    expect(screen.getByText(/1 model call\(s\), 0 tool call\(s\), 15 tokens/)).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: /reasoner run child-ru/ }));
    expect(await screen.findByRole('button', { name: /router run run-aaaa/ })).toBeInTheDocument();
    await user.selectOptions(screen.getByLabelText('Traffic'), 'test');
    expect(await screen.findByRole('button', { name: 'run-test' })).toBeInTheDocument();
    expect(calls.some((c) => c.path === '/harness/agents/7/runs?traffic=test')).toBe(true);
  });
});
