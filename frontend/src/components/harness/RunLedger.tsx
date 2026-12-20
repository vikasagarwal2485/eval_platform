import { useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import {
  useRun,
  useRuns,
  type HarnessRunDetail,
  type PolicyDecision,
  type RunSpan,
} from '../../api/harness';
import { Fields, KeyValueTable, Trunc, type AttrValue } from '../DetailParts';
import { fmtDate, fmtMs } from '../../lib/format';
import { Empty, ErrorBox, Spinner } from '../ui';
import { RoutingSignalView } from './Catalog';
import { TierChip } from './Tiering';
import { HandoffBriefLine, turnHref } from '../agents/Escalation';

const STATUS_BADGE: Record<string, string> = {
  ok: 'good',
  error: 'bad',
  denied: 'bad',
  budget_exceeded: 'warn',
  timeout: 'warn',
  running: 'info',
};

const DECISION_BADGE: Record<string, string> = {
  redact: 'warn',
  substitute: 'info',
  restrict_fallback: 'info',
};

export function DecisionList({ decisions }: { decisions: PolicyDecision[] }) {
  if (!decisions.length) return <p className="muted small">No deny, redact or budget decision.</p>;
  return (
    <ul className="list-tight" aria-label="Policy decisions">
      {decisions.map((d, i) => (
        <li key={i}>
          <span className={`badge ${DECISION_BADGE[d.decision] ?? 'bad'}`}>{d.decision}</span>{' '}
          <code>{d.policy_id}</code>{' '}
          <span className="muted">
            ({d.source}, {d.hook})
          </span>{' '}
          {d.reason}
        </li>
      ))}
    </ul>
  );
}

const LEVEL_BADGE: Record<string, string> = {
  confidential: 'warn',
  restricted: 'bad',
};

/** The request's data classification and every reason for it (add-classification-aware-model-routing). */
export function ClassificationView({ run }: { run: HarnessRunDetail }) {
  const why = run.classification_reasons;
  const reasons = (why?.reasons ?? []).map((r) =>
    r.source === 'policy' ? `policy ${r.policy} (${r.level})` : `${r.source} (${r.level})`,
  );
  return (
    <div className="small" aria-label="Data classification">
      Data classification{' '}
      <span className={`badge ${LEVEL_BADGE[run.data_classification ?? ''] ?? ''}`}>
        {run.data_classification}
      </span>
      {reasons.length > 0 && <span className="muted"> - from {reasons.join(', ')}</span>}
      {why?.declared &&
        !(why.reasons ?? []).some((r) => r.source === 'caller') &&
        !(why.ignored ?? []).length && (
          <span className="muted">
            {' '}
            (caller sent {why.declared}: the agent&apos;s own level already)
          </span>
        )}
      {(why?.ignored ?? []).map((x, i) => (
        <span key={i} className="muted">
          {' '}
          (caller&apos;s {x.level} ignored: looser than the agent&apos;s own)
        </span>
      ))}
    </div>
  );
}

/** A link to another agent's run: in place when the caller can open it (the run ledger), otherwise to that
 * agent's Runs tab with the run opened (`/agents/:id?tab=runs&run=:runId`). */
export function runHref(agentId: number, runId: string): string {
  return `/agents/${agentId}?tab=runs&run=${encodeURIComponent(runId)}`;
}

function spanAttributes(s: RunSpan): Record<string, AttrValue> {
  const out: Record<string, AttrValue> = {};
  if (s.model) out.model = s.model;
  if (s.tool) out.tool = s.tool;
  if (s.kind) out.kind = s.kind;
  if (s.prompt_tokens != null) out.prompt_tokens = s.prompt_tokens;
  if (s.completion_tokens != null) out.completion_tokens = s.completion_tokens;
  for (const [k, v] of Object.entries(s.args ?? {}))
    out[`args.${k}`] = typeof v === 'string' ? v : JSON.stringify(v);
  for (const [k, v] of Object.entries(s.harness ?? {})) out[k] = v;
  return out;
}

/** One span of a run: a fixed-width row (cut text, full on hover) that opens its tier, attributes and output. */
function RunSpanRow({ span, index }: { span: RunSpan; index: number }) {
  const [open, setOpen] = useState(false);
  const text = span.output || span.result || '';
  const tool = span.tool ?? (span.type === 'tool' ? span.name : null);
  const hasTier =
    !!span.harness &&
    Object.keys(span.harness).some(
      (k) => k.startsWith('harness.tier') || k === 'harness.difficulty',
    );
  return (
    <>
      <tr className={`detail-row${open ? ' selected' : ''}`} onClick={() => setOpen((o) => !o)}>
        <td className="muted">{index + 1}</td>
        <td>
          <button
            type="button"
            className="link detail-row-toggle trunc"
            aria-expanded={open}
            title={span.name}
            onClick={(e) => {
              e.stopPropagation();
              setOpen((o) => !o);
            }}
          >
            <span aria-hidden="true">{open ? '▾' : '▸'} </span>
            {span.name}
          </button>
        </td>
        <td>
          <Trunc text={span.kind ?? span.type} />
        </td>
        <td>
          <Trunc text={span.model ?? '—'} />
        </td>
        <td>
          <Trunc text={tool ?? '—'} />
        </td>
        <td>
          {span.error ? (
            <span className="badge bad">error</span>
          ) : (
            <span className="badge good">ok</span>
          )}
        </td>
      </tr>
      {open && (
        <tr className="detail-expanded">
          <td colSpan={6}>
            {span.error && <div className="field-error">Error: {span.error}</div>}
            {hasTier && (
              <div className="small mb-xs">
                Tier: <TierChip span={span} />
              </div>
            )}
            <KeyValueTable attributes={spanAttributes(span)} label={`Attributes of ${span.name}`} />
            {span.input_messages && span.input_messages.length > 0 && (
              <details>
                <summary>
                  Messages sent ({span.input_messages.length}, after pre_model policies)
                </summary>
                {span.input_messages.map((m, i) => (
                  <div key={i} className="mb-xs">
                    <div className="small muted">{m.role}</div>
                    <pre className="output">{m.content ?? ''}</pre>
                  </div>
                ))}
              </details>
            )}
            {span.thinking && (
              <details>
                <summary>Reasoning ({span.thinking.length} chars)</summary>
                <pre className="output">{span.thinking}</pre>
              </details>
            )}
            {text && (
              <details open>
                <summary>{span.type === 'tool' ? 'Result' : 'Output'}</summary>
                <pre className="output">{text}</pre>
              </details>
            )}
          </td>
        </tr>
      )}
    </>
  );
}

/** One run's detail: a field grid (revision, hash, usage), its hand-off links both ways, classification, policy
 * decisions and a span table whose rows open each span's attributes and output. */
export function RunDetail({
  run,
  onOpen,
}: {
  run: HarnessRunDetail;
  onOpen?: (agentId: number, runId: string) => void;
}) {
  const link = (agentId: number, runId: string, label: string) =>
    onOpen ? (
      <button
        type="button"
        className="link trunc detail-link"
        title={label}
        onClick={() => onOpen(agentId, runId)}
      >
        {label}
      </button>
    ) : (
      <Link className="trunc" title={label} to={runHref(agentId, runId)}>
        {label}
      </Link>
    );
  const u = run.usage;
  const handoffs = [
    ...(run.parent ? [{ dir: 'From', ...run.parent }] : []),
    ...run.children.map((c) => ({ dir: 'To', ...c })),
  ];
  return (
    <div className="stack run-detail" aria-label={`Run ${run.id}`}>
      <div className="row">
        <span className={`badge ${STATUS_BADGE[run.status] ?? ''}`}>{run.status}</span>
        <span className="badge">{run.traffic}</span>
        <Trunc text={`Run ${run.id}`} className="mono small run-detail-id" />
      </div>
      <Fields
        items={[
          ['Agent', run.agent_name],
          ['Revision', run.revision !== null ? String(run.revision) : null],
          ['Spec hash', run.spec_hash],
          [
            'Turn',
            run.turn_id != null ? (
              <Link to={turnHref(run.agent_id, run.turn_id)}>#{run.turn_id}</Link>
            ) : null,
          ],
          ['Started', run.started_at ? fmtDate(run.started_at) : null],
          ['Duration', fmtMs(u.duration_ms)],
          ['Model calls', String(u.llm_calls ?? 0)],
          ['Tool calls', String(u.tool_calls ?? 0)],
          ['Tokens', String(u.total_tokens ?? 0)],
          ['Cost', u.cost !== null && u.cost !== undefined ? `$${u.cost.toFixed(4)}` : null],
          [
            'Difficulty',
            run.difficulty !== null && run.difficulty !== undefined
              ? `${run.difficulty.toFixed(2)} (${run.difficulty_source})`
              : null,
          ],
          [
            'Routed as',
            run.route_intent
              ? run.route_intent + (run.route_domain ? ` · ${run.route_domain}` : '')
              : null,
          ],
        ]}
      />
      {run.error && <ErrorBox error={run.error} />}
      {(run.handoffs_to_person ?? []).map((b) => (
        <div key={b.id}>
          <HandoffBriefLine brief={b} agentId={run.agent_id} />
        </div>
      ))}

      {handoffs.length > 0 && (
        <table className="detail-table" aria-label="Routing">
          <colgroup>
            <col className="w-15" />
            <col />
            <col className="w-20" />
          </colgroup>
          <thead>
            <tr>
              <th>Routing</th>
              <th>Run</th>
              <th>Status</th>
            </tr>
          </thead>
          <tbody>
            {handoffs.map((h) => (
              <tr key={`${h.dir}-${h.id}`}>
                <td className="muted">{h.dir === 'From' ? 'Routed from' : 'Routed to'}</td>
                <td>
                  {link(h.agent_id, h.id, `${h.agent_name ?? 'agent'} run ${h.id.slice(0, 8)}`)}
                </td>
                <td>
                  <span className={`badge ${STATUS_BADGE[h.status] ?? ''}`}>{h.status}</span>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}

      {run.data_classification && <ClassificationView run={run} />}
      {run.routing_signal && <RoutingSignalView record={run.routing_signal} />}
      <DecisionList decisions={run.decisions} />

      {run.spans.length > 0 && (
        <table className="detail-table" aria-label="Spans">
          <colgroup>
            <col className="w-5" />
            <col className="w-25" />
            <col className="w-15" />
            <col className="w-25" />
            <col className="w-20" />
            <col className="w-10" />
          </colgroup>
          <thead>
            <tr>
              <th>#</th>
              <th>Span</th>
              <th>Kind</th>
              <th>Model</th>
              <th>Tool</th>
              <th>Status</th>
            </tr>
          </thead>
          <tbody>
            {run.spans.map((s, i) => (
              <RunSpanRow key={i} span={s} index={i} />
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}

/** The agent page's Runs tab: the run ledger, filterable by traffic type (spec `agent-harness-governance`). */
export default function RunLedger({
  agentId,
  initialRunId = null,
}: {
  agentId: number;
  /** a run to open straight away - from a deep link (`?tab=runs&run=...`), e.g. a hand-off link */
  initialRunId?: string | null;
}) {
  const [traffic, setTraffic] = useState('');
  const [open, setOpen] = useState<{ agentId: number; runId: string } | null>(
    initialRunId ? { agentId, runId: initialRunId } : null,
  );
  const detailRef = useRef<HTMLElement>(null);
  const { data: runs, isLoading, error } = useRuns(agentId, traffic);
  const { data: detail, error: detailError } = useRun(
    open?.agentId ?? agentId,
    open?.runId ?? null,
  );
  // a run opened from a link lands below the ledger table: bring it into view once it has loaded
  const openedId = detail?.id;
  useEffect(() => {
    if (openedId && initialRunId) detailRef.current?.scrollIntoView?.({ block: 'start' });
  }, [openedId, initialRunId]);

  return (
    <div className="stack">
      <div className="row">
        <label htmlFor="run-traffic">Traffic</label>
        <select id="run-traffic" value={traffic} onChange={(e) => setTraffic(e.target.value)}>
          <option value="">All</option>
          <option value="live">Live</option>
          <option value="test">Test</option>
          <option value="gate">Gate</option>
          <option value="sweep">Sweep</option>
        </select>
      </div>
      {isLoading && <Spinner label="Loading runs" />}
      {!!error && <ErrorBox error={error} />}
      {runs && runs.length === 0 && <Empty title="No runs yet" />}
      {runs && runs.length > 0 && (
        <div className="table-wrap">
          <table aria-label="Runs">
            <thead>
              <tr>
                <th scope="col">Started</th>
                <th scope="col">Turn</th>
                <th scope="col">Run</th>
                <th scope="col">Status</th>
                <th scope="col">Traffic</th>
                <th scope="col">Revision</th>
                <th scope="col">Usage</th>
                <th scope="col">Decisions</th>
                <th scope="col">Routed to · person</th>
              </tr>
            </thead>
            <tbody>
              {runs.map((r) => (
                <tr key={r.id} className={open?.runId === r.id ? 'selected' : undefined}>
                  <td className="small">{fmtDate(r.started_at)}</td>
                  <td className="small">
                    {r.turn_id != null ? (
                      <Link to={turnHref(agentId, r.turn_id)}>#{r.turn_id}</Link>
                    ) : (
                      '—'
                    )}
                  </td>
                  <td>
                    <button
                      type="button"
                      className="link"
                      onClick={() => setOpen({ agentId, runId: r.id })}
                    >
                      {r.id.slice(0, 8)}
                      {r.parent_run_id ? ' (routed)' : ''}
                    </button>
                  </td>
                  <td>
                    <span className={`badge ${STATUS_BADGE[r.status] ?? ''}`}>{r.status}</span>
                  </td>
                  <td>{r.traffic}</td>
                  <td>{r.revision}</td>
                  <td className="small">
                    {r.usage.llm_calls ?? 0} calls, {r.usage.total_tokens ?? 0} tokens
                  </td>
                  <td>{r.decision_count}</td>
                  <td className="small">
                    {(r.routed_to ?? []).join(', ')}
                    {(r.handoffs_to_person ?? []).map((b) => (
                      <div key={b.id}>
                        <HandoffBriefLine brief={b} agentId={agentId} />
                      </div>
                    ))}
                    {!(r.routed_to ?? []).length && !(r.handoffs_to_person ?? []).length && '—'}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {!!detailError && <ErrorBox error={detailError} title="Could not load this run." />}
      {detail && (
        <section className="card" aria-label="Run detail" ref={detailRef}>
          <RunDetail run={detail} onOpen={(a, id) => setOpen({ agentId: a, runId: id })} />
        </section>
      )}
    </div>
  );
}
