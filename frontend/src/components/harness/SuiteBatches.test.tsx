/** Suite batches: a router runs the picked suites one after another (`SuiteBatches.tsx`). */
import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { jsonError, mockApi, renderApp } from '../../test/utils';
import SuiteBatchesPanel from './SuiteBatches';

afterEach(() => vi.unstubAllGlobals());

const suite = (id: number, name: string, is_builtin: boolean, case_count: number) => ({
  id,
  name,
  description: '',
  is_builtin,
  case_count,
  counts_by_category: {},
});
const SUITES = [
  suite(1, 'Starter suite', true, 22),
  suite(2, 'Starter suite - low complexity', true, 15),
  suite(3, 'Starter suite - high complexity', true, 21),
  suite(4, 'My suite', false, 2),
];

const batch = (over = {}) => ({
  id: 7,
  agent_id: 8,
  mode: 'live',
  format_prompts: true,
  status: 'running',
  error: null,
  total: 36,
  completed: 16,
  current_suite_id: 3,
  cancel_requested: false,
  suites: [
    {
      suite_id: 2,
      name: 'Starter suite - low complexity',
      cases: 15,
      run: 15,
      passed: 10,
      failed: 1,
      unscored: 4,
      errors: 0,
      accuracy: 0.9091,
    },
    {
      suite_id: 3,
      name: 'Starter suite - high complexity',
      cases: 21,
      run: 1,
      passed: 1,
      failed: 0,
      unscored: 0,
      errors: 0,
      accuracy: 1,
    },
  ],
  summary: { run: 16, passed: 11, failed: 1, unscored: 4, errors: 0, accuracy: 0.9167 },
  created_by: 'alice',
  created_at: '2026-12-15T10:00:00Z',
  finished_at: null,
  ...over,
});

describe('suite batches', () => {
  it('groups starter suites apart and runs the picked ones in the order they were picked', async () => {
    const { calls } = mockApi({
      'GET /suites': SUITES,
      'GET /harness/agents/8/batches': [],
      'POST /harness/agents/8/batches': batch({ status: 'pending', completed: 0 }),
    });
    renderApp(<SuiteBatchesPanel agentId={8} />);
    const starters = await screen.findByRole('group', { name: 'Starter suites' });
    expect(within(starters).getAllByRole('checkbox')).toHaveLength(3);
    expect(screen.getByRole('group', { name: 'Your suites' })).toBeInTheDocument();

    await userEvent.click(screen.getByRole('checkbox', { name: /high complexity/ }));
    await userEvent.click(screen.getByRole('checkbox', { name: /low complexity/ }));
    expect(screen.getByRole('button', { name: 'Run 2 batches (36 cases)' })).toBeEnabled();
    await userEvent.click(screen.getByRole('radio', { name: /Test/ }));
    await userEvent.click(screen.getByRole('button', { name: /Run 2 batches/ }));
    await waitFor(() =>
      expect(calls.find((c) => c.method === 'POST')?.body).toEqual({
        suite_ids: [3, 2],
        mode: 'test',
        format_prompts: true,
      }),
    );
    expect(await screen.findByText(/Batch run 7 started/)).toBeInTheDocument();
  });

  it('shows progress per suite, lets a running batch be cancelled and lists its cases', async () => {
    const { calls } = mockApi({
      'GET /suites': SUITES,
      'GET /harness/agents/8/batches': [batch()],
      'POST /harness/agents/8/batches/7/cancel': batch({ cancel_requested: true }),
      'GET /harness/agents/8/batches/7': {
        ...batch(),
        cases: [
          {
            id: 1,
            suite_id: 2,
            case_id: 5,
            title: 'Low - addition',
            category: 'reasoning',
            run_id: 'r1',
            turn_id: 301,
            status: 'ok',
            result: 'passed',
            score: 1,
            outcome: 'correct',
            latency_ms: 900,
            error: null,
          },
        ],
      },
    });
    renderApp(<SuiteBatchesPanel agentId={8} />);
    const rows = await screen.findByRole('table', { name: 'Batch 7 suites' });
    expect(within(rows).getByText('15/15')).toBeInTheDocument();
    expect(within(rows).getByText('running')).toBeInTheDocument();
    // one batch at a time per agent
    expect(screen.getByRole('button', { name: /Run/ })).toBeDisabled();

    await userEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    await waitFor(() =>
      expect(calls.some((c) => c.path === '/harness/agents/8/batches/7/cancel')).toBe(true),
    );
    await userEvent.click(screen.getByRole('button', { name: 'Show cases' }));
    const cases = await screen.findByRole('table', { name: 'Batch 7 cases' });
    expect(within(cases).getByText('#301')).toBeInTheDocument();
  });

  it('says why a batch could not start', async () => {
    mockApi({
      'GET /suites': SUITES,
      'GET /harness/agents/8/batches': [],
      'POST /harness/agents/8/batches': () =>
        jsonError(409, { code: 'no_staged_revision', message: 'no staged revision to test' }),
    });
    renderApp(<SuiteBatchesPanel agentId={8} />);
    await userEvent.click(await screen.findByRole('checkbox', { name: /My suite/ }));
    await userEvent.click(screen.getByRole('button', { name: /Run 1 batch/ }));
    expect(await screen.findByText(/no_staged_revision/)).toBeInTheDocument();
  });
});
