import { useEffect, useRef, useState } from 'react';
import {
  useExternalTestRun,
  useExternalTestRuns,
  type ExternalTestRun,
  type ExternalTestRunDetail,
} from '../../api/harness';
import { fmtDate } from '../../lib/format';
import { Banner, Empty, ErrorBox, Spinner } from '../ui';
import TestTurnCard from './TestTurnCard';

const STATUS_BADGE: Record<string, string> = {
  ok: 'good',
  running: 'info',
  error: 'bad',
  spawn_failed: 'bad',
  timeout: 'warn',
  abandoned: 'warn',
};
const DECISION_BADGE: Record<string, string> = { allow: 'good', deny: 'bad' };

function revisionLabel(r: Pick<ExternalTestRun, 'requested_revision' | 'governance_revision'>) {
  return `${r.requested_revision} · ${r.governance_revision ?? '-'}`;
}

function DecisionBadges({ counts }: { counts: Record<string, number> }) {
  const entries = Object.entries(counts).sort(([a], [b]) => a.localeCompare(b));
  if (!entries.length) return <span className="muted small">none</span>;
  return (
    <span className="row gap-sm">
      {entries.map(([d, n]) => (
        <span key={d} className={`badge ${DECISION_BADGE[d] ?? 'warn'}`}>
          {d} {n}
        </span>
      ))}
    </span>
  );
}

function RunDetail({ run }: { run: ExternalTestRunDetail }) {
  return (
    <div className="stack">
      <div className="card-head">
        <h2>Run {run.id.slice(0, 8)}</h2>
        <span className={`badge ${STATUS_BADGE[run.status] ?? ''}`}>{run.status}</span>
        <span className="badge">revision {revisionLabel(run)}</span>
        <span className={`badge ${run.traffic === 'live' ? 'good' : 'info'}`}>
          {run.traffic} traffic
        </span>
      </div>
      <dl className="small mt-0">
        <dt>Started</dt>
        <dd>
          {fmtDate(run.started_at)} <span className="muted">by {run.actor}</span>
          {run.ended_at ? ` · ended ${fmtDate(run.ended_at)}` : ''}
        </dd>
        <dt>Input</dt>
        <dd>
          <pre className="output">{run.input}</pre>
        </dd>
        {run.system_prompt && (
          <>
            <dt>System prompt</dt>
            <dd>
              <pre className="output">{run.system_prompt}</pre>
            </dd>
          </>
        )}
        {run.skills.length > 0 && (
          <>
            <dt>Skills</dt>
            <dd>{run.skills.join(', ')}</dd>
          </>
        )}
        {run.returncode != null && (
          <>
            <dt>Exit code</dt>
            <dd>{run.returncode}</dd>
          </>
        )}
      </dl>
      {run.stderr && (
        <details open={run.status !== 'ok' || undefined}>
          <summary className="small">Process stderr</summary>
          <pre className="output" aria-label="Process stderr">
            {run.stderr}
          </pre>
        </details>
      )}
      {run.status === 'running' && (
        <Banner kind="info">
          This run is still in progress - its turns appear as they finish.
        </Banner>
      )}
      {run.turns.length === 0 && run.status !== 'running' && (
        <p className="muted small">The script reported no turn.</p>
      )}
      {run.turns.map((t) => (
        <TestTurnCard
          key={`${t.agent_id}-${t.turn_id}`}
          turn={t}
          decisions={t.decisions}
          handoff={
            t.role === 'handoff'
              ? { agentId: t.agent_id, agentName: t.agent_name, turnId: t.turn_id }
              : undefined
          }
        />
      ))}
    </div>
  );
}

/** add-external-test-run-ledger: an external agent's Runs tab - its Test console runs, newest first, each with the
 * revision it ran under and a summary over its turns (a router's hand-off children included). `?tab=runs&run=<id>`
 * opens one run. */
export default function ExternalRunLedger({
  agentId,
  initialRunId = null,
}: {
  agentId: number;
  initialRunId?: string | null;
}) {
  const [status, setStatus] = useState('');
  const [open, setOpen] = useState<string | null>(initialRunId);
  const detailRef = useRef<HTMLElement>(null);
  const { data: runs, isLoading, error } = useExternalTestRuns(agentId, status || undefined);
  const { data: detail, error: detailError } = useExternalTestRun(agentId, open);
  const openedId = detail?.id;
  useEffect(() => {
    if (openedId && initialRunId) detailRef.current?.scrollIntoView?.({ block: 'start' });
  }, [openedId, initialRunId]);

  return (
    <div className="stack">
      <p className="small muted mt-0">
        Every Test console run of this agent: the revision it ran under, what the control plane
        decided and what it cost. A live run is an ordinary live turn (Live feed, evaluated); a test
        run is never evaluated or counted in live statistics.
      </p>
      <div className="row">
        <label htmlFor="ext-run-status">Status</label>
        <select id="ext-run-status" value={status} onChange={(e) => setStatus(e.target.value)}>
          <option value="">All</option>
          {Object.keys(STATUS_BADGE).map((s) => (
            <option key={s} value={s}>
              {s}
            </option>
          ))}
        </select>
      </div>
      {isLoading && <Spinner label="Loading runs" />}
      {!!error && <ErrorBox error={error} />}
      {runs && runs.length === 0 && (
        <Empty title="No test runs yet">
          <p>Runs from the Test console appear here.</p>
        </Empty>
      )}
      {runs && runs.length > 0 && (
        <div className="table-wrap">
          <table aria-label="Test runs">
            <thead>
              <tr>
                <th scope="col">Started</th>
                <th scope="col">Status</th>
                <th scope="col">Revision</th>
                <th scope="col">Traffic</th>
                <th scope="col">By</th>
                <th scope="col">Turns</th>
                <th scope="col">Usage</th>
                <th scope="col">Decisions</th>
                <th scope="col">Run</th>
              </tr>
            </thead>
            <tbody>
              {runs.map((r) => (
                <tr key={r.id} className={open === r.id ? 'selected' : undefined}>
                  <td className="small">{fmtDate(r.started_at)}</td>
                  <td>
                    <span className={`badge ${STATUS_BADGE[r.status] ?? ''}`}>{r.status}</span>
                  </td>
                  <td>{revisionLabel(r)}</td>
                  <td>
                    <span className={`badge ${r.traffic === 'live' ? 'good' : 'info'}`}>
                      {r.traffic}
                    </span>
                  </td>
                  <td className="small">{r.actor}</td>
                  <td>{r.turns}</td>
                  <td className="small">
                    {r.usage.llm_calls} model, {r.usage.tool_calls} tool calls, {r.usage.tokens}{' '}
                    tokens
                  </td>
                  <td>
                    <DecisionBadges counts={r.decisions} />
                  </td>
                  <td>
                    <button type="button" className="link" onClick={() => setOpen(r.id)}>
                      {r.id.slice(0, 8)}
                    </button>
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
          <RunDetail run={detail} />
        </section>
      )}
    </div>
  );
}
