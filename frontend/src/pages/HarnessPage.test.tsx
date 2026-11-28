/** add-config-first-agent-harness task 11.7: connectors (CRUD, tool listing), the org baseline and its compliance
 * report, and the audit log. */
import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { jsonError, mockApi, renderApp } from '../test/utils';
import HarnessPage from './HarnessPage';

afterEach(() => vi.unstubAllGlobals());

const connector = (over = {}) => ({
  id: 1,
  name: 'routing-rules',
  transport: 'mcp_stdio',
  stdio: {
    interpreter: 'backend',
    command: null,
    args: ['-m', 'harness.connectors.routing_mcp.server'],
    cwd: '.',
  },
  tools: ['resolve_route'],
  credential_env: {},
  timeout_s: 30,
  enabled: true,
  ...over,
});

const ORG = {
  version: 2,
  policy: {},
  policy_yaml: 'budget_caps:\n  max_llm_calls: 10\n',
  policy_hash: 'h',
  updated_at: '2026-01-01T00:00:00Z',
  updated_by: 'ops',
};

function setup(routes: Record<string, unknown> = {}) {
  const api = mockApi({
    'GET /harness/connectors': [connector()],
    'GET /harness/org-policy': ORG,
    'GET /harness/org-policy/compliance': {
      version: 2,
      out_of_compliance: [],
      orphaned_candidate_groups: [],
    },
    'GET /harness/audit': [],
    ...routes,
  });
  renderApp(<HarnessPage />);
  return { ...api, user: userEvent.setup() };
}

describe('connectors', () => {
  it('lists connectors and their live tools', async () => {
    const { user } = setup({
      'GET /harness/connectors/routing-rules/tools': {
        connector: 'routing-rules',
        tools: [{ name: 'resolve_route', description: 'Resolve a route', allowed: true }],
      },
    });
    expect(await screen.findByRole('heading', { name: 'routing-rules' })).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'List tools' }));
    const tools = await screen.findByRole('list', { name: 'Tools of routing-rules' });
    expect(within(tools).getByText('resolve_route')).toBeInTheDocument();
    expect(within(tools).getByText('allowed')).toBeInTheDocument();
  });

  it('registers a connector with credential references', async () => {
    const { user, calls } = setup({ 'POST /harness/connectors': connector({ name: 'kb' }) });
    await user.click(await screen.findByRole('button', { name: 'Register a connector' }));
    await user.type(screen.getByLabelText('Name'), 'kb');
    await user.type(screen.getByLabelText('Arguments'), '-m kb.server');
    await user.type(screen.getByLabelText('Allowed tools'), 'search');
    await user.type(screen.getByLabelText(/Credentials/), 'API_TOKEN=${{KB_TOKEN}');
    await user.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(calls.some((c) => c.method === 'POST')).toBe(true));
    const body = calls.find((c) => c.method === 'POST')!.body;
    expect(body).toMatchObject({
      name: 'kb',
      transport: 'mcp_stdio',
      tools: ['search'],
      credential_env: { API_TOKEN: '${KB_TOKEN}' },
      stdio: { interpreter: 'agents_venv', args: ['-m', 'kb.server'] },
    });
  });

  it('disables a connector and reports a blocked delete', async () => {
    const { user, calls } = setup({
      'POST /harness/connectors/routing-rules/disable': connector({ enabled: false }),
      'DELETE /harness/connectors/routing-rules': () =>
        jsonError(409, {
          code: 'connector_in_use',
          message: "connector 'routing-rules' is used by: router",
        }),
    });
    await user.click(await screen.findByRole('button', { name: 'Disable' }));
    await waitFor(() => expect(calls.some((c) => c.path.endsWith('/disable'))).toBe(true));
    await user.click(screen.getByRole('button', { name: 'Delete' }));
    expect(await screen.findByText(/is used by: router/)).toBeInTheDocument();
  });
});

describe('org baseline', () => {
  it('edits the baseline and shows the compliance report', async () => {
    const { user, calls } = setup({
      'GET /harness/org-policy/compliance': {
        version: 2,
        out_of_compliance: [
          {
            agent_id: 4,
            agent: 'busy-reasoner',
            revision: 3,
            status: 'active',
            issues: [
              {
                path: 'budgets.max_llm_calls',
                message: '20 exceeds the org cap of 10',
                rule: 'org_budget_cap',
              },
            ],
          },
        ],
        orphaned_candidate_groups: ['ghost__candidate__default'],
      },
      'PUT /harness/org-policy': {
        ...ORG,
        version: 3,
        compliance: { version: 3, out_of_compliance: [], orphaned_candidate_groups: [] },
      },
    });
    await user.click(screen.getByRole('tab', { name: 'Org baseline' }));
    const editor = await screen.findByLabelText('Org baseline YAML');
    expect(editor).toHaveValue('budget_caps:\n  max_llm_calls: 10\n');
    const report = await screen.findByLabelText('Compliance report');
    expect(within(report).getByRole('link', { name: 'busy-reasoner' })).toHaveAttribute(
      'href',
      '/agents/4',
    );
    expect(report).toHaveTextContent('20 exceeds the org cap of 10');
    expect(report).toHaveTextContent('ghost__candidate__default');
    await user.clear(editor);
    await user.type(editor, 'required_policies: [[pii]');
    await user.click(screen.getByRole('button', { name: 'Save new version' }));
    await waitFor(() => expect(calls.some((c) => c.method === 'PUT')).toBe(true));
    expect(calls.find((c) => c.method === 'PUT')!.body).toEqual({
      policy: 'required_policies: [pii]',
    });
  });
});

describe('audit log', () => {
  it('lists events and filters by target', async () => {
    const event = {
      id: 1,
      ts: '2026-01-01T00:00:00Z',
      actor: 'alice',
      action: 'revision.promote',
      target_type: 'agent',
      target_id: '7',
      details: { revision: 3 },
    };
    const { user, calls } = setup({
      'GET /harness/audit': [event],
      'GET /harness/audit?target_type=connector': [],
    });
    await user.click(screen.getByRole('tab', { name: 'Audit log' }));
    const table = await screen.findByRole('table', { name: 'Audit events' });
    expect(within(table).getByText('revision.promote')).toBeInTheDocument();
    expect(within(table).getByText('alice')).toBeInTheDocument();
    await user.selectOptions(screen.getByLabelText('Target'), 'connector');
    expect(await screen.findByText('No audit events')).toBeInTheDocument();
    expect(calls.some((c) => c.path === '/harness/audit?target_type=connector')).toBe(true);
  });

  it('filters to task catalog changes', async () => {
    const event = {
      id: 2,
      ts: '2026-01-02T00:00:00Z',
      actor: 'alice',
      action: 'catalog.update',
      target_type: 'catalog',
      target_id: 'tasks',
      details: { version: 2 },
    };
    const { user } = setup({ 'GET /harness/audit?target_type=catalog': [event] });
    await user.click(screen.getByRole('tab', { name: 'Audit log' }));
    await user.selectOptions(await screen.findByLabelText('Target'), 'catalog');
    const table = await screen.findByRole('table', { name: 'Audit events' });
    expect(within(table).getByText('catalog.update')).toBeInTheDocument();
    expect(within(table).getByText('catalog tasks')).toBeInTheDocument();
  });
});
