/** One Runs view for hosted and external agents: the same list columns, the same run detail and the same card per
 * turn. `RunLedger` (hosted) and `ExternalRunLedger` (external) only map their API's run to these models.
 *
 * A run is one request to the agent: a hosted invocation (live, test, gate, sweep) or an external Test console run.
 * Its detail shows what was asked, how it was routed and classified, what went to a person, and then every turn it
 * produced - the agent's own and those of the agents it routed to - each with its answer, decisions and spans. */
import { useState, type ReactNode } from 'react';
import { Link } from 'react-router-dom';
import type {
  ClassificationReasons,
  DataClassification,
  PolicyDecision,
  RoutingRecord,
  RunSpan,
  RunTurn,
} from '../../api/harness';
import type { HandoffBrief } from '../../api/types';
import { dash, fmtDate, fmtDuration } from '../../lib/format';
import { Fields, KeyValueTable, Trunc, type AttrValue } from '../DetailParts';
import TraceView from '../TraceView';
import { Banner, ErrorBox } from '../ui';
import { HandoffBriefLine, turnHref } from '../agents/Escalation';
import { OutputFindings } from '../agents/OutputFindings';
import { TurnDecisionsTable } from '../agents/TestTurnCard';
import { RoutingSignalView } from '../harness/Catalog';
import { TierChip } from '../harness/Tiering';

export const STATUS_BADGE: Record<string, string> = {
  ok: 'good',
  error: 'bad',
  denied: 'bad',
  spawn_failed: 'bad',
  budget_exceeded: 'warn',
  timeout: 'warn',
  abandoned: 'warn',
  running: 'info',
};
const OUTCOME_BADGE: Record<string, string> = { allow: 'good', deny: 'bad' };
const POLICY_BADGE: Record<string, string> = {
  redact: 'warn',
  substitute: 'info',
  restrict_fallback: 'info',
};
const TRAFFIC_BADGE: Record<string, string> = { live: 'good', test: 'info' };

/** A link to another agent's run: that agent's Runs tab with the run opened (`/agents/:id?tab=runs&run=:runId`). */
export function runHref(agentId: number, runId: string): string {
  return `/agents/${agentId}?tab=runs&run=${encodeURIComponent(runId)}`;
}

/** A hosted run's policy decisions (deny, redact, budget, ...), one line each. */
export function DecisionList({ decisions }: { decisions: PolicyDecision[] }) {
  if (!decisions.length) return <p className="muted small">No deny, redact or budget decision.</p>;
  return (
    <ul className="list-tight" aria-label="Policy decisions">
      {decisions.map((d, i) => (
        <li key={i}>
          <span className={`badge ${POLICY_BADGE[d.decision] ?? 'bad'}`}>{d.decision}</span>{' '}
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

export interface ClassificationInfo {
  data_classification?: DataClassification | null;
  classification_reasons?: ClassificationReasons | null;
}

const LEVEL_BADGE: Record<string, string> = { confidential: 'warn', restricted: 'bad' };

/** The request's data classification and every reason for it (add-classification-aware-model-routing). */
export function ClassificationView({ run }: { run: ClassificationInfo }) {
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

/** One recorded span: a fixed-width row (cut text, full on hover) that opens its tier, attributes and output. */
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

/** The spans a hosted runtime recorded for a run, each row opening its attributes and output. */
export function SpansTable({ spans }: { spans: RunSpan[] }) {
  return (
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
        {spans.map((s, i) => (
          <RunSpanRow key={i} span={s} index={i} />
        ))}
      </tbody>
    </table>
  );
}

// ------------------------------------------------------------------ the list
/** One row of the Runs list, whichever runtime ran it. */
export interface RunRowModel {
  id: string;
  /** the agent whose turn links point at (the run's own agent) */
  agentId: number;
  startedAt: string | null;
  status: string;
  traffic: string;
  revision: string;
  actor?: string | null;
  turnIds: number[];
  /** a run another agent routed here (a hosted child run) */
  routedHere?: boolean;
  routedTo: string[];
  usage: { llm_calls: number; tool_calls: number; tokens: number };
  decisions: Record<string, number>;
  handoffs: HandoffBrief[];
}

export function DecisionBadges({ counts }: { counts: Record<string, number> }) {
  const entries = Object.entries(counts).sort(([a], [b]) => a.localeCompare(b));
  if (!entries.length) return <span className="muted small">none</span>;
  return (
    <span className="row gap-sm">
      {entries.map(([d, n]) => (
        <span key={d} className={`badge ${OUTCOME_BADGE[d] ?? 'warn'}`}>
          {d} {n}
        </span>
      ))}
    </span>
  );
}

/** The Runs list's filters: traffic and status, the same for both runtimes. */
export function RunFilters({
  traffic,
  onTraffic,
  trafficOptions,
  status,
  onStatus,
  statusOptions,
}: {
  traffic: string;
  onTraffic: (v: string) => void;
  trafficOptions: string[];
  status: string;
  onStatus: (v: string) => void;
  statusOptions: string[];
}) {
  return (
    <div className="row">
      <label htmlFor="run-traffic">Traffic</label>
      <select id="run-traffic" value={traffic} onChange={(e) => onTraffic(e.target.value)}>
        <option value="">All</option>
        {trafficOptions.map((t) => (
          <option key={t} value={t}>
            {t[0].toUpperCase() + t.slice(1)}
          </option>
        ))}
      </select>
      <label htmlFor="run-status">Status</label>
      <select id="run-status" value={status} onChange={(e) => onStatus(e.target.value)}>
        <option value="">All</option>
        {statusOptions.map((s) => (
          <option key={s} value={s}>
            {s.replace('_', ' ')}
          </option>
        ))}
      </select>
    </div>
  );
}

/** The Runs list: started, turn, run, status, traffic, revision, by, usage, decisions, and where it went. */
export function RunsTable({
  rows,
  openId,
  onOpen,
}: {
  rows: RunRowModel[];
  openId: string | null;
  onOpen: (id: string) => void;
}) {
  return (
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
            <th scope="col">By</th>
            <th scope="col">Usage</th>
            <th scope="col">Decisions</th>
            <th scope="col">Routed to · person</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.id} className={openId === r.id ? 'selected' : undefined}>
              <td className="small">{fmtDate(r.startedAt)}</td>
              <td className="small">
                {r.turnIds.length
                  ? r.turnIds.map((t, i) => (
                      <span key={t}>
                        {i > 0 && ', '}
                        <Link to={turnHref(r.agentId, t)}>#{t}</Link>
                      </span>
                    ))
                  : dash}
              </td>
              <td>
                <button type="button" className="link" onClick={() => onOpen(r.id)}>
                  {r.id.slice(0, 8)}
                  {r.routedHere ? ' (routed)' : ''}
                </button>
              </td>
              <td>
                <span className={`badge ${STATUS_BADGE[r.status] ?? ''}`}>
                  {r.status.replace('_', ' ')}
                </span>
              </td>
              <td>
                <span className={`badge ${TRAFFIC_BADGE[r.traffic] ?? ''}`}>{r.traffic}</span>
              </td>
              <td className="small">{r.revision}</td>
              <td className="small">{r.actor ?? dash}</td>
              <td className="small">
                {r.usage.llm_calls} model, {r.usage.tool_calls} tool calls, {r.usage.tokens} tokens
              </td>
              <td>
                <DecisionBadges counts={r.decisions} />
              </td>
              <td className="small">
                {r.routedTo.join(', ')}
                {r.handoffs.map((b) => (
                  <div key={b.id}>
                    <HandoffBriefLine brief={b} agentId={r.agentId} />
                  </div>
                ))}
                {!r.routedTo.length && !r.handoffs.length && dash}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

// ------------------------------------------------------------------ the detail
/** A link from one run to another (a hosted run's parent or child), in place when the ledger can open it. */
export interface RunLinkModel {
  agentId: number;
  agentName: string | null;
  runId: string;
  status: string;
}

/** A run's detail, whichever runtime ran it. */
export interface RunDetailModel {
  id: string;
  agentId: number;
  agentName: string | null;
  status: string;
  traffic: string;
  revision: string;
  startedAt: string | null;
  endedAt: string | null;
  actor?: string | null;
  durationMs?: number | null;
  usage: { llm_calls: number; tool_calls: number; tokens: number; cost?: number | null };
  input: string;
  systemPrompt?: string | null;
  skills?: string[];
  exitCode?: number | null;
  stderr?: string | null;
  error?: string | null;
  /** runtime-specific fields (spec hash, difficulty, routed as, ...) */
  extraFields?: [string, ReactNode][];
  classification?: ClassificationInfo | null;
  routing?: RoutingRecord | null;
  routedFrom?: RunLinkModel | null;
  routedTo: RunLinkModel[];
  handoffs: HandoffBrief[];
  turns: RunTurn[];
}

function fmtMsShort(ms: number): string {
  return ms >= 90_000
    ? `${Math.floor(ms / 60_000)}m ${Math.round((ms % 60_000) / 1000)}s`
    : `${(ms / 1000).toFixed(1)} s`;
}

/** One turn of a run: who answered (the agent, or one it routed to), the answer, its policy and control-plane
 * decisions, and its spans - the runtime's recorded spans for a hosted turn, else the trace's waterfall - open to
 * click through. */
export function RunTurnCard({ turn, ownAgentId }: { turn: RunTurn; ownAgentId: number }) {
  const routed = turn.role === 'handoff';
  const spans = turn.spans ?? [];
  return (
    <section className="card stack" aria-label={`Turn ${turn.turn_id ?? turn.external_id}`}>
      <div className="card-head">
        <h3 className="card-title-h3">
          {turn.turn_id != null ? (
            <Link to={turnHref(turn.agent_id, turn.turn_id)}>Turn #{turn.turn_id}</Link>
          ) : (
            `Turn ${turn.external_id}`
          )}
        </h3>
        <span className="badge">
          {routed ? 'routed to ' : ''}
          {turn.agent_id !== ownAgentId ? (
            <Link to={`/agents/${turn.agent_id}`}>
              {turn.agent_name ?? `agent ${turn.agent_id}`}
            </Link>
          ) : (
            (turn.agent_name ?? `agent ${turn.agent_id}`)
          )}
        </span>
        <span className={`badge ${TRAFFIC_BADGE[turn.traffic] ?? ''}`}>{turn.traffic} traffic</span>
        {turn.governance_revision != null && (
          <span className="badge">revision {turn.governance_revision}</span>
        )}
        <span className={`badge ${STATUS_BADGE[turn.status] ?? 'bad'}`}>{turn.status}</span>
        <span className="muted small">
          {turn.usage.llm_calls} model, {turn.usage.tool_calls} tool calls, {turn.usage.tokens}{' '}
          tokens
        </span>
      </div>
      {routed && (
        <details className="small">
          <summary>Input it received</summary>
          <pre className="output">{turn.input || '(empty)'}</pre>
        </details>
      )}
      <div className="field">
        <span className="small muted">Answer</span>
        <pre className="output">{turn.output || '(no answer)'}</pre>
      </div>
      {turn.error && <div className="field-error">Error: {turn.error}</div>}
      <OutputFindings detail={turn.governance_detail} />
      {turn.policy_decisions && turn.policy_decisions.length > 0 && (
        <DecisionList decisions={turn.policy_decisions} />
      )}
      {turn.decisions.length > 0 ? (
        <TurnDecisionsTable decisions={turn.decisions} />
      ) : (
        <p className="muted small mt-0">No control-plane decision.</p>
      )}
      {spans.length > 0 ? (
        <>
          <SpansTable spans={spans} />
          <TraceView traceId={turn.trace_id} />
        </>
      ) : (
        <TraceView traceId={turn.trace_id} defaultExpanded />
      )}
    </section>
  );
}

/** A run's detail: what was asked, how it was routed and classified, what went to a person, and every turn. */
export function RunDetailView({
  run,
  onOpenRun,
}: {
  run: RunDetailModel;
  /** opens a linked run in place (the ledger); without it, links go to that agent's Runs tab */
  onOpenRun?: (agentId: number, runId: string) => void;
}) {
  const link = (l: RunLinkModel) => {
    const label = `${l.agentName ?? `agent ${l.agentId}`} run ${l.runId.slice(0, 8)}`;
    return onOpenRun ? (
      <button
        type="button"
        className="link trunc detail-link"
        title={label}
        onClick={() => onOpenRun(l.agentId, l.runId)}
      >
        {label}
      </button>
    ) : (
      <Link className="trunc" title={label} to={runHref(l.agentId, l.runId)}>
        {label}
      </Link>
    );
  };
  const u = run.usage;
  const duration =
    run.durationMs != null
      ? fmtMsShort(run.durationMs)
      : run.startedAt && run.endedAt
        ? fmtDuration(run.startedAt, run.endedAt)
        : null;
  const links = [
    ...(run.routedFrom ? [{ dir: 'Routed from', ...run.routedFrom }] : []),
    ...run.routedTo.map((c) => ({ dir: 'Routed to', ...c })),
  ];
  return (
    <div className="stack run-detail" aria-label={`Run ${run.id}`}>
      <div className="card-head">
        <h2>Run {run.id.slice(0, 8)}</h2>
        <span className={`badge ${STATUS_BADGE[run.status] ?? ''}`}>
          {run.status.replace('_', ' ')}
        </span>
        <span className={`badge ${TRAFFIC_BADGE[run.traffic] ?? ''}`}>{run.traffic} traffic</span>
        <span className="badge">revision {run.revision}</span>
        <Trunc text={run.id} className="mono small muted run-detail-id" />
      </div>
      <Fields
        items={[
          ['Agent', run.agentName],
          [
            'Started',
            run.startedAt
              ? `${fmtDate(run.startedAt)}${run.actor ? ` by ${run.actor}` : ''}`
              : null,
          ],
          ['Duration', duration],
          ['Model calls', String(u.llm_calls)],
          ['Tool calls', String(u.tool_calls)],
          ['Tokens', String(u.tokens)],
          ['Cost', u.cost != null ? `$${u.cost.toFixed(4)}` : null],
          ['Exit code', run.exitCode != null ? String(run.exitCode) : null],
          ['Skills', run.skills && run.skills.length ? run.skills.join(', ') : null],
          ...(run.extraFields ?? []),
        ]}
      />
      {run.error && <ErrorBox error={run.error} />}
      <div className="small">
        <strong>Input</strong>
        <pre className="output">{run.input || '(empty)'}</pre>
      </div>
      {run.systemPrompt && (
        <details className="small">
          <summary>System prompt</summary>
          <pre className="output">{run.systemPrompt}</pre>
        </details>
      )}
      {run.stderr && (
        <details open={run.status !== 'ok' || undefined}>
          <summary className="small">Process stderr</summary>
          <pre className="output" aria-label="Process stderr">
            {run.stderr}
          </pre>
        </details>
      )}

      {run.classification?.data_classification && <ClassificationView run={run.classification} />}
      {run.routing && <RoutingSignalView record={run.routing} />}
      {links.length > 0 && (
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
            {links.map((l) => (
              <tr key={`${l.dir}-${l.runId}`}>
                <td className="muted">{l.dir}</td>
                <td>{link(l)}</td>
                <td>
                  <span className={`badge ${STATUS_BADGE[l.status] ?? ''}`}>{l.status}</span>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {run.handoffs.length > 0 && (
        <div className="stack" aria-label="Hand-offs to a person">
          <h3 className="detail-subhead">Hand-offs to a person</h3>
          {run.handoffs.map((b) => (
            <div key={b.id}>
              <HandoffBriefLine brief={b} agentId={run.agentId} />
            </div>
          ))}
        </div>
      )}

      <h3 className="detail-subhead">Turns ({run.turns.length})</h3>
      {run.status === 'running' && (
        <Banner kind="info">
          This run is still in progress - its turns appear as they finish.
        </Banner>
      )}
      {run.turns.length === 0 && run.status !== 'running' && (
        <p className="muted small">This run recorded no turn.</p>
      )}
      {run.turns.map((t) => (
        <RunTurnCard key={`${t.agent_id}-${t.external_id}`} turn={t} ownAgentId={run.agentId} />
      ))}
    </div>
  );
}
