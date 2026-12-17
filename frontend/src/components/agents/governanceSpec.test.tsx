/** add-external-agent-policy-specs tasks 9.1, 9.3 and 9.4: the Governance spec tab, the external Test console, and
 * audit-only output findings and test traffic on an agent's turns. */
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render as rtlRender, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import type { ReactElement } from 'react';
import type { Agent, AgentTurnDetail } from '../../api/types';
import { lineDiff } from '../../lib/diff';
import { mockApi } from '../../test/utils';
import { ConfirmProvider } from '../ConfirmDialog';
import { ToastProvider } from '../Toast';
import AgentTurnsPanel from './AgentTurnsPanel';
import ExternalTestConsole from './ExternalTestConsole';
import GovernanceSpecPanel from './GovernanceSpecPanel';
import { OutputFindings } from './OutputFindings';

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

function agent(over: Partial<Agent> = {}): Agent {
  return {
    id: 1,
    name: 'support-agent',
    kind: 'qa',
    declared_models: { default: 'qwen3:8b' },
    status: 'active',
    liveness: 'idle',
    token_prefix: 'abcd',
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
    governance_revisions: { active: 1, staged: 2 },
    ...over,
  };
}

const SPEC_1 = {
  apiVersion: 'harness/v1',
  kind: 'ExternalGovernanceSpec',
  data_classification: 'internal',
  enforcement_mode: 'enforce',
  policy_fallbacks: {},
  connectors: ['kb-search'],
  policies: [
    { id: 'request-pii', type: 'pii', hooks: ['pre_model', 'pre_tool'], action: 'redact' },
    { id: 'output-pii', type: 'pii', hooks: ['output'], action: 'redact' },
  ],
  budgets: { max_llm_calls: 6 },
};
const rev = (number: number, status: string, over = {}) => ({
  id: number,
  agent_id: 1,
  number,
  status,
  spec_hash: `h${number}`,
  created_at: '2026-12-16T00:00:00Z',
  created_by: 'ops',
  note: null,
  gate_result: null,
  staged_at: null,
  activated_at: status === 'active' ? '2026-12-16T00:00:00Z' : null,
  retired_at: null,
  ...over,
});

describe('Governance spec tab', () => {
  it('shows the active governance, marks output policies audit only, and stages and promotes', async () => {
    const api = mockApi({
      'GET /harness/agents/1/revisions': [rev(1, 'active'), rev(2, 'staged')],
      'GET /harness/agents/1/revisions/1': {
        ...rev(1, 'active'),
        spec: SPEC_1,
        spec_yaml: 'kind: ExternalGovernanceSpec\ndata_classification: internal\n',
      },
      'GET /harness/agents/1/revisions/2': {
        ...rev(2, 'staged'),
        spec: { ...SPEC_1, data_classification: 'confidential' },
        spec_yaml: 'kind: ExternalGovernanceSpec\ndata_classification: confidential\n',
      },
      'POST /harness/agents/1/revisions/2/promote': {
        status: 'promoted',
        revision: rev(2, 'active'),
      },
    });
    render(<GovernanceSpecPanel agent={agent()} />);
    expect(await screen.findByText('revision 1', { selector: '.badge' })).toBeInTheDocument();
    const policies = await screen.findByRole('table', { name: 'Agent policies' });
    expect(within(policies).getByText(/output · audit only/)).toBeInTheDocument();
    expect(within(policies).getByText('pre_model')).toHaveClass('badge', 'info');
    expect(screen.getByText(/cannot stop the user from seeing it/)).toBeInTheDocument();
    // a staged revision offers no gate: unstage or promote
    const user = userEvent.setup();
    await user.click(screen.getByRole('button', { name: 'Promote' }));
    await waitFor(() =>
      expect(api.calls.some((c) => c.path === '/harness/agents/1/revisions/2/promote')).toBe(true),
    );
    expect(await screen.findByText('Revision 2: promoted.')).toBeInTheDocument();
    // the two revisions compared
    const diff = await screen.findByLabelText('Revision diff');
    await waitFor(() =>
      expect(diff.querySelector('.diff-added')).toHaveTextContent('confidential'),
    );
    expect(diff.querySelector('.diff-removed')).toHaveTextContent('internal');
  });

  it('checks a draft and shows its audit-only policies before saving it', async () => {
    const api = mockApi({
      'GET /harness/agents/1/revisions': [rev(1, 'active')],
      'GET /harness/agents/1/revisions/1': {
        ...rev(1, 'active'),
        spec: SPEC_1,
        spec_yaml: 'kind: x\n',
      },
      'POST /harness/agents/1/governance-spec/validate': {
        ok: true,
        errors: [],
        audit_only_policies: ['output-pii'],
      },
      'POST /harness/agents/1/revisions': { ...rev(2, 'draft'), created: true },
    });
    render(
      <GovernanceSpecPanel agent={agent({ governance_revisions: { active: 1, staged: null } })} />,
    );
    const user = userEvent.setup();
    await user.click(await screen.findByRole('button', { name: 'Edit as new revision' }));
    expect(screen.getByText(/post_model/)).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Check' }));
    expect(await screen.findByText(/Audit only: output-pii/)).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Save as draft' }));
    await waitFor(() =>
      expect(
        api.calls.some((c) => c.method === 'POST' && c.path === '/harness/agents/1/revisions'),
      ).toBe(true),
    );
  });
});

describe('external Test console', () => {
  const TURN: AgentTurnDetail = {
    id: 77,
    external_id: 'tc-1',
    session_id: 's',
    seq: 0,
    status: 'ok',
    input: 'I am Maria, mail me at maria@xyz.com',
    output: 'Refunds take 5 business days.',
    reference: null,
    system_prompt: null,
    error: null,
    models: ['qwen3:8b'],
    models_unknown: false,
    truncated: false,
    latency_ms: 10,
    prompt_tokens: 1,
    completion_tokens: 1,
    cost: null,
    trace_id: null,
    started_at: null,
    ended_at: null,
    latest_evaluation: null,
    traffic: 'test',
    governance_revision: 2,
    governance_detail: null,
    spans: [],
    evaluations: [],
  };

  it('runs the staged revision and shows the turn with its redaction under that revision', async () => {
    const api = mockApi({
      'POST /agents/1/test-runs': {
        status: 'ok',
        revision: 'staged',
        governance_revision: 2,
        run_id: 'runabc',
        turn_ids: [77],
      },
      'GET /agents/1/turns/77': TURN,
      'GET /agents/1/control/decisions': [
        {
          id: 5,
          agent_id: 1,
          runtime: 'external',
          kind: 'model',
          turn_id: 'tc-1',
          session_id: 's',
          group: 'support-agent__default',
          model: 'qwen3:8b',
          provider: 'local',
          decision: 'redact',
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
              decision: 'redact',
              meta: { types: ['email', 'person'] },
            },
          ],
          baseline_version: 1,
          tokens: null,
          cost: null,
          governance_revision: 2,
          test_grant: 'valid',
          ts: null,
        },
      ],
    });
    render(<ExternalTestConsole agent={agent()} />);
    const user = userEvent.setup();
    expect(screen.getByLabelText(/Staged \(revision 2\)/)).toBeChecked();
    await user.type(screen.getByLabelText('Input'), 'I am Maria, mail me at maria@xyz.com');
    await user.click(screen.getByRole('button', { name: 'Run' }));
    await waitFor(() => {
      const call = api.calls.find((c) => c.path === '/agents/1/test-runs');
      expect(call?.body).toEqual({
        input: 'I am Maria, mail me at maria@xyz.com',
        revision: 'staged',
      });
    });
    const decisions = await screen.findByRole('table', { name: 'Decisions of this turn' });
    expect(await within(decisions).findByText('redact')).toBeInTheDocument();
    expect(within(decisions).getByText('grant valid')).toBeInTheDocument();
    expect(within(decisions).getByText(/email, person/)).toBeInTheDocument();
    expect(screen.getByText('test traffic')).toBeInTheDocument();
    // add-external-test-run-ledger: the result links to its recorded run
    expect(screen.getByRole('link', { name: 'Open this run' })).toHaveAttribute(
      'href',
      '/agents/1?tab=runs&run=runabc',
    );
  });

  it('sends a system prompt and skills to the script', async () => {
    const api = mockApi({
      'GET /skills': [{ id: 1, name: 'terse', description: '', instructions: 'x' }],
      'POST /agents/1/test-runs': {
        status: 'ok',
        revision: 'live',
        governance_revision: 1,
        turn_ids: [],
      },
    });
    render(
      <ExternalTestConsole agent={agent({ governance_revisions: { active: 1, staged: null } })} />,
    );
    const user = userEvent.setup();
    await user.type(screen.getByLabelText('System prompt (optional)'), 'Be brief.');
    await user.click(await screen.findByLabelText('terse'));
    await user.type(screen.getByLabelText('Input'), 'hi');
    await user.click(screen.getByRole('button', { name: 'Run' }));
    await waitFor(() =>
      expect(api.calls.find((c) => c.path === '/agents/1/test-runs')?.body).toEqual({
        input: 'hi',
        revision: 'live',
        system_prompt: 'Be brief.',
        skills: ['terse'],
      }),
    );
    expect(await screen.findByText(/it reported no turn/)).toBeInTheDocument();
  });

  it('needs the Playground first, and offers live only with nothing staged', () => {
    mockApi({});
    const { unmount } = render(
      <ExternalTestConsole agent={agent({ playground_eligible: false })} />,
    );
    expect(screen.getByText(/Enable its Playground first/)).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Settings' })).toHaveAttribute(
      'href',
      '/agents/1?tab=settings',
    );
    unmount();
    render(
      <ExternalTestConsole agent={agent({ governance_revisions: { active: 1, staged: null } })} />,
    );
    expect(screen.getByLabelText(/Staged \(none staged\)/)).toBeDisabled();
    expect(screen.getByLabelText(/Live \(revision 1\)/)).toBeChecked();
  });
});

describe('output findings and test traffic', () => {
  it('labels output findings audit only, with counts and the stored-redaction marker', () => {
    render(
      <OutputFindings
        detail={{
          output_redacted: true,
          output_findings: [
            {
              policy_id: 'output-pii',
              source: 'agent',
              action: 'redact',
              audit_only: true,
              types: ['person'],
              counts: { person: 1 },
              reason: 'redacted personal data (person)',
            },
          ],
        }}
      />,
    );
    const section = screen.getByRole('region', { name: 'Output policy findings' });
    expect(within(section).getByText('audit only')).toHaveClass('badge', 'warn');
    expect(within(section).getByText('stored answer redacted')).toBeInTheDocument();
    expect(within(section).getByText(/person 1/)).toBeInTheDocument();
  });

  it('lists Test console turns on Conversations only when test traffic is selected', async () => {
    const api = mockApi({
      'GET /agents/1/turns': (req: { path: string }) =>
        req.path.includes('traffic=test')
          ? [{ id: 9, external_id: 'tc', input: 'test input', status: 'ok', traffic: 'test' }]
          : [{ id: 8, external_id: 'live', input: 'live input', status: 'ok', traffic: 'live' }],
    });
    render(<AgentTurnsPanel agentId={1} mode="conversations" />);
    expect(await screen.findByText('live input')).toBeInTheDocument();
    await userEvent.setup().selectOptions(screen.getByLabelText('Traffic'), 'test');
    expect(await screen.findByText('test input')).toBeInTheDocument();
    expect(api.calls.some((c) => c.path === '/agents/1/turns?traffic=test')).toBe(true);
  });
});

describe('lineDiff', () => {
  it('marks added and removed lines', () => {
    expect(lineDiff('a\nb\nc', 'a\nx\nc')).toEqual([
      { kind: 'same', text: 'a' },
      { kind: 'removed', text: 'b' },
      { kind: 'added', text: 'x' },
      { kind: 'same', text: 'c' },
    ]);
  });
});
