/** add-harness-task-catalog tasks 10.2-10.4: the catalog editor on the Harness page, a run's routing signal, and the
 * classifier agreement and export panel. */
import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { jsonError, mockApi, renderApp } from '../../test/utils';
import HarnessPage from '../../pages/HarnessPage';
import { AgreementPanel, RoutingSignalView } from './Catalog';
import type { RoutingRecord } from '../../api/harness';

afterEach(() => vi.unstubAllGlobals());

const CURRENT = {
  name: 'tasks',
  version: 1,
  hash: 'a'.repeat(64),
  updated_by: 'seed',
  updated_at: '2026-01-01T00:00:00Z',
  document: { name: 'tasks' },
  document_yaml: 'apiVersion: harness/v1\nkind: TaskCatalog\nname: tasks\n',
};

const IMPACT = [
  {
    agent_id: 9,
    agent: 'default-router-agent',
    revision: 2,
    problems: [
      "the catalog can route to kind 'writer', but no hosted hand-off target has that kind",
    ],
  },
];

function setup(routes: Record<string, unknown> = {}) {
  const api = mockApi({
    'GET /harness/connectors': [],
    'GET /harness/catalog/tasks': CURRENT,
    'GET /harness/catalog/tasks/versions': [{ ...CURRENT, document: undefined }],
    'GET /harness/audit?target_type=catalog': [],
    ...routes,
  });
  renderApp(<HarnessPage />);
  return { ...api, user: userEvent.setup() };
}

// ------------------------------------------------------------------ 10.2 catalog editor
describe('task catalog', () => {
  it('shows who changed the catalog, including routers an accepted change stranded', async () => {
    const { user } = setup({
      'GET /harness/audit?target_type=catalog': [
        {
          id: 2,
          ts: '2026-01-02T00:00:00Z',
          actor: 'alice',
          action: 'catalog.update',
          target_type: 'catalog',
          target_id: 'tasks',
          details: {
            version: 2,
            previous_version: 1,
            impact_accepted: true,
            impacted_agents: [{ agent: 'default-router-agent', revision: 4 }],
          },
        },
        {
          id: 1,
          ts: '2026-01-01T00:00:00Z',
          actor: 'seed',
          action: 'catalog.seed',
          target_type: 'catalog',
          target_id: 'tasks',
          details: { version: 1 },
        },
      ],
    });
    await user.click(await screen.findByRole('tab', { name: 'Task catalog' }));
    const log = await screen.findByRole('region', { name: 'Catalog audit log' });
    expect(log).toHaveTextContent('alice catalog.update - version 1 -> 2');
    expect(log).toHaveTextContent('impact accepted: default-router-agent r4');
    expect(log).toHaveTextContent('seed catalog.seed - version 1');
  });

  it('shows the current version and history, validates and saves a new version', async () => {
    const { user, calls } = setup({
      'POST /harness/catalog/tasks/validate': { ok: true, errors: [], hash: 'b', impact: [] },
      'PUT /harness/catalog/tasks': { ...CURRENT, version: 2, created: true, impact: [] },
    });
    await user.click(await screen.findByRole('tab', { name: 'Task catalog' }));
    const form = await screen.findByRole('form', { name: 'Task catalog' });
    expect(within(form).getByText('version 1')).toBeInTheDocument();
    expect(screen.getByRole('region', { name: 'Catalog versions' })).toHaveTextContent('version 1');
    const editor = screen.getByLabelText('Task catalog YAML');
    await user.type(editor, 'description: edited');
    await user.click(screen.getByRole('button', { name: 'Validate' }));
    expect(await screen.findByText(/no catalog router is affected/)).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Save new version' }));
    await waitFor(() => expect(calls.some((c) => c.method === 'PUT')).toBe(true));
    const put = calls.find((c) => c.method === 'PUT')!;
    expect(put.body.accept_impact).toBe(false);
    expect(put.body.catalog).toContain('description: edited');
  });

  it('lists validation errors with their paths', async () => {
    const { user } = setup({
      'PUT /harness/catalog/tasks': () =>
        jsonError(422, {
          code: 'invalid_catalog',
          message: 'the catalog is not valid',
          errors: [
            {
              path: 'difficulty.bands',
              message: 'the bands leave [0.5, 1] uncovered',
              rule: 'bands',
            },
          ],
        }),
    });
    await user.click(await screen.findByRole('tab', { name: 'Task catalog' }));
    await user.type(await screen.findByLabelText('Task catalog YAML'), 'x');
    await user.click(screen.getByRole('button', { name: 'Save new version' }));
    const list = await screen.findByRole('list', { name: 'Spec problems' });
    expect(within(list).getByText('difficulty.bands')).toBeInTheDocument();
  });

  it('shows the impact on routers and can save anyway', async () => {
    let attempts = 0;
    const { user, calls } = setup({
      'PUT /harness/catalog/tasks': () =>
        attempts++ === 0
          ? jsonError(409, { code: 'catalog_impact', message: 'blocked', impact: IMPACT })
          : { ...CURRENT, version: 2, created: true, impact: IMPACT },
    });
    await user.click(await screen.findByRole('tab', { name: 'Task catalog' }));
    await user.type(await screen.findByLabelText('Task catalog YAML'), 'x');
    await user.click(screen.getByRole('button', { name: 'Save new version' }));
    const impact = await screen.findByRole('list', { name: 'Catalog impact' });
    expect(impact).toHaveTextContent('default-router-agent (revision 2)');
    await user.click(screen.getByRole('button', { name: 'Save anyway (accept impact)' }));
    await waitFor(() => expect(calls.filter((c) => c.method === 'PUT')).toHaveLength(2));
    expect(calls.filter((c) => c.method === 'PUT')[1].body.accept_impact).toBe(true);
  });
});

// ------------------------------------------------------------------ 10.3 a run's routing signal
const LOCAL = '@classifier_model/classifier_model';
const head = (h: string, label: string) => ({
  method: 'classifier_head' as const,
  step: 'classify',
  model: LOCAL,
  head: h,
  label,
});
const estimate = {
  method: 'llm_estimate' as const,
  step: 'complete',
  model: 'qwen3:8b',
  tool: 'route_request',
};

const RECORD: RoutingRecord = {
  signal: {
    guards: { spam: { triggered: false, confidence: 0.97, producer: head('spam', 'ham') } },
    intent: { value: 'qa', confidence: null, producer: estimate },
    domain: { value: 'sports', confidence: 0.9, producer: head('ag_news', 'Sports') },
    difficulty: {
      value: 0.42,
      band: 'moderate',
      confidence: null,
      producer: { method: 'heuristic', step: 'fallback' },
    },
    discarded: [{ dimension: 'difficulty', value: 0, reason: 'no_confidence', producer: estimate }],
    unmapped: [],
  },
  shadow: {
    classifier: LOCAL,
    signal: {
      guards: {},
      intent: null,
      domain: { value: 'world', confidence: 0.7, producer: head('ag_news', 'World') },
      difficulty: null,
      discarded: [],
      unmapped: [],
    },
  },
  decision: {
    action: 'handoff',
    intent: 'qa',
    domain: 'sports',
    band: 'simple',
    catalog_kind: 'qa',
    routed_kind: 'chatbot',
    target_agent: 'chatbot-tiered',
  },
  catalog: { name: 'tasks', version: 3, hash: 'h' },
  prompt_hash: 'p',
  classifier: '@azure-openai/gpt-4o-mini',
};

describe('routing signal', () => {
  it('shows each dimension with its source and confidence, the decision and the catalog version', () => {
    renderApp(<RoutingSignalView record={RECORD} />);
    const view = screen.getByRole('region', { name: 'Routing signal' });
    expect(within(view).getByText('Decision').nextSibling).toHaveTextContent(
      'handed to chatbot-tiered (chatbot <- qa)',
    );
    expect(within(view).getByText('Catalog').nextSibling).toHaveTextContent('tasks v3');
    const rows = within(screen.getByRole('table', { name: 'Signal' }))
      .getAllByRole('row')
      .slice(1);
    expect(rows.map((r) => r.textContent)).toEqual([
      `guard spamclearclassifier head · spam=ham · ${LOCAL}97%`,
      'intentqaLLM estimate · qwen3:8b',
      `domainsportsclassifier head · ag_news=Sports · ${LOCAL}90%`,
      'difficulty0.42 (moderate)heuristic',
    ]);
    const discarded = within(screen.getByRole('table', { name: 'Discarded signal' }))
      .getAllByRole('row')
      .slice(1);
    expect(discarded.map((r) => r.textContent)).toEqual([
      'difficulty0no confidenceLLM estimate · qwen3:8b—',
    ]);
    expect(view).not.toHaveTextContent('routing call');
    const shadow = within(screen.getByRole('table', { name: 'Shadow signal' })).getAllByRole('row');
    expect(shadow.map((r) => r.textContent)).toContain(
      `domainworldclassifier head · ag_news=World · ${LOCAL}70%`,
    );
  });

  it('explains a short-circuit and a skipped shadow', () => {
    renderApp(
      <RoutingSignalView
        record={{
          ...RECORD,
          decision: { action: 'short_circuit', guard: 'spam' },
          shadow: { classifier: 'x', skipped: 'budget: model-call budget exhausted' },
        }}
      />,
    );
    expect(screen.getByText(/short-circuited by guard spam/)).toBeInTheDocument();
    expect(screen.getByText('skipped')).toBeInTheDocument();
    expect(screen.getByText(/model-call budget exhausted/)).toBeInTheDocument();
  });
});

// ------------------------------------------------------------------ 10.4 agreement and export
describe('agreement panel', () => {
  it('shows agreement per dimension, uncovered dimensions and the disagreements', async () => {
    mockApi({
      'GET /harness/agents/9/routing/agreement': {
        window: '7d',
        runs: 200,
        classifier: '@azure-openai/gpt-4o-mini',
        shadow: '@classifier_model/classifier_model',
        dimensions: {
          domain: {
            compared: 200,
            agreed: 162,
            not_covered: 0,
            agreement: 0.81,
            covered: true,
            confusion: { sports: { sports: 162, world: 38 } },
          },
          intent: {
            compared: 0,
            agreed: 0,
            not_covered: 200,
            agreement: null,
            covered: false,
            confusion: {},
          },
        },
      },
    });
    renderApp(<AgreementPanel agentId={9} />);
    const table = await screen.findByRole('table', { name: 'Agreement by dimension' });
    const rows = within(table).getAllByRole('row').slice(1);
    expect(rows[0]).toHaveTextContent('domain81%200sports -> world: 38');
    expect(rows[1]).toHaveTextContent('intentnot covered0 (+200 not covered)');
    const link = screen.getByRole('link', { name: 'Export labelled dataset (JSONL)' });
    expect(link).toHaveAttribute(
      'href',
      '/api/harness/agents/9/routing/export?window=7d&method=llm_classification',
    );
    const user = userEvent.setup();
    await user.type(screen.getByLabelText('Model (optional)'), '@azure-openai/gpt-4o-mini');
    expect(link).toHaveAttribute(
      'href',
      '/api/harness/agents/9/routing/export?window=7d&method=llm_classification&model=%40azure-openai%2Fgpt-4o-mini',
    );
    await user.selectOptions(screen.getByLabelText('Labels produced by'), 'any');
    expect(link.getAttribute('href')).toContain('method=any');
  });

  it('explains how to start measuring when there is no shadow', async () => {
    mockApi({
      'GET /harness/agents/9/routing/agreement': {
        window: '7d',
        runs: 0,
        classifier: null,
        shadow: null,
        dimensions: {},
      },
    });
    renderApp(<AgreementPanel agentId={9} />);
    expect(await screen.findByText('No shadowed runs yet')).toBeInTheDocument();
  });

  it('is not shown for a router without a shadow (the improvement loop checks it instead)', async () => {
    const api = mockApi({
      'GET /harness/agents/9/routing/agreement': {
        window: '7d',
        runs: 0,
        classifier: null,
        shadow: null,
        dimensions: {},
        shadow_configured: false,
      },
    });
    renderApp(<AgreementPanel agentId={9} />);
    await waitFor(() => expect(api.calls.length).toBe(1));
    await waitFor(() =>
      expect(
        screen.queryByRole('heading', { name: 'Classifier agreement' }),
      ).not.toBeInTheDocument(),
    );
    expect(screen.queryByText('No shadowed runs yet')).not.toBeInTheDocument();
  });
});
