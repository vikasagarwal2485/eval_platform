import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render as rtlRender, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import type { ReactElement } from 'react';
import type { TempoTrace } from '../api/types';
import { jsonError, mockApi } from '../test/utils';
import TraceView from './TraceView';

function render(ui: ReactElement) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
  return rtlRender(<QueryClientProvider client={qc}>{ui}</QueryClientProvider>);
}

const TRACE_ID = 'a'.repeat(32);

function trace(): TempoTrace {
  return {
    batches: [
      {
        resource: {
          attributes: [
            { key: 'service.name', value: { stringValue: 'support-agent' } },
            { key: 'telemetry.sdk.language', value: { stringValue: 'python' } },
          ],
        },
        scopeSpans: [
          {
            scope: { name: 'eval_agent_sdk' },
            spans: [
              {
                traceId: 'xjfjx9KzqckZvNJERZSY1g==',
                spanId: 'root==',
                name: 'agent.turn',
                kind: 'SPAN_KIND_INTERNAL',
                startTimeUnixNano: '1000000000',
                endTimeUnixNano: '5000000000',
                attributes: [],
                status: { code: 'STATUS_CODE_OK' },
              },
              {
                traceId: 'xjfjx9KzqckZvNJERZSY1g==',
                spanId: 'child==',
                parentSpanId: 'root==',
                name: 'gen_ai.chat',
                kind: 'SPAN_KIND_CLIENT',
                startTimeUnixNano: '2000000000',
                endTimeUnixNano: '4000000000',
                attributes: [
                  { key: 'gen_ai.request.model', value: { stringValue: 'gpt-4o' } },
                  { key: 'gen_ai.usage.input_tokens', value: { intValue: '10' } },
                  { key: 'eval.cost', value: { doubleValue: 0.0025 } },
                ],
                status: { code: 'STATUS_CODE_OK' },
              },
            ],
          },
        ],
      },
    ],
  };
}

describe('TraceView', () => {
  it('shows "no trace recorded" when there is no trace id, without ever calling the API', async () => {
    const { fn } = mockApi({});
    render(<TraceView traceId={null} />);
    const user = userEvent.setup();
    await user.click(screen.getByText('Trace'));
    expect(screen.getByText(/no trace recorded/i)).toBeInTheDocument();
    expect(fn).not.toHaveBeenCalled();
  });

  it('fetches lazily and shows the Tempo-style trace row once opened', async () => {
    mockApi({ [`GET /traces/${TRACE_ID}`]: trace() });
    render(<TraceView traceId={TRACE_ID} />);
    expect(screen.queryByText('agent.turn')).not.toBeInTheDocument(); // not fetched before opening
    const user = userEvent.setup();
    await user.click(screen.getByText('Trace'));
    const table = await screen.findByRole('table');
    const headers = within(table)
      .getAllByRole('columnheader')
      .map((h) => h.textContent);
    expect(headers).toEqual(['Trace ID', 'Start time', 'Service', 'Name', 'Duration']);
    expect(within(table).getByText(TRACE_ID)).toBeInTheDocument();
    expect(within(table).getByText('support-agent')).toBeInTheDocument();
    expect(within(table).getByText('agent.turn')).toBeInTheDocument();
    expect(within(table).getByText('4s')).toBeInTheDocument();
    // every cell is cut to its column; the full text is in the hover title
    expect(within(table).getByText('support-agent')).toHaveAttribute('title', 'support-agent');
    // the span waterfall stays closed until the trace is clicked
    expect(screen.queryByText('gen_ai.chat')).not.toBeInTheDocument();
  });

  it('fetches straight away with defaultOpen', async () => {
    mockApi({ [`GET /traces/${TRACE_ID}`]: trace() });
    render(<TraceView traceId={TRACE_ID} defaultOpen />);
    expect(await screen.findByText(TRACE_ID)).toBeInTheDocument();
  });

  it('opens the nested span waterfall on click, collapses children, and shows span and resource attributes', async () => {
    mockApi({ [`GET /traces/${TRACE_ID}`]: trace() });
    render(<TraceView traceId={TRACE_ID} defaultOpen />);
    const user = userEvent.setup();
    await user.click(await screen.findByRole('button', { name: `Trace ${TRACE_ID}` }));

    const view = screen.getByRole('region', { name: 'Trace view' });
    expect(within(view).getByText('support-agent: agent.turn')).toBeInTheDocument();
    expect(within(view).getByText('gen_ai.chat')).toBeInTheDocument();
    // the service is named once, on the root span - not repeated on its same-service child
    const rootRow = within(view).getByRole('button', { name: /agent\.turn/, expanded: false });
    expect(rootRow).toHaveTextContent('support-agent');
    expect(rootRow).toHaveAttribute('title', 'support-agent: agent.turn');
    const childRow = within(view).getByRole('button', { name: 'gen_ai.chat' });
    expect(childRow).not.toHaveTextContent('support-agent');
    expect(childRow).toHaveAttribute('title', 'gen_ai.chat');

    // collapse the root -> its child is hidden; expand again -> back
    await user.click(within(view).getByRole('button', { name: 'Collapse agent.turn' }));
    expect(within(view).queryByText('gen_ai.chat')).not.toBeInTheDocument();
    await user.click(within(view).getByRole('button', { name: 'Expand agent.turn' }));

    // clicking a span opens its details: span attributes open, resource attributes one click away
    await user.click(within(view).getByText('gen_ai.chat'));
    const spanAttrs = screen.getByRole('table', { name: 'Span Attributes' });
    expect(within(spanAttrs).getByText('gen_ai.request.model')).toBeInTheDocument();
    expect(within(spanAttrs).getByText('gpt-4o')).toBeInTheDocument();
    expect(within(spanAttrs).getByText('10')).toBeInTheDocument();
    await user.click(screen.getByText('Resource Attributes (2)'));
    const resAttrs = screen.getByRole('table', { name: 'Resource Attributes' });
    expect(within(resAttrs).getByText('service.name')).toBeInTheDocument();
    expect(within(resAttrs).getByText('python')).toBeInTheDocument();
  });

  it('keeps a long, unbroken span name or attribute value from forcing the tree wider than its container', async () => {
    // found live: a flex-row `<code>` (span name) or a plain-text attribute value with no spaces -
    // an id, URL, or serialized blob - has no break point, so it pushed the whole drill-down panel
    // past the window instead of wrapping or scrolling in place. `.trace`/`.trace-attrs` (styles.css)
    // give it one via `overflow-wrap: anywhere`, plus an `overflow-x: auto` backstop on `.trace`.
    const longToken = 'x'.repeat(300);
    const longTrace: TempoTrace = {
      batches: [
        {
          resource: { attributes: [] },
          scopeSpans: [
            {
              scope: { name: 'eval_agent_sdk' },
              spans: [
                {
                  traceId: 'xjfjx9KzqckZvNJERZSY1g==',
                  spanId: 'root==',
                  name: longToken,
                  kind: 'SPAN_KIND_INTERNAL',
                  startTimeUnixNano: '1000000000',
                  endTimeUnixNano: '5000000000',
                  attributes: [{ key: 'blob', value: { stringValue: longToken } }],
                  status: { code: 'STATUS_CODE_OK' },
                },
              ],
            },
          ],
        },
      ],
    };
    mockApi({ [`GET /traces/${TRACE_ID}`]: longTrace });
    const { container } = render(<TraceView traceId={TRACE_ID} defaultOpen />);
    const user = userEvent.setup();
    await user.click(await screen.findByRole('button', { name: `Trace ${TRACE_ID}` }));
    await user.click(screen.getByRole('button', { name: new RegExp(longToken) }));
    expect(screen.getAllByText(longToken).length).toBeGreaterThan(1);
    expect(container.querySelector('.trace')).toBeTruthy();
    expect(container.querySelector('.kv-table')).toBeTruthy();
  });

  it('shows a string-array attribute as JSON, an empty one as []', async () => {
    const arrayTrace: TempoTrace = {
      batches: [
        {
          resource: { attributes: [] },
          scopeSpans: [
            {
              scope: { name: 'eval_platform.harness' },
              spans: [
                {
                  traceId: 'xjfjx9KzqckZvNJERZSY1g==',
                  spanId: 'root==',
                  name: 'classify',
                  kind: 'SPAN_KIND_CLIENT',
                  startTimeUnixNano: '1000000000',
                  endTimeUnixNano: '2000000000',
                  attributes: [
                    {
                      key: 'harness.classify.unresolved',
                      value: {
                        arrayValue: {
                          values: [{ stringValue: 'difficulty:below_min_confidence' }],
                        },
                      },
                    },
                    { key: 'harness.empty', value: { arrayValue: {} } },
                  ],
                  status: { code: 'STATUS_CODE_OK' },
                },
              ],
            },
          ],
        },
      ],
    };
    mockApi({ [`GET /traces/${TRACE_ID}`]: arrayTrace });
    render(<TraceView traceId={TRACE_ID} defaultOpen />);
    const user = userEvent.setup();
    await user.click(await screen.findByRole('button', { name: `Trace ${TRACE_ID}` }));
    await user.click(screen.getByRole('button', { name: /classify/ }));
    expect(screen.getByText('["difficulty:below_min_confidence"]')).toBeInTheDocument();
    expect(screen.getByText('[]')).toBeInTheDocument();
  });

  it('shows a clear message for a trace that cannot be found', async () => {
    mockApi({
      [`GET /traces/${TRACE_ID}`]: jsonError(404, { code: 'trace_not_found', message: 'no trace' }),
    });
    render(<TraceView traceId={TRACE_ID} />);
    const user = userEvent.setup();
    await user.click(screen.getByText('Trace'));
    expect(await screen.findByText(/no longer available/i)).toBeInTheDocument();
  });

  it('shows a clear message when Tempo is unreachable, without an error boundary', async () => {
    mockApi({
      [`GET /traces/${TRACE_ID}`]: jsonError(503, { code: 'tempo_unreachable', message: 'down' }),
    });
    render(<TraceView traceId={TRACE_ID} />);
    const user = userEvent.setup();
    await user.click(screen.getByText('Trace'));
    expect(await screen.findByText(/tempo is unreachable/i)).toBeInTheDocument();
  });
});

describe('trace lib', () => {
  it('converts base64 ids to hex and leaves hex ids alone', async () => {
    const { idToHex, fmtSpanDuration } = await import('../lib/trace');
    expect(idToHex('AAECAwQFBgc=')).toBe('0001020304050607');
    expect(idToHex('ab'.repeat(16))).toBe('ab'.repeat(16));
    expect(idToHex('not base64!')).toBe('not base64!');
    expect(fmtSpanDuration(0.25)).toBe('250μs');
    expect(fmtSpanDuration(12.345)).toBe('12.35ms');
    expect(fmtSpanDuration(4000)).toBe('4s');
  });
});
