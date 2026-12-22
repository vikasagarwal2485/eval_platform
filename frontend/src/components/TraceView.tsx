import { Fragment, useMemo, useState, type CSSProperties } from 'react';
import { ApiError } from '../api/client';
import { useTrace } from '../api/hooks';
import {
  flattenSpans,
  fmtSpanDuration,
  fmtTimestamp,
  idToHex,
  summarizeTrace,
  type SpanNode,
  type TraceSummary,
} from '../lib/trace';
import { Fields, KeyValueTable, Trunc } from './DetailParts';
import { Spinner } from './ui';

/** Readable reason text for the failure codes `GET /api/traces/{trace_id}` can return
 * (`trace-observability`: graceful degradation - this is the only thing that's ever affected). */
function unavailableReason(error: unknown): string {
  const code = error instanceof ApiError ? error.code : undefined;
  if (code === 'tempo_unreachable') return 'Tempo is unreachable right now.';
  if (code === 'tempo_not_configured') return 'Tracing is not configured on this backend.';
  if (code === 'trace_not_found') return 'This trace is no longer available (it may have expired).';
  return 'Trace unavailable.';
}

const SERIES = 8;
/** A stable color per service, like Tempo's waterfall (one hue per service across the whole trace). */
function serviceColor(services: string[], service: string): string {
  const i = services.indexOf(service);
  return `var(--series-${(i < 0 ? 0 : i % SERIES) + 1})`;
}

const kindLabel = (kind: string | null) =>
  kind ? kind.replace('SPAN_KIND_', '').toLowerCase() : '—';
const statusLabel = (code: string | null) =>
  code ? code.replace('STATUS_CODE_', '').toLowerCase() : 'unset';

/** Tempo's span detail: the span's own fields, then collapsible attribute sections. */
function SpanDetail({ span }: { span: SpanNode }) {
  const spanAttrs = Object.keys(span.attributes).length;
  const resAttrs = Object.keys(span.resourceAttributes).length;
  return (
    <div className="trace-span-detail" aria-label={`Span details: ${span.name}`}>
      <div className="trace-span-detail-head">
        <Trunc text={span.name} className="trace-span-detail-title" />
      </div>
      <Fields
        items={[
          ['Service', span.service],
          ['Duration', fmtSpanDuration(span.durationMs)],
          ['Start time', `${fmtSpanDuration(span.offsetMs)} · ${fmtTimestamp(span.startMs)}`],
          ['Kind', kindLabel(span.kind)],
          [
            'Status',
            statusLabel(span.statusCode) + (span.statusMessage ? ` (${span.statusMessage})` : ''),
          ],
          ['Span ID', idToHex(span.spanId)],
          ['Parent ID', span.parentSpanId ? idToHex(span.parentSpanId) : null],
          ['Scope', span.scope],
        ]}
      />
      <details open>
        <summary>Span Attributes ({spanAttrs})</summary>
        <KeyValueTable attributes={span.attributes} label="Span Attributes" />
      </details>
      <details>
        <summary>Resource Attributes ({resAttrs})</summary>
        <KeyValueTable attributes={span.resourceAttributes} label="Resource Attributes" />
      </details>
      {span.events.length > 0 && (
        <details>
          <summary>Events ({span.events.length})</summary>
          {span.events.map((e, i) => (
            <div key={i} className="mt-sm">
              <div className="small">
                <strong>{e.name}</strong>{' '}
                <span className="muted">at {fmtSpanDuration(Math.max(0, e.offsetMs))}</span>
              </div>
              <KeyValueTable attributes={e.attributes} label={`Event ${e.name} attributes`} />
            </div>
          ))}
        </details>
      )}
    </div>
  );
}

/** Tempo's trace view: header stats, a time ruler, and a collapsible span waterfall where each row
 * expands to its span detail. */
function TraceDetail({ summary }: { summary: TraceSummary }) {
  const [collapsed, setCollapsed] = useState<Set<string>>(new Set());
  const [openSpan, setOpenSpan] = useState<string | null>(null);
  const total = summary.durationMs || 1;

  // Tempo-like, but quieter: a span names its service only where the service changes - on a root, or on a child
  // running in a different service than its parent - never repeated down every row of the same service.
  const visible = useMemo(() => {
    const out: { span: SpanNode; showService: boolean }[] = [];
    const walk = (n: SpanNode, parentService: string | null) => {
      out.push({ span: n, showService: n.service !== parentService });
      if (!collapsed.has(n.spanId)) n.children.forEach((c) => walk(c, n.service));
    };
    summary.roots.forEach((r) => walk(r, null));
    return out;
  }, [summary, collapsed]);

  const toggleCollapsed = (id: string) =>
    setCollapsed((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  const allParents = flattenSpans(summary.roots).filter((s) => s.children.length > 0);
  const ticks = [0, 0.25, 0.5, 0.75, 1];

  return (
    <section className="trace-view viz-root" aria-label="Trace view">
      <div className="trace-view-head">
        <Trunc text={`${summary.rootService}: ${summary.rootName}`} className="trace-view-title" />
        <Trunc text={summary.traceId} className="muted small mono" />
        <div className="trace-stats small">
          <span>
            Start time <strong>{fmtTimestamp(summary.startMs)}</strong>
          </span>
          <span>
            Duration <strong>{fmtSpanDuration(summary.durationMs)}</strong>
          </span>
          <span>
            Services <strong>{summary.services.length}</strong>
          </span>
          <span>
            Depth <strong>{summary.depth}</strong>
          </span>
          <span>
            Total spans <strong>{summary.spanCount}</strong>
          </span>
          {summary.errorCount > 0 && <span className="badge bad">{summary.errorCount} error</span>}
          {allParents.length > 0 && (
            <span className="trace-expand-all">
              <button type="button" className="link" onClick={() => setCollapsed(new Set())}>
                Expand all
              </button>
              <button
                type="button"
                className="link"
                onClick={() => setCollapsed(new Set(allParents.map((s) => s.spanId)))}
              >
                Collapse all
              </button>
            </span>
          )}
        </div>
      </div>

      <div className="trace-waterfall" aria-label="Spans">
        <div className="trace-row trace-ruler" aria-hidden="true">
          <div className="trace-name-col small">Span</div>
          <div className="trace-timeline-col">
            {ticks.map((t) => (
              <span key={t} className="trace-tick" style={{ left: `${t * 100}%` }}>
                {fmtSpanDuration(total * t)}
              </span>
            ))}
          </div>
        </div>

        {visible.map(({ span: s, showService }) => {
          const isOpen = openSpan === s.spanId;
          const hasChildren = s.children.length > 0;
          const isCollapsed = collapsed.has(s.spanId);
          const error = s.statusCode === 'STATUS_CODE_ERROR';
          const color = serviceColor(summary.services, s.service);
          const left = (s.offsetMs / total) * 100;
          const width = Math.max((s.durationMs / total) * 100, 0.3);
          const labelOnLeft = left + width > 70;
          return (
            <Fragment key={s.spanId}>
              <div
                className={`trace-row trace-span${isOpen ? ' open' : ''}${error ? ' error' : ''}`}
              >
                <div
                  className="trace-name-col"
                  style={{ '--trace-depth': s.depth, borderLeftColor: color } as CSSProperties}
                >
                  {hasChildren ? (
                    <button
                      type="button"
                      className="trace-toggle"
                      aria-label={`${isCollapsed ? 'Expand' : 'Collapse'} ${s.name}`}
                      aria-expanded={!isCollapsed}
                      onClick={() => toggleCollapsed(s.spanId)}
                    >
                      {isCollapsed ? '▸' : '▾'}
                      <span className="trace-child-count">{s.children.length}</span>
                    </button>
                  ) : (
                    <span className="trace-toggle-spacer" />
                  )}
                  <button
                    type="button"
                    className="trace-span-name"
                    onClick={() => setOpenSpan(isOpen ? null : s.spanId)}
                    aria-expanded={isOpen}
                    title={showService ? `${s.service}: ${s.name}` : s.name}
                  >
                    {error && <span className="trace-error-dot" aria-hidden="true" />}
                    {showService && <span className="trace-service">{s.service}</span>}
                    <span className="trace-op">{s.name}</span>
                  </button>
                </div>
                <div
                  className="trace-timeline-col"
                  onClick={() => setOpenSpan(isOpen ? null : s.spanId)}
                  aria-hidden="true"
                >
                  <span
                    className="trace-bar"
                    style={{
                      left: `${left}%`,
                      width: `${width}%`,
                      background: error ? 'var(--bad)' : color,
                    }}
                  />
                  <span
                    className="trace-bar-label"
                    style={
                      labelOnLeft
                        ? { right: `${100 - left}%`, paddingRight: 'var(--space-1)' }
                        : { left: `${left + width}%`, paddingLeft: 'var(--space-1)' }
                    }
                  >
                    {fmtSpanDuration(s.durationMs)}
                  </span>
                </div>
              </div>
              {isOpen && <SpanDetail span={s} />}
            </Fragment>
          );
        })}
      </div>
    </section>
  );
}

/** A trace, fetched live from Tempo by id (`trace-observability`) and shown the way Grafana Tempo's Explore does:
 * first a search-result row (Trace ID, start time, root service and span name, duration); clicking it opens
 * the trace view - a nested, collapsible span waterfall whose rows open each span's attributes and resource
 * attributes. Shared between the benchmark results drill-down and the agent turn drill-down.
 *
 * `defaultOpen` fetches straight away (the agent turn drill-down: one trace, the one being looked at); without
 * it the section is a collapsed disclosure that fetches only once opened, so a results list never fetches every
 * row's trace up front. A missing/unresolvable trace never hides anything else around it. */
export default function TraceView({
  traceId,
  defaultOpen = false,
  defaultExpanded = false,
}: {
  traceId: string | null;
  defaultOpen?: boolean;
  /** open the span waterfall straight away (the Runs tab's turn cards), not only the search row */
  defaultExpanded?: boolean;
}) {
  const [open, setOpen] = useState(defaultOpen || defaultExpanded);
  const [expanded, setExpanded] = useState(defaultExpanded);
  const { data, error, isLoading } = useTrace(traceId, open);
  const summary = useMemo(
    () => (traceId && data ? summarizeTrace(traceId, data) : null),
    [traceId, data],
  );

  return (
    <details
      className="small mt-sm trace"
      open={defaultOpen || defaultExpanded || undefined}
      onToggle={(e) => setOpen((e.target as HTMLDetailsElement).open)}
    >
      <summary>Trace</summary>
      {!traceId && <div className="muted">No trace recorded for this result.</div>}
      {traceId && isLoading && <Spinner label="Loading trace" />}
      {traceId && !!error && <div className="muted">{unavailableReason(error)}</div>}
      {traceId && data && !summary && <div className="muted">Trace is empty.</div>}
      {summary && (
        <>
          <div className="table-wrap mt-xs">
            <table className="trace-search">
              <colgroup>
                <col className="trace-col-id" />
                <col className="trace-col-start" />
                <col className="trace-col-service" />
                <col className="trace-col-name" />
                <col className="trace-col-duration" />
              </colgroup>
              <thead>
                <tr>
                  <th>Trace ID</th>
                  <th>Start time</th>
                  <th>Service</th>
                  <th>Name</th>
                  <th className="num">Duration</th>
                </tr>
              </thead>
              <tbody>
                <tr
                  className={`trace-search-row${expanded ? ' selected' : ''}`}
                  onClick={() => setExpanded((v) => !v)}
                >
                  <td>
                    <button
                      type="button"
                      className="link trace-id trunc"
                      aria-expanded={expanded}
                      aria-label={`Trace ${summary.traceId}`}
                      title={summary.traceId}
                      onClick={(e) => {
                        e.stopPropagation();
                        setExpanded((v) => !v);
                      }}
                    >
                      {summary.traceId}
                    </button>
                  </td>
                  <td>
                    <Trunc text={fmtTimestamp(summary.startMs)} />
                  </td>
                  <td>
                    <Trunc text={summary.rootService} />
                  </td>
                  <td>
                    <Trunc text={summary.rootName} />
                  </td>
                  <td className="num">
                    <Trunc text={fmtSpanDuration(summary.durationMs)} />
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
          {expanded && <TraceDetail summary={summary} />}
        </>
      )}
    </details>
  );
}
