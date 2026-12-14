import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render as rtlRender, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import type { ReactElement } from 'react';
import { jsonError, mockApi } from '../../test/utils';
import type { Agent } from '../../api/types';
import { ConfirmProvider } from '../ConfirmDialog';
import { ToastProvider } from '../Toast';
import AgentSettingsPanel from './AgentSettingsPanel';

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

function agent(overrides: Partial<Agent> = {}): Agent {
  return {
    id: 1,
    name: 'chatbot-agent-hosted',
    kind: 'chatbot',
    declared_models: { default: 'qwen3:8b' },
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

describe('AgentSettingsPanel', () => {
  it('shows a hosted agent’s spec-managed fields read-only and saves only evaluation settings', async () => {
    const a = agent({ runtime: 'hosted' });
    const api = mockApi({ 'GET /models': [], 'GET /agents': [a], 'PATCH /agents/1': a });
    render(<AgentSettingsPanel agent={a} />);

    expect(screen.queryByLabelText('Kind')).not.toBeInTheDocument();
    expect(screen.getByText('default: qwen3:8b')).toBeInTheDocument();
    expect(screen.getByText(/active spec revision/)).toBeInTheDocument();

    await userEvent.setup().click(screen.getAllByRole('button', { name: 'Save settings' })[0]);
    await waitFor(() => expect(api.calls.some((c) => c.method === 'PATCH')).toBe(true));
    const body = api.calls.find((c) => c.method === 'PATCH')!.body;
    expect(body).toHaveProperty('eval_config');
    expect(body).not.toHaveProperty('kind');
    expect(body).not.toHaveProperty('declared_models');
    expect(body).not.toHaveProperty('handoff_agent_names');
  });

  it('still sends kind, declared models and hand-offs for an external agent', async () => {
    const a = agent({ name: 'script-bot' });
    const api = mockApi({ 'GET /models': [], 'GET /agents': [a], 'PATCH /agents/1': a });
    render(<AgentSettingsPanel agent={a} />);

    expect(screen.getByLabelText('Kind')).toBeInTheDocument();
    await userEvent.setup().click(screen.getAllByRole('button', { name: 'Save settings' })[0]);
    await waitFor(() => expect(api.calls.some((c) => c.method === 'PATCH')).toBe(true));
    const body = api.calls.find((c) => c.method === 'PATCH')!.body;
    expect(body).toMatchObject({
      kind: 'chatbot',
      declared_models: { default: 'qwen3:8b' },
      handoff_agent_names: [],
    });
  });

  it('confirms a saved change with a toast', async () => {
    const a = agent();
    mockApi({
      'GET /models': [],
      'GET /agents': [a],
      'PATCH /agents/1': a,
      'POST /agents/1/pause': { ...a, status: 'paused' },
    });
    render(<AgentSettingsPanel agent={a} />);
    expect(screen.queryByText(/Settings saved/)).not.toBeInTheDocument();

    const user = userEvent.setup();
    await user.click(screen.getAllByRole('button', { name: 'Save settings' })[0]);
    expect(await screen.findByText('Settings saved for chatbot-agent-hosted.')).toHaveAttribute(
      'role',
      'status',
    );
    await user.click(screen.getByRole('button', { name: 'Pause' }));
    expect(await screen.findByText('chatbot-agent-hosted paused.')).toBeInTheDocument();
  });

  it('shows no success toast when the save is refused', async () => {
    const a = agent();
    mockApi({
      'GET /models': [],
      'GET /agents': [a],
      'PATCH /agents/1': () =>
        jsonError(422, { code: 'invalid_settings', message: 'evaluators are the same model' }),
    });
    render(<AgentSettingsPanel agent={a} />);
    await userEvent.setup().click(screen.getAllByRole('button', { name: 'Save settings' })[0]);
    expect(await screen.findByText('Could not save settings.')).toBeInTheDocument();
    expect(screen.queryByText(/Settings saved/)).not.toBeInTheDocument();
  });
});
