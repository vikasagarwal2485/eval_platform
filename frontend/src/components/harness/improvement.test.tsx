/** add-classifier-improvement-loop tasks 6.2-6.3: the router's improvement section - enabling with unmet
 * preconditions, the review queue, the health report, and releases with promotion and rollback. */
import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { jsonError, mockApi, renderApp } from '../../test/utils';
import ImprovementPanel from './Improvement';

afterEach(() => vi.unstubAllGlobals());

const LOOP_OFF = {
  enabled: false,
  unmet: [],
  classifier: '@classifier_model/classifier_model',
  labeller: 'gemma4:e4b',
  evaluators: ['qwen2.5:7b', 'gemma4:e4b'],
  routing: 'gemma4:e4b',
  taxonomy_hash: 'sha256:tax',
};

const item = (id: number, over = {}) => ({
  id,
  run_id: `r${id}`,
  dimension: 'intent',
  outcome: 'disagreed',
  queue_reason: 'disagreed',
  status: 'open',
  text: `request ${id}`,
  classifier: { value: 'chat', confidence: 0.97, confident: true },
  labeller: { value: 'support', confidence: 0.9 },
  catalog_version: 5,
  final_value: null,
  destination: null,
  ...over,
});

const REPORT = {
  id: 1,
  trigger: 'schedule',
  window_start: '2026-12-01T00:00:00Z',
  window_end: '2026-12-08T00:00:00Z',
  body: {
    runs: 52,
    decided_share: { intent: { turns: 52, decided: 40, share: 0.769 } },
    queue: { open: 3, resolved_in_window: 2, classifier_right: 1, labeller_right: 1 },
    suggested_build: '--extra-batches product=2',
  },
  findings: [
    {
      type: 'low_agreement',
      dimension: 'intent',
      cells: [{ intent: 'support', label: 'product', level: null }],
      message: 'intent: 12 of 30 turns the labeller placed in support/product agree',
    },
  ],
  created_at: '2026-12-08T00:00:00Z',
};

const release = (over = {}) => ({
  id: 3,
  provider: 'classifier_model',
  candidate_provider: 'classifier_candidate',
  endpoint: 'http://127.0.0.1:8766',
  version: 'sha256:v2',
  training_cutoff: '2026-12-05T00:00:00Z',
  status: 'passed',
  gates: { 'fresh_gold:intent': { result: 'met', candidate: 0.93, current: 0.9, tolerance: 0.01 } },
  recommended: { intent: 0.75 },
  catalog_version: null,
  has_frozen_gold: false,
  created_by: 'alice',
  promoted_by: null,
  affected_routers: ['classifier-router-agent-hosted', 'default-router-agent'],
  ...over,
});

function routes(over: Record<string, unknown> = {}) {
  return {
    'GET /harness/agents/8/improvement': LOOP_OFF,
    'GET /harness/agents/8/improvement/queue': [],
    'GET /harness/agents/8/improvement/reports': [],
    'GET /harness/agents/8/releases': [],
    ...over,
  };
}

describe('the improvement loop', () => {
  it('lists every unmet precondition when enabling is refused', async () => {
    const { calls } = mockApi(
      routes({
        'PUT /harness/agents/8/improvement': () =>
          jsonError(422, {
            code: 'preconditions_unmet',
            message: 'x',
            unmet: [
              {
                condition: 'labeller_gates',
                message:
                  "'gemma4:e4b' misses the labeller gates: intent_macro_f1 0.79 (needs 0.85)",
              },
              {
                condition: 'labeller_not_evaluator',
                message: "the labeller must be one of the router's evaluators (qwen2.5:7b)",
              },
            ],
          }),
      }),
    );
    renderApp(<ImprovementPanel agentId={8} />);
    await userEvent.click(await screen.findByRole('button', { name: 'Enable' }));
    const unmet = await screen.findByRole('list', { name: 'Unmet conditions' });
    expect(within(unmet).getByText(/intent_macro_f1 0.79 \(needs 0.85\)/)).toBeInTheDocument();
    expect(within(unmet).getByText(/one of the router's evaluators/)).toBeInTheDocument();
    expect(calls.find((c) => c.method === 'PUT')?.body).toEqual({
      enabled: true,
      schedule_days: 7,
      audit_rate: 0.02,
      max_classification: 'confidential',
    });
  });

  it("enables with the labeller chosen among the router's evaluators", async () => {
    const { calls } = mockApi(
      routes({ 'PUT /harness/agents/8/improvement': { enabled: true, labeller: 'gemma4:e4b' } }),
    );
    renderApp(<ImprovementPanel agentId={8} />);
    await userEvent.selectOptions(await screen.findByLabelText('Labeller'), 'gemma4:e4b');
    await userEvent.click(screen.getByRole('button', { name: 'Enable' }));
    await screen.findByRole('button', { name: 'Enable' });
    expect(calls.find((c) => c.method === 'PUT')?.body).toMatchObject({
      enabled: true,
      labeller: 'gemma4:e4b',
    });
  });

  it('shows the labeller next to the classifier', async () => {
    mockApi(routes());
    renderApp(<ImprovementPanel agentId={8} />);
    expect(await screen.findByText('@classifier_model/classifier_model')).toBeInTheDocument();
    expect(screen.getAllByText('gemma4:e4b').length).toBeGreaterThan(0);
  });
});

describe('the review queue', () => {
  it('resolves an item with the chosen destination', async () => {
    const { calls } = mockApi(
      routes({
        'GET /harness/agents/8/improvement/queue': [item(1), item(2, { queue_reason: 'audit' })],
        'POST /harness/agents/8/improvement/queue/1': item(1, { status: 'resolved' }),
      }),
    );
    renderApp(<ImprovementPanel agentId={8} />);
    const table = await screen.findByRole('table', { name: 'Review queue' });
    expect(within(table).getByText('audit')).toBeInTheDocument();
    await userEvent.selectOptions(screen.getByLabelText('Destination for item 1'), 'gold');
    await userEvent.click(within(table).getAllByRole('button', { name: 'Labeller right' })[0]);
    await waitFor(() =>
      expect(calls.find((c) => c.path === '/harness/agents/8/improvement/queue/1')?.body).toEqual({
        action: 'accept_labeller',
        destination: 'gold',
      }),
    );
  });
});

describe('the health report', () => {
  it('shows findings and the suggested targeted build', async () => {
    mockApi(routes({ 'GET /harness/agents/8/improvement/reports': [REPORT] }));
    renderApp(<ImprovementPanel agentId={8} />);
    const findings = await screen.findByRole('list', { name: 'Findings' });
    expect(within(findings).getByText(/12 of 30 turns/)).toBeInTheDocument();
    expect(screen.getByText('--extra-batches product=2')).toBeInTheDocument();
  });

  it('says what each report covers, keeps earlier ones a pick away, and opens a new one', async () => {
    const scheduled = {
      ...REPORT,
      id: 2,
      trigger: 'schedule',
      window_start: '2026-12-07T10:58:00',
      window_end: '2026-12-14T10:58:00',
      body: { ...REPORT.body, runs: 2 },
    };
    const manual = {
      ...scheduled,
      id: 3,
      trigger: 'manual',
      window_start: '2026-12-07T11:28:00',
      window_end: '2026-12-14T11:28:00',
      body: { ...REPORT.body, runs: 5 },
    };
    let reports = [scheduled];
    mockApi(
      routes({
        'GET /harness/agents/8/improvement/reports': () => reports,
        'POST /harness/agents/8/improvement/reports': () => {
          reports = [manual, scheduled];
          return manual;
        },
      }),
    );
    renderApp(<ImprovementPanel agentId={8} />);
    expect(await screen.findByLabelText('Report window')).toHaveTextContent(
      /Scheduled · .* – .* · 2 routed run\(s\)/,
    );
    expect(screen.queryByLabelText('Report')).not.toBeInTheDocument(); // one report: nothing to pick

    await userEvent.click(screen.getByRole('button', { name: 'Report now' }));
    await waitFor(() =>
      expect(screen.getByLabelText('Report window')).toHaveTextContent(
        /On demand · .* 5 routed run/,
      ),
    );
    await userEvent.selectOptions(screen.getByLabelText('Report'), '2');
    expect(screen.getByLabelText('Report window')).toHaveTextContent(/Scheduled · .* 2 routed run/);
  });
});

describe('classifier releases', () => {
  it('promotes a passed release with edited thresholds after naming every affected router', async () => {
    const { calls } = mockApi(
      routes({
        'GET /harness/agents/8/releases': [release()],
        'POST /harness/agents/8/releases/3/promote': {
          ...release({ status: 'promoted' }),
          routers: [],
        },
      }),
    );
    renderApp(<ImprovementPanel agentId={8} />);
    const field = await screen.findByLabelText('intent min_confidence');
    await userEvent.clear(field);
    await userEvent.type(field, '0.8');
    await userEvent.click(screen.getByRole('button', { name: 'Promote...' }));
    expect(
      screen.getByText(/classifier-router-agent-hosted, default-router-agent/),
    ).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: 'Confirm promotion' }));
    await waitFor(() =>
      expect(calls.find((c) => c.path === '/harness/agents/8/releases/3/promote')?.body).toEqual({
        thresholds: { intent: 0.8 },
      }),
    );
  });

  it('offers no promotion for a failed release, and rollback once one is promoted', async () => {
    const { calls } = mockApi(
      routes({
        'GET /harness/agents/8/releases': [
          release({ id: 4, status: 'failed' }),
          release({ id: 2, status: 'promoted' }),
        ],
        'POST /harness/agents/8/releases/rollback': { catalog_version: 7 },
      }),
    );
    renderApp(<ImprovementPanel agentId={8} />);
    await screen.findByRole('list', { name: 'Releases' });
    expect(screen.queryByRole('button', { name: 'Promote...' })).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: 'Roll back' }));
    await waitFor(() =>
      expect(calls.some((c) => c.path === '/harness/agents/8/releases/rollback')).toBe(true),
    );
  });
});

describe('evaluating a release on fresh or frozen gold', () => {
  it('evaluates on the chosen basis, frozen gold only once a report is attached', async () => {
    const { calls } = mockApi(
      routes({
        'GET /harness/agents/8/releases': [
          release({ status: 'registered', has_frozen_gold: false }),
        ],
        'POST /harness/agents/8/releases/3/evaluate': release({ status: 'insufficient' }),
      }),
    );
    renderApp(<ImprovementPanel agentId={8} />);
    const basis = await screen.findByLabelText('Evaluate on');
    expect(basis).toHaveValue('fresh_gold');
    expect(within(basis).getByRole('option', { name: /Frozen gold/ })).toBeDisabled();
    await userEvent.selectOptions(basis, 'both');
    await userEvent.click(screen.getByRole('button', { name: 'Evaluate' }));
    await waitFor(() =>
      expect(calls.find((c) => c.path.endsWith('/evaluate'))?.body).toEqual({ basis: 'both' }),
    );
  });

  it('attaches the candidate and current classifier reports from JSON files', async () => {
    const { calls } = mockApi(
      routes({
        'GET /harness/agents/8/releases': [
          release({ status: 'registered', has_frozen_gold: false }),
        ],
        'PUT /harness/agents/8/releases/3/frozen-gold': release({ has_frozen_gold: true }),
      }),
    );
    renderApp(<ImprovementPanel agentId={8} />);
    const cand = new File([JSON.stringify({ backends: { classifier: { x: 1 } } })], 'cand.json', {
      type: 'application/json',
    });
    const base = new File([JSON.stringify({ backends: { classifier: { x: 2 } } })], 'base.json', {
      type: 'application/json',
    });
    await userEvent.upload(await screen.findByLabelText('Candidate report'), cand);
    await userEvent.upload(screen.getByLabelText('Current classifier report'), base);
    await userEvent.click(screen.getByRole('button', { name: 'Attach reports' }));
    await waitFor(() =>
      expect(calls.find((c) => c.method === 'PUT')?.body).toEqual({
        frozen_gold: { backends: { classifier: { x: 1 } } },
        baseline_frozen_gold: { backends: { classifier: { x: 2 } } },
      }),
    );
  });

  it('names the time zone the training cut-off is entered in', async () => {
    mockApi(routes({}));
    renderApp(<ImprovementPanel agentId={8} />);
    const tz = Intl.DateTimeFormat().resolvedOptions().timeZone;
    expect(await screen.findByLabelText(`Training cut-off (${tz})`)).toBeInTheDocument();
  });
});

describe('section order', () => {
  it('shows classifier health before the review queue, then releases (as harness/README.md describes them)', async () => {
    mockApi(routes({}));
    renderApp(<ImprovementPanel agentId={8} />);
    await screen.findByRole('heading', { name: 'Classifier health' });
    const order = screen
      .getAllByRole('heading', { level: 2 })
      .map((h) => h.textContent)
      .filter((t) =>
        ['Classifier health', 'Review queue', 'Classifier releases'].includes(t ?? ''),
      );
    expect(order).toEqual(['Classifier health', 'Review queue', 'Classifier releases']);
  });
});
