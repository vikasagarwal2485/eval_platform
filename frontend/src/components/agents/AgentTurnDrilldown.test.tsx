import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render as rtlRender, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import type { ReactElement } from 'react';
import type { AgentSpan, AgentTurnDetail } from '../../api/types';
import { MemoryRouter } from 'react-router-dom';
import { mockApi } from '../../test/utils';
import AgentTurnDrilldown from './AgentTurnDrilldown';

function render(ui: ReactElement) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  return rtlRender(<QueryClientProvider client={qc}>{ui}</QueryClientProvider>);
}

function turn(overrides: Partial<AgentTurnDetail> = {}): AgentTurnDetail {
  return {
    id: 1,
    external_id: 't1',
    session_id: 's1',
    seq: 0,
    status: 'ok',
    input: 'hi',
    output: 'hello there',
    reference: null,
    system_prompt: null,
    error: null,
    models: ['qwen3:8b'],
    models_unknown: false,
    truncated: false,
    latency_ms: 120,
    prompt_tokens: 10,
    completion_tokens: 5,
    cost: null,
    trace_id: null,
    started_at: '2026-01-01T00:00:00Z',
    ended_at: '2026-01-01T00:00:01Z',
    latest_evaluation: null,
    spans: [],
    evaluations: [],
    ...overrides,
  };
}

const legacySpan: AgentSpan = {
  id: 1,
  kind: 'llm',
  model: 'qwen3:8b',
  name: null,
  input: {},
  output: 'legacy span output',
  thinking: null,
  error: null,
  started_at: null,
  ended_at: null,
  latency_ms: 80,
  ttft_ms: null,
  prompt_tokens: 10,
  completion_tokens: 5,
};

describe('add-agent-playground: system prompt', () => {
  it('shows the system prompt in its own collapsible section when the turn has one', () => {
    render(<AgentTurnDrilldown agentId={1} turn={turn({ system_prompt: 'be terse' })} />);
    expect(screen.getByText('System prompt')).toBeInTheDocument(); // the <summary> toggle
    expect(screen.getByText('be terse')).toBeInTheDocument();
  });

  it('omits the section entirely when the turn had no system prompt', () => {
    render(<AgentTurnDrilldown agentId={1} turn={turn({ system_prompt: null })} />);
    expect(screen.queryByText('System prompt')).not.toBeInTheDocument();
  });
});

describe('add-otel-tracing 8.3: agent turn drill-down', () => {
  it('shows the live span tree when the turn has a trace_id', async () => {
    const traceId = 'c'.repeat(32);
    mockApi({
      [`GET /traces/${traceId}`]: {
        batches: [
          {
            scopeSpans: [
              {
                spans: [
                  {
                    traceId: 'x',
                    spanId: 's1',
                    name: 'gen_ai.chat',
                    startTimeUnixNano: '0',
                    endTimeUnixNano: '1',
                    attributes: [],
                  },
                ],
              },
            ],
          },
        ],
      },
    });
    render(<AgentTurnDrilldown agentId={1} turn={turn({ trace_id: traceId })} />);
    const user = userEvent.setup();
    await user.click(screen.getByText('Trace'));
    expect(await screen.findByText('gen_ai.chat')).toBeInTheDocument();
    expect(screen.queryByText(/recorded before live tracing/i)).not.toBeInTheDocument();
  });

  it('falls back to showing legacy spans when there is no trace_id but spans were recorded', () => {
    render(<AgentTurnDrilldown agentId={1} turn={turn({ trace_id: null, spans: [legacySpan] })} />);
    expect(screen.getByText(/recorded before live tracing/i)).toBeInTheDocument();
    expect(screen.getByText('legacy span output')).toBeInTheDocument();
  });

  it('shows "no trace recorded" without hiding the rest of the turn when there is neither', async () => {
    render(<AgentTurnDrilldown agentId={1} turn={turn({ trace_id: null, spans: [] })} />);
    const user = userEvent.setup();
    await user.click(screen.getByText('Trace'));
    expect(screen.getByText(/no trace recorded/i)).toBeInTheDocument();
    expect(screen.getByText('hello there')).toBeInTheDocument(); // the turn's own output, unaffected
  });
});

describe('add-classifier-improvement-loop: a routed turn is judged twice', () => {
  const skipped = {
    id: 9,
    attempt_no: 1,
    status: 'skipped' as const,
    skip_reason: 'no_eligible_evaluator',
    evaluators: ['@ollama-main/gemma4:e4b'],
    rubric: [],
    value: null,
    detail: {},
    reference_result: null,
    created_at: '2026-12-14T08:00:00Z',
    finished_at: '2026-12-14T08:00:20Z',
    excluded: [
      {
        evaluator: '@ollama-main/gemma4:e4b',
        model: 'ollama_chat/gemma4:e4b',
        steps: [{ agent: 'reasoning-agent-hosted', step: 'solve' }],
      },
    ],
  };

  it('says which model and step kept each evaluator from scoring the answer, and shows the routing check', () => {
    mockApi({});
    render(
      <AgentTurnDrilldown
        agentId={8}
        turn={turn({
          evaluations: [skipped],
          routing_check: {
            state: 'checked',
            labeller: '@ollama-main/gemma4:e4b',
            error: null,
            off_catalog: [],
            latency_ms: 9179,
            checked_at: '2026-12-14T08:06:28Z',
            dimensions: [
              {
                dimension: 'intent',
                classifier_value: 'reasoning',
                classifier_confidence: 0.9999,
                classifier_confident: true,
                labeller_value: 'reasoning',
                labeller_confidence: 1,
                outcome: 'agreed_confident',
                status: 'none',
                final_value: null,
              },
              {
                dimension: 'band',
                classifier_value: 'moderate',
                classifier_confidence: 0.556,
                classifier_confident: false,
                labeller_value: 'simple',
                labeller_confidence: 1,
                outcome: 'disagreed',
                status: 'open',
                final_value: null,
              },
            ],
          },
        })}
      />,
    );
    expect(screen.queryByText(/every one produced/)).not.toBeInTheDocument();
    expect(
      screen.getByText(/Answer not scored: every configured evaluator wrote part/),
    ).toBeInTheDocument();
    expect(screen.getByText(/used by reasoning-agent-hosted's solve step/)).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'Answer' })).toBeInTheDocument();
    const check = screen.getByRole('region', { name: 'Routing decision' });
    expect(within(check).getByText('Checked by').nextSibling).toHaveTextContent(
      '@ollama-main/gemma4:e4b',
    );
    expect(within(check).getByText('Outcome').nextSibling).toHaveTextContent('1 of 2 disagreed');
    expect(
      screen.getByRole('row', { name: /Intent reasoning \(1.00\) reasoning \(1.00\) Agreed/ }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('row', {
        name: /Difficulty moderate \(0.56\) simple \(1.00\) Disagreed · waiting for review/,
      }),
    ).toBeInTheDocument();
  });

  it('says why a routing decision was not checked', () => {
    mockApi({});
    const { rerender } = render(
      <AgentTurnDrilldown agentId={8} turn={turn({ routing_check: { state: 'off' } })} />,
    );
    expect(
      screen.getByText(/the improvement loop is not enabled for this router/),
    ).toBeInTheDocument();
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
    rerender(
      <QueryClientProvider client={qc}>
        <AgentTurnDrilldown
          agentId={8}
          turn={turn({ routing_check: { state: 'skipped', reason: 'guarded' } })}
        />
      </QueryClientProvider>,
    );
    expect(screen.getByText(/a guard answered it directly/)).toBeInTheDocument();
  });

  it('shows no routing section for a turn that was not routed', () => {
    mockApi({});
    render(<AgentTurnDrilldown agentId={1} turn={turn({ routing_check: null })} />);
    expect(screen.queryByRole('region', { name: 'Routing decision' })).not.toBeInTheDocument();
    expect(screen.queryByRole('heading', { name: 'Answer' })).not.toBeInTheDocument();
  });
});

describe('an external turn shows its governance like a hosted turn shows its run', () => {
  it('lists the turn’s decisions with their policies, its usage and its Test console run', async () => {
    mockApi({
      'GET /agents/1': { id: 1, name: 'support-agent', runtime: 'external', kind: 'chatbot' },
      'GET /agents/1/turns/1/control': {
        turn_id: 1,
        traffic: 'test',
        governance_revision: 2,
        test_run_id: 'abcdef0123456789',
        usage: { llm_calls: 2, tool_calls: 1, tokens: 900, cost: null },
        decision_counts: { redact: 1, deny: 1 },
        decisions: [
          {
            id: 7,
            runtime: 'external',
            kind: 'model',
            group: 'support-agent__default',
            decision: 'redact',
            governance_revision: 2,
            test_grant: 'valid',
            classification: 'confidential',
            policies: [
              {
                policy_id: 'request-pii',
                source: 'agent',
                decision: 'redact',
                meta: { types: ['email'] },
              },
            ],
          },
          {
            id: 8,
            runtime: 'external',
            kind: 'tool',
            group: 'kb-search.search',
            decision: 'deny',
            code: 'connector_not_allowed',
            reason: 'not in the allowlist',
            governance_revision: 2,
            test_grant: 'valid',
            classification: 'confidential',
            policies: [],
          },
        ],
      },
    });
    render(
      <MemoryRouter>
        <AgentTurnDrilldown agentId={1} turn={turn()} />
      </MemoryRouter>,
    );
    const summary = await screen.findByText(
      /External run · test traffic · revision 2 · 2 decisions/,
    );
    expect(summary).toHaveTextContent('(redact 1, deny 1)');
    await userEvent.setup().click(summary);
    const table = screen.getByRole('table', { name: 'Decisions of this turn' });
    expect(table).toHaveTextContent('request-pii (agent) redact: email');
    expect(table).toHaveTextContent('connector_not_allowed not in the allowlist');
    expect(screen.getByRole('link', { name: 'abcdef01' })).toHaveAttribute(
      'href',
      '/agents/1?tab=runs&run=abcdef0123456789',
    );
  });

  it('shows nothing of the kind for a hosted agent’s turn', async () => {
    const api = mockApi({
      'GET /agents/1': { id: 1, name: 'h', runtime: 'hosted', kind: 'chatbot' },
    });
    render(
      <MemoryRouter>
        <AgentTurnDrilldown agentId={1} turn={turn()} />
      </MemoryRouter>,
    );
    await screen.findByText('hello there');
    await new Promise((r) => setTimeout(r, 20));
    expect(api.calls.some((c) => c.path.includes('/control'))).toBe(false);
    expect(screen.queryByText(/External run/)).not.toBeInTheDocument();
  });
});
