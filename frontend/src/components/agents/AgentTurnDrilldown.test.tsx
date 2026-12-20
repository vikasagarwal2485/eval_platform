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

describe('add-human-handoff-ledger 7.3: the turn’s hand-off to a person', () => {
  const handoff = (over: Record<string, unknown> = {}) => ({
    id: 'h1',
    runtime: 'hosted' as const,
    destination: 'billing-support',
    channel: 'ticket',
    reason: 'duplicate charge dispute',
    summary: 'charged twice for invoice INV-88',
    trigger: 'tool',
    decision: 'redact',
    would_decision: null,
    mode: 'harness',
    code: null,
    classification: 'confidential',
    found: { email: 1, card: 1 },
    released: ['email'],
    withheld: [{ type: 'card', by: 'destination' }],
    delivery: 'delivered',
    delivered_by: 'platform',
    delivery_error: null,
    external_ref: 'HD-10423',
    created_at: '2026-12-19T09:00:00Z',
    events: [
      {
        id: 1,
        type: 'picked_up',
        recipient_category: null,
        types: [],
        external_ref: null,
        note: null,
        ts: '2026-12-19T09:06:00Z',
      },
      {
        id: 2,
        type: 'info_requested',
        recipient_category: null,
        types: [],
        external_ref: null,
        note: 'asked for the invoice date',
        ts: '2026-12-19T09:10:00Z',
      },
    ],
    ...over,
  });
  const judged = (
    criteria: Record<string, { score: number; reason: string }>,
    notApplicable?: string[],
  ) => ({
    id: 21,
    attempt_no: 1,
    status: 'done' as const,
    skip_reason: null,
    evaluators: ['judge:1'],
    rubric: [],
    value: 0.75,
    detail: {
      judges_used: 1,
      judgements: [
        {
          judge_model: 'judge:1',
          value: 0.75,
          outcome: 'judged' as const,
          criteria,
          not_applicable: notApplicable,
        },
      ],
    },
    reference_result: null,
    created_at: '2026-12-19T09:20:00Z',
    finished_at: '2026-12-19T09:20:05Z',
  });

  function show(t: AgentTurnDetail) {
    mockApi({});
    render(
      <MemoryRouter>
        <AgentTurnDrilldown agentId={1} turn={t} />
      </MemoryRouter>,
    );
  }

  it('shows the person’s reply on the turn that raised the hand-off, linking to the customer’s conversation', () => {
    show(
      turn({
        handoffs: [
          {
            ...handoff(),
            events: [
              {
                id: 9,
                type: 'replied',
                recipient_category: null,
                types: [],
                external_ref: 'HD-2',
                note: null,
                ts: '2026-12-19T05:52:09',
                reply_turn_id: 'reply-1',
                reply: { turn_id: 304, agent_id: 19, message: 'Refunded; 3-5 business days.' },
              },
            ],
          },
        ],
      }),
    );
    const events = screen.getByRole('table', { name: 'Hand-off outcome events' });
    expect(events).toHaveTextContent('Refunded; 3-5 business days.');
    expect(within(events).getByRole('link', { name: 'turn #304' })).toHaveAttribute(
      'href',
      '/agents/19?tab=conversations&turn=304',
    );
  });

  it('shows on a router’s turn the hand-off its target raised, who raised it and the reply', () => {
    const brief = {
      id: 'h1',
      agent_id: 11,
      agent_name: 'help-center-qa-hosted',
      run_id: 'run-qa-1',
      turn_id: 303,
      destination: 'billing-support',
      channel: 'ticket',
      decision: 'redact',
      delivery: 'delivered',
      external_ref: 'HD-2',
      state: 'replied',
      replies: [{ turn_id: 304, agent_id: 1 }],
      created_at: null,
    };
    show(
      turn({
        id: 302,
        handoffs: [],
        routed_handoffs: [{ ...handoff(), raised_by: brief }],
        handoffs_to_person: [brief],
      }),
    );
    expect(screen.getByText('Turn #302')).toBeInTheDocument();
    const section = screen.getByRole('region', { name: 'Human hand-off' });
    expect(within(section).getByText('raised by help-center-qa-hosted')).toBeInTheDocument();
    expect(within(section).getByRole('link', { name: 'its turn #303' })).toHaveAttribute(
      'href',
      '/agents/11?tab=conversations&turn=303',
    );
    expect(section).toHaveTextContent('billing-support (ticket)');
    expect(screen.getByRole('link', { name: 'turn #304' })).toHaveAttribute(
      'href',
      '/agents/1?tab=conversations&turn=304',
    );
    // the router's own answer is still the one evaluated; the hand-off is judged on the target's turn
    expect(screen.queryByRole('region', { name: 'Hand-off evaluation' })).not.toBeInTheDocument();
  });

  it('shows a hosted hand-off delivered by the platform, its types and events, and its judgement', async () => {
    show(
      turn({
        handoffs: [handoff()],
        handoff_evaluations: [
          judged({
            'Escalation appropriate': { score: 5, reason: 'a billing dispute' },
            'Context sufficient': { score: 4, reason: 'names the invoice' },
          }),
        ],
      }),
    );
    const section = screen.getByRole('region', { name: 'Human hand-off' });
    expect(within(section).getByText('delivered by the platform')).toBeInTheDocument();
    expect(section).toHaveTextContent('billing-support (ticket)');
    expect(section).toHaveTextContent('HD-10423');
    const types = within(section).getByRole('table', { name: 'Personal data in the hand-off' });
    expect(within(types).getByText('email').closest('tr')).toHaveTextContent('released');
    expect(within(types).getByText('card').closest('tr')).toHaveTextContent(
      'the destination may not receive it',
    );
    const events = within(section).getByRole('table', { name: 'Hand-off outcome events' });
    expect(events).toHaveTextContent('picked up');
    expect(events).toHaveTextContent('asked for the invoice date');
    // the judgement sits next to the reported outcome, apart from the answer's evaluation
    const ev = screen.getByRole('region', { name: 'Hand-off evaluation' });
    expect(within(ev).getByText('info requested')).toBeInTheDocument();
    expect(ev).toHaveTextContent('Context sufficient');
    expect(ev).toHaveTextContent('4/5');
  });

  it('labels an external hand-off as reported by the agent', () => {
    show(
      turn({
        handoffs: [
          handoff({
            runtime: 'external',
            delivered_by: 'agent',
            delivery: 'reported',
            trigger: 'sdk',
            external_ref: 'OUTBOX-3',
            events: [],
          }),
        ],
      }),
    );
    const section = screen.getByRole('region', { name: 'Human hand-off' });
    expect(within(section).getAllByText('reported by the agent').length).toBeGreaterThan(0);
    expect(section).toHaveTextContent('OUTBOX-3');
    expect(section).toHaveTextContent('No outcome reported yet.');
    expect(screen.getByRole('region', { name: 'Hand-off evaluation' })).toHaveTextContent(
      'Not evaluated yet.',
    );
  });

  it('shows a denied hand-off as not delivered, with context sufficiency not applicable', () => {
    show(
      turn({
        handoffs: [
          handoff({
            decision: 'deny',
            code: 'classification_above_destination',
            delivery: 'denied',
            external_ref: null,
            released: [],
            events: [],
            withheld: [
              { type: 'email', by: 'destination' },
              { type: 'card', by: 'destination' },
            ],
          }),
        ],
        handoff_evaluations: [
          judged({ 'Escalation appropriate': { score: 4, reason: 'right team' } }, [
            'Context sufficient',
          ]),
        ],
      }),
    );
    const section = screen.getByRole('region', { name: 'Human hand-off' });
    expect(section).toHaveTextContent('classification_above_destination');
    expect(section).toHaveTextContent('not delivered (refused)');
    expect(section).not.toHaveTextContent('No outcome reported yet.');
    const ev = screen.getByRole('region', { name: 'Hand-off evaluation' });
    const row = within(ev).getByText('Context sufficient').closest('tr')!;
    expect(row).toHaveTextContent('n/a');
  });

  it('shows no hand-off section for a turn that was not handed off', () => {
    show(turn());
    expect(screen.queryByRole('region', { name: 'Human hand-off' })).not.toBeInTheDocument();
    expect(screen.queryByRole('region', { name: 'Hand-off evaluation' })).not.toBeInTheDocument();
  });
});

describe('add-human-handoff-ledger: a person’s reply', () => {
  it('says who wrote it and that it is not evaluated, without an input section', () => {
    render(
      <AgentTurnDrilldown
        agentId={1}
        turn={turn({
          author: 'person',
          input: '',
          output: 'We refunded the duplicate charge.',
          governance_detail: { handoff_id: 'h1', replied_by: 'billing-support' },
        })}
      />,
    );
    expect(screen.getByText(/Written by a person at/)).toHaveTextContent(
      'Written by a person at billing-support in reply to hand-off h1',
    );
    expect(screen.queryByText('Input')).not.toBeInTheDocument();
    expect(screen.getByText('Reply')).toBeInTheDocument();
    expect(screen.getByText('We refunded the duplicate charge.')).toBeInTheDocument();
    expect(screen.queryByText('Evaluation')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Re-evaluate' })).not.toBeInTheDocument();
  });
});
