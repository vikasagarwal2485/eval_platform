/** add-human-handoff-ledger 7.4: hand-off metrics on the Quality tab, the `handoff` decision kind filter, and hand-off
 * rows in a turn's decisions table. */
import { renderHook, screen, waitFor, within } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';
import { useAgentDecisions } from '../../api/hooks';
import type { ControlDecisionRow } from '../../api/types';
import { mockApi, renderApp } from '../../test/utils';
import AgentQualityPanel from './AgentQualityPanel';
import { TurnDecisionsTable } from './TestTurnCard';

afterEach(() => vi.unstubAllGlobals());

const SUMMARY = {
  window: '24h',
  turns: { total: 40, ok: 40 },
  quality: { mean: 0.8, evaluated: 40, below_threshold: 2, threshold: 0.5 },
  latency_ms: { p50: 100, p95: 300 },
  error_rate: 0,
  tokens: { prompt: 10, completion: 5 },
  evaluators: [],
  backlog: { pending: 0, skipped: {} },
  series: [],
};

it('shows the spec’s hand-off metrics on the Quality tab', async () => {
  mockApi({
    'GET /agents/1/summary': {
      ...SUMMARY,
      handoffs: {
        total: 4,
        denied: 0,
        rate: 0.1,
        picked_up: 3,
        median_pickup_minutes: 6,
        resolved_share: 0.25,
        info_requested_share: 0.25,
        replied_share: 0.5,
        median_reply_minutes: 42,
        no_outcome_after_7d: 1,
        score_mean: 0.75,
        scored: 4,
      },
    },
    'GET /agents/1/attention': [],
  });
  renderApp(<AgentQualityPanel agentId={1} />);
  const section = await screen.findByRole('region', { name: 'Hand-offs to a person' });
  expect(within(section).getByText('Hand-off rate').nextSibling).toHaveTextContent('10');
  expect(section).toHaveTextContent('6 min');
  expect(section).toHaveTextContent('info requested on 25');
  expect(within(section).getByText('Replied by a person').nextSibling).toHaveTextContent('50');
  expect(section).toHaveTextContent('median first reply 42 min');
  expect(section).toHaveTextContent('1 delivered hand-off has reported no outcome after 7 days');
  // the answer quality is its own figure
  expect(screen.getByText('Quality (mean)').nextSibling).toHaveTextContent('80');
});

it('shows no hand-off section when the agent made none', async () => {
  mockApi({ 'GET /agents/1/summary': SUMMARY, 'GET /agents/1/attention': [] });
  renderApp(<AgentQualityPanel agentId={1} />);
  await screen.findByText('Quality (mean)');
  expect(screen.queryByRole('region', { name: 'Hand-offs to a person' })).not.toBeInTheDocument();
});

it('filters an agent’s decisions to hand-offs', async () => {
  const { calls } = mockApi({ 'GET /agents/1/control/decisions': [] });
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={qc}>{children}</QueryClientProvider>
  );
  renderHook(() => useAgentDecisions(1, { kind: 'handoff' }), { wrapper });
  await waitFor(() => expect(calls.length).toBe(1));
  expect(calls[0].path).toContain('kind=handoff');
});

it('lists a hand-off decision with what it released and withheld', () => {
  const row: ControlDecisionRow = {
    id: 5,
    agent_id: 1,
    runtime: 'external',
    kind: 'handoff',
    turn_id: 't1',
    session_id: 's1',
    group: 'billing-support',
    model: null,
    provider: 'ticket',
    decision: 'redact',
    would_decision: null,
    mode: 'enforce',
    code: null,
    reason: '',
    classification: 'confidential',
    reasons: {},
    policies: [{ type: 'email', released: true, count: 1 }],
    baseline_version: 3,
    tokens: null,
    cost: null,
    ts: '2026-12-19T09:00:00Z',
    handoff: {
      id: 'h1',
      destination: 'billing-support',
      channel: 'ticket',
      released: ['email'],
      withheld: [{ type: 'card', by: 'destination' }],
      delivery: 'reported',
      external_ref: 'HD-1',
    },
  };
  renderApp(<TurnDecisionsTable decisions={[row]} />);
  const table = screen.getByRole('table', { name: 'Decisions of this turn' });
  expect(table).toHaveTextContent('hand-off to billing-support');
  expect(table).toHaveTextContent('released email; withheld card (destination)');
});

const ROW = {
  agent_id: 11,
  agent_name: 'help-center-qa-hosted',
  run_id: 'r',
  destination: 'billing-support',
  channel: 'ticket',
  decision: 'redact',
  delivery: 'delivered',
  replies: [],
  created_at: '2026-12-20T03:27:31',
  reason: 'duplicate charge',
  pickup_minutes: null,
  reply_minutes: null,
  waiting_minutes: null,
};

it('lists the agent’s hand-offs, the ones waiting for a person first, with links to the reply', async () => {
  mockApi({
    'GET /agents/11/summary': SUMMARY,
    'GET /agents/11/attention': [],
    'GET /agents/11/handoffs': [
      {
        ...ROW,
        id: 'h3',
        turn_id: 314,
        external_ref: 'HD-3',
        state: 'delivered',
        waiting: true,
        waiting_minutes: 125,
      },
      {
        ...ROW,
        id: 'h2',
        turn_id: 303,
        external_ref: 'HD-2',
        state: 'replied',
        waiting: false,
        pickup_minutes: 0.2,
        reply_minutes: 0.2,
        replies: [{ turn_id: 304, agent_id: 19 }],
      },
    ],
  });
  renderApp(<AgentQualityPanel agentId={11} />);
  const table = await screen.findByRole('table', { name: 'Hand-offs raised by this agent' });
  const [, waiting, replied] = within(table).getAllByRole('row');
  expect(waiting).toHaveTextContent('HD-3');
  expect(waiting).toHaveTextContent('waiting for pick-up');
  expect(waiting).toHaveTextContent('waiting 2.1 h');
  expect(replied).toHaveTextContent('replied after 12 s');
  expect(within(replied).getByRole('link', { name: 'turn #304' })).toHaveAttribute(
    'href',
    '/agents/19?tab=conversations&turn=304',
  );
  expect(within(replied).getByRole('link', { name: '#303' })).toHaveAttribute(
    'href',
    '/agents/11?tab=conversations&turn=303',
  );
  expect(screen.getByText(/1 waiting for a person, longest first/)).toBeInTheDocument();
});
