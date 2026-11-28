import { useState } from 'react';
import { Link } from 'react-router-dom';
import { useRun, useRuns, type HarnessRunDetail, type PolicyDecision } from '../../api/harness';
import { fmtDate, fmtMs } from '../../lib/format';
import { Empty, ErrorBox, Spinner } from '../ui';
import { RoutingSignalView } from './Catalog';
import { TierChip } from './Tiering';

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

/** One run's detail: its revision and hash, usage, policy decisions, spans and its hand-off links both ways. */
export function RunDetail({
  run,
  onOpen,
}: {
  run: HarnessRunDetail;
  onOpen?: (agentId: number, runId: string) => void;
}) {
  const link = (agentId: number, runId: string, label: string) =>
    onOpen ? (
      <button type="button" className="link" onClick={() => onOpen(agentId, runId)}>
        {label}
      </button>
    ) : (
      <Link to={`/agents/${agentId}`}>{label}</Link>
    );
  return (
    <div className="stack" aria-label={`Run ${run.id}`}>
      <div className="small">
        <span className={`badge ${STATUS_BADGE[run.status] ?? ''}`}>{run.status}</span>{' '}
        <span className="badge">{run.traffic}</span> revision {run.revision}{' '}
        <code className="muted">{run.spec_hash.slice(0, 12)}</code>
        {run.turn_id !== null && <span className="muted"> - turn #{run.turn_id}</span>}
      </div>
      {run.parent && (
        <div className="small">
          Handed off from{' '}
          {link(
            run.parent.agent_id,
            run.parent.id,
            `${run.parent.agent_name ?? 'agent'} run ${run.parent.id.slice(0, 8)}`,
          )}
        </div>
      )}
      {run.children.map((c) => (
        <div key={c.id} className="small">
          Handed off to{' '}
          {link(c.agent_id, c.id, `${c.agent_name ?? 'agent'} run ${c.id.slice(0, 8)}`)} ({c.status}
          )
        </div>
      ))}
      {run.error && <ErrorBox error={run.error} />}
      <div className="small muted">
        {run.usage.llm_calls} model call(s), {run.usage.tool_calls} tool call(s),{' '}
        {run.usage.total_tokens} tokens
        {run.usage.cost !== null && run.usage.cost !== undefined
          ? `, $${run.usage.cost.toFixed(4)}`
          : ''}
        , {fmtMs(run.usage.duration_ms)}
        {run.difficulty !== null && run.difficulty !== undefined && (
          <>
            , difficulty {run.difficulty.toFixed(2)} ({run.difficulty_source})
          </>
        )}
      </div>
      {run.data_classification && <ClassificationView run={run} />}
      {run.routing_signal && <RoutingSignalView record={run.routing_signal} />}
      {run.route_intent && (
        <div className="small muted">
          Routed here as intent <code>{run.route_intent}</code>
          {run.route_domain ? (
            <>
              , domain <code>{run.route_domain}</code>
            </>
          ) : null}
        </div>
      )}
      <DecisionList decisions={run.decisions} />
      <ol className="list-tight" aria-label="Spans">
        {run.spans.map((s, i) => (
          <li key={i}>
            <code>{s.name}</code>
            {s.kind && <span className="badge">{s.kind}</span>} <TierChip span={s} />{' '}
            {s.model && <span className="muted small">{s.model}</span>}
            {s.error && <span className="badge bad">error</span>}
          </li>
        ))}
      </ol>
    </div>
  );
}

/** The agent page's Runs tab: the run ledger, filterable by traffic type (spec `agent-harness-governance`). */
export default function RunLedger({ agentId }: { agentId: number }) {
  const [traffic, setTraffic] = useState('');
  const [open, setOpen] = useState<{ agentId: number; runId: string } | null>(null);
  const { data: runs, isLoading, error } = useRuns(agentId, traffic);
  const { data: detail } = useRun(open?.agentId ?? agentId, open?.runId ?? null);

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
                <th scope="col">Status</th>
                <th scope="col">Traffic</th>
                <th scope="col">Revision</th>
                <th scope="col">Usage</th>
                <th scope="col">Decisions</th>
                <th scope="col">Run</th>
              </tr>
            </thead>
            <tbody>
              {runs.map((r) => (
                <tr key={r.id}>
                  <td className="small">{fmtDate(r.started_at)}</td>
                  <td>
                    <span className={`badge ${STATUS_BADGE[r.status] ?? ''}`}>{r.status}</span>
                  </td>
                  <td>{r.traffic}</td>
                  <td>{r.revision}</td>
                  <td className="small">
                    {r.usage.llm_calls ?? 0} calls, {r.usage.total_tokens ?? 0} tokens
                  </td>
                  <td>{r.decision_count}</td>
                  <td>
                    <button
                      type="button"
                      className="link"
                      onClick={() => setOpen({ agentId, runId: r.id })}
                    >
                      {r.id.slice(0, 8)}
                      {r.parent_run_id ? ' (hand-off)' : ''}
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {detail && (
        <section className="card" aria-label="Run detail">
          <RunDetail run={detail} onOpen={(a, id) => setOpen({ agentId: a, runId: id })} />
        </section>
      )}
    </div>
  );
}
