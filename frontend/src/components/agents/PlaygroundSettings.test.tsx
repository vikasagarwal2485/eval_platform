import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render as rtlRender, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import type { ReactElement } from 'react';
import { FakeEventSource } from '../../test/fakeEventSource';
import { mockApi } from '../../test/utils';
import type { Agent } from '../../api/types';
import { ConfirmProvider } from '../ConfirmDialog';
import { ToastProvider } from '../Toast';
import PlaygroundSettings from './PlaygroundSettings';

beforeEach(() => {
  FakeEventSource.instances = [];
  vi.stubGlobal('EventSource', FakeEventSource);
});
afterEach(() => {
  vi.unstubAllGlobals();
  FakeEventSource.instances = [];
});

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

const CATALOG = [
  {
    id: 'chatbot',
    kind: 'chatbot',
    description: 'A single-call chatbot',
    task_slots: ['default'],
    accepts: [],
  },
  {
    id: 'reasoning',
    kind: 'reasoning',
    description: 'A multi-step reasoning pipeline',
    task_slots: ['classification', 'reasoning', 'generation'],
    accepts: [],
  },
  {
    id: 'router',
    kind: 'router',
    description: 'A classifier-router orchestrator',
    task_slots: ['routing'],
    accepts: [],
  },
];

function agent(overrides: Partial<Agent> = {}): Agent {
  return {
    id: 1,
    name: 'demo-chatbot',
    kind: 'chatbot',
    declared_models: { default: 'author:1' },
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
    ...overrides,
  };
}

function setup(routes: Record<string, unknown> = {}, a: Agent = agent()) {
  const api = mockApi({
    'GET /agents/catalog': CATALOG,
    ...routes,
  });
  render(<PlaygroundSettings agent={a} />);
  return { ...api, user: userEvent.setup() };
}

describe('PlaygroundSettings (the Settings section that lets the Test console spawn an agent)', () => {
  it('shows an error state when the catalog fails to load', async () => {
    mockApi({ 'GET /agents/catalog': () => new Response('', { status: 500 }) });
    render(<PlaygroundSettings agent={agent()} />);
    expect(await screen.findByText(/Could not load the agent catalog/i)).toBeInTheDocument();
  });

  it('offers the matching flavors when the agent is not yet enabled', async () => {
    setup({}, agent({ playground_eligible: false }));
    const flavor = await screen.findByLabelText('Flavor');
    expect(
      within(flavor)
        .getAllByRole('option')
        .map((o) => o.textContent),
    ).toEqual(['Select a flavor…', 'chatbot — A single-call chatbot']);
    expect(screen.getByRole('button', { name: 'Enable Playground' })).toBeDisabled();
    expect(screen.getByRole('link', { name: 'Test console' })).toHaveAttribute(
      'href',
      '/agents/1?tab=console',
    );
  });

  it('says so when no catalog flavor matches the agent kind', async () => {
    setup({ 'GET /agents/catalog': [] }, agent({ playground_eligible: false }));
    expect(await screen.findByText(/No catalog flavor matches/)).toBeInTheDocument();
  });

  it('enables the Playground and shows the one-time token', async () => {
    const { user, calls } = setup(
      {
        'POST /agents/1/playground/enable': {
          ...agent({ playground_eligible: true, flavor: 'chatbot' }),
          token: 'RAW-TOK',
        },
      },
      agent({ playground_eligible: false }),
    );
    await user.selectOptions(await screen.findByLabelText('Flavor'), 'chatbot');
    await user.click(screen.getByRole('button', { name: 'Enable Playground' }));
    expect(await screen.findByText('RAW-TOK')).toBeInTheDocument();
    expect(calls.some((c) => c.path === '/agents/1/playground/enable')).toBe(true);
  });

  it('shows an enabled agent with its flavor and credentials, and no spawn form', async () => {
    setup(
      {},
      agent({
        playground_eligible: true,
        flavor: 'chatbot',
        playground_gateway_key_configured: true,
      }),
    );
    expect(await screen.findByText('enabled · chatbot')).toBeInTheDocument();
    expect(screen.getByText('configured')).toHaveClass('badge', 'good');
    expect(screen.queryByLabelText('Task')).not.toBeInTheDocument();
  });

  it('warns when a router agent has no hand-off target configured', async () => {
    setup(
      {},
      agent({
        kind: 'router',
        playground_eligible: true,
        flavor: 'router',
        playground_gateway_key_configured: true,
        handoff_agent_names: [],
      }),
    );
    expect(await screen.findByText(/no hand-off agents configured/i)).toBeInTheDocument();
  });

  it('warns when no gateway virtual key is stored for a gateway-routed flavor', async () => {
    setup(
      {},
      agent({
        kind: 'reasoning',
        playground_eligible: true,
        flavor: 'reasoning',
        playground_gateway_key_configured: false,
      }),
    );
    expect(await screen.findByText(/No gateway virtual key is stored/i)).toBeInTheDocument();
  });

  it('disables the Playground when confirmed', async () => {
    const { user, calls } = setup(
      { 'POST /agents/1/playground/disable': agent({ playground_eligible: false }) },
      agent({
        playground_eligible: true,
        flavor: 'chatbot',
        playground_gateway_key_configured: true,
      }),
    );
    await user.click(await screen.findByRole('button', { name: 'Disable Playground' }));
    await user.click(
      within(await screen.findByRole('dialog')).getByRole('button', { name: 'Disable' }),
    );
    expect(calls.some((c) => c.path === '/agents/1/playground/disable')).toBe(true);
  });
});
