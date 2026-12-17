/** add-shared-control-plane tasks 7.1 and 7.2: an external agent's governance in the UI. */
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render as rtlRender, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import type { ReactElement } from 'react';
import type { Agent } from '../../api/types';
import HarnessPage from '../../pages/HarnessPage';
import AgentsPage from '../../pages/AgentsPage';
import { mockApi, renderApp } from '../../test/utils';
import { ConfirmProvider } from '../ConfirmDialog';
import { ToastProvider } from '../Toast';
import AgentSettingsPanel from './AgentSettingsPanel';
import GovernancePanel from './GovernancePanel';

afterEach(() => vi.unstubAllGlobals());

function render(ui: ReactElement) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  return rtlRender(
    <QueryClientProvider client={qc}>
      <ToastProvider>
        <ConfirmProvider>{ui}</ConfirmProvider>
      </ToastProvider>
    </QueryClientProvider>,
  );
}

const GOV = {
  data_classification: 'internal' as const,
  enforcement_mode: 'enforce' as const,
  policy_fallbacks: {},
  connector_allowlist: [],
};

function agent(over: Partial<Agent> = {}): Agent {
  return {
    id: 1,
    name: 'ext-chat',
    kind: 'chatbot',
    declared_models: { default: '@azure-openai/o3-mini' },
    status: 'active',
    liveness: 'idle',
    token_prefix: 'abcd1234',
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
    playground_eligible: false,
    flavor: null,
    playground_gateway_key_configured: false,
    handoff_agent_names: [],
    governance: GOV,
    governance_status: {
      status: 'governed',
      turns: 3,
      by_governance: { governed: 3 },
      would_deny: 0,
    },
    ...over,
  };
}

const KB = { name: 'kb-search', transport: 'mcp_stdio', tools: ['search'], enabled: true };

describe('registering an external agent', () => {
  it('sends its data classification, enforcement, policy fallback and connectors', async () => {
    const api = mockApi({
      'GET /agents': [],
      'GET /models': [],
      'GET /harness/connectors': [KB],
      'POST /agents': { ...agent(), token: 'TOKEN' },
    });
    renderApp(<AgentsPage />, { route: '/agents', path: '/agents' });
    const user = userEvent.setup();
    await user.click(await screen.findByRole('button', { name: 'Register an external agent' }));
    await user.type(screen.getByLabelText('Name'), 'ext-chat');
    await user.type(screen.getByLabelText('Model for declared model 1'), 'qwen3:8b');
    const gov = screen.getByRole('group', { name: 'Data governance' });
    await user.selectOptions(within(gov).getByLabelText('Data classification'), 'confidential');
    await user.selectOptions(within(gov).getByLabelText('Enforcement'), 'monitor');
    await user.type(within(gov).getByLabelText('Policy fallback for default'), 'qwen2.5:0.5b');
    await user.click(await within(gov).findByLabelText('kb-search'));
    await user.click(screen.getByRole('button', { name: 'Register' }));
    await waitFor(() => expect(api.calls.some((c) => c.method === 'POST')).toBe(true));
    const body = api.calls.find((c) => c.method === 'POST')!.body;
    expect(body).toMatchObject({
      data_classification: 'confidential',
      enforcement_mode: 'monitor',
      policy_fallbacks: { default: 'qwen2.5:0.5b' },
      connector_allowlist: ['kb-search'],
    });
  });

  it('shows each agent’s governance status on the list', async () => {
    mockApi({
      'GET /agents': [
        agent(),
        agent({ id: 2, name: 'old-bot', governance_status: { status: 'ungoverned', turns: 1 } }),
      ],
    });
    renderApp(<AgentsPage />, { route: '/agents', path: '/agents' });
    expect(await screen.findByText('governed')).toHaveClass('badge', 'good');
    expect(screen.getByText('ungoverned')).toHaveClass('badge', 'bad');
  });
});

describe('agent settings', () => {
  it('no longer edits governance: it points to the Governance spec tab and sends none of it', async () => {
    // add-external-agent-policy-specs: an external agent's governance is its versioned governance spec
    const a = agent();
    const api = mockApi({
      'GET /models': [],
      'GET /agents': [a],
      'GET /harness/connectors': [KB],
      'PATCH /agents/1': a,
    });
    render(<AgentSettingsPanel agent={a} />);
    const user = userEvent.setup();
    expect(screen.queryByLabelText('Data classification')).not.toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Governance spec' })).toHaveAttribute(
      'href',
      '/agents/1?tab=governance-spec',
    );
    await user.click(screen.getAllByRole('button', { name: 'Save settings' })[0]);
    await waitFor(() => expect(api.calls.some((c) => c.method === 'PATCH')).toBe(true));
    const body = api.calls.find((c) => c.method === 'PATCH')!.body;
    for (const field of [
      'data_classification',
      'enforcement_mode',
      'policy_fallbacks',
      'connector_allowlist',
    ])
      expect(body).not.toHaveProperty(field);
  });
});

describe('governance tab', () => {
  const DECISIONS = [
    {
      id: 9,
      agent_id: 1,
      runtime: 'external',
      kind: 'model',
      turn_id: 't1',
      session_id: 's1',
      group: 'ext-chat__default',
      model: '@azure-openai/o3-mini',
      provider: 'azure-openai',
      decision: 'deny',
      would_decision: null,
      mode: 'enforce',
      code: 'provider_not_allowed',
      reason: 'no policy fallback',
      classification: 'confidential',
      reasons: {
        level: 'confidential',
        reasons: [
          { source: 'agent', level: 'internal' },
          { source: 'policy', level: 'confidential', policy: 'pii-confidential' },
        ],
      },
      policies: [],
      baseline_version: 2,
      tokens: null,
      cost: null,
      ts: '2026-01-01T00:00:00Z',
    },
  ];

  it('shows the status, settings and each decision with its reasons, and filters', async () => {
    const api = mockApi({
      'GET /agents/1/control/decisions': DECISIONS,
    });
    render(
      <GovernancePanel
        agent={agent({
          governance_status: {
            status: 'ungoverned',
            turns: 2,
            by_governance: { ungoverned: 1, governed: 1 },
            last_ungoverned_turn: {
              id: 5,
              turn_id: 'old',
              governance: 'ungoverned',
              reason: 'a direct call',
            },
          },
        })}
      />,
    );
    expect(await screen.findByRole('alert')).toHaveTextContent(
      'Turn old was ungoverned: a direct call',
    );
    const table = await screen.findByRole('table', { name: 'Decisions' });
    expect(within(table).getByText('deny')).toHaveClass('badge', 'bad');
    expect(table).toHaveTextContent('from agent, policy pii-confidential');
    expect(table).toHaveTextContent('provider_not_allowed no policy fallback');
    await userEvent.setup().selectOptions(screen.getByLabelText('Decision'), 'deny');
    await waitFor(() =>
      expect(
        api.calls.some((c) => c.path.includes('/control/decisions?limit=100&decision=deny')),
      ).toBe(true),
    );
  });
});

describe('audit log', () => {
  it('filters to agent governance changes', async () => {
    const api = mockApi({
      'GET /harness/connectors': [],
      'GET /harness/audit': [],
      'GET /harness/org-policy': {
        version: 1,
        policy: {},
        policy_yaml: '',
        policy_hash: 'h',
        updated_at: null,
        updated_by: 'seed',
      },
      'GET /harness/org-policy/compliance': {
        version: 1,
        out_of_compliance: [],
        orphaned_candidate_groups: [],
      },
      'GET /harness/audit?action=agent.governance': [
        {
          id: 1,
          ts: '2026-01-01T00:00:00Z',
          actor: 'ops',
          action: 'agent.governance.update',
          target_type: 'agent',
          target_id: '1',
          details: { after: { enforcement_mode: 'enforce' } },
        },
      ],
    });
    renderApp(<HarnessPage />);
    const user = userEvent.setup();
    await user.click(screen.getByRole('tab', { name: 'Audit log' }));
    await user.selectOptions(await screen.findByLabelText('Target'), 'action:agent.governance');
    const table = await screen.findByRole('table', { name: 'Audit events' });
    expect(within(table).getByText('agent.governance.update')).toBeInTheDocument();
    expect(api.calls.some((c) => c.path === '/harness/audit?action=agent.governance')).toBe(true);
  });
});
