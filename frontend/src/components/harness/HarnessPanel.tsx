import { useState } from 'react';
import { ApiError } from '../../api/client';
import {
  specIssues,
  useCreateRevision,
  useGate,
  useHostedAgent,
  useRevision,
  useRevisionAction,
  useRevisions,
  type GateResult,
  type LifecycleOp,
  type Revision,
  type SpecIssue,
} from '../../api/harness';
import { fmtDate } from '../../lib/format';
import { Banner, ErrorBox, Spinner } from '../ui';
import { SpecIssueList } from './HostedAgentForm';
import RevisionDiff from './RevisionDiff';
import { TierTable } from './Tiering';
import { EscalationBlock, type EscalationSpec } from '../agents/Escalation';

const STATUS_BADGE: Record<string, string> = {
  active: 'good',
  staged: 'info',
  draft: '',
  retired: 'warn',
};
const GATE_BADGE: Record<string, string> = {
  passed: 'good',
  failed: 'bad',
  error: 'bad',
  waiting: 'info',
  running: 'info',
};

function pct(v: number | null | undefined) {
  return v === null || v === undefined ? '-' : `${Math.round(v * 100)}%`;
}

/** A gate's verdict and per-case outcomes; polls while it is still waiting or running. */
export function GateView({
  agentId,
  number,
  initial,
}: {
  agentId: number;
  number: number;
  initial: GateResult;
}) {
  const live = initial.status === 'waiting' || initial.status === 'running';
  const { data } = useGate(agentId, live ? number : null, live);
  const gate = data?.gate ?? initial;
  return (
    <div className="small" aria-label={`Gate for revision ${number}`}>
      <span className={`badge ${GATE_BADGE[gate.status] ?? ''}`}>gate {gate.status}</span>{' '}
      {gate.status === 'waiting' && (
        <span className="muted">waiting for a benchmark measurement to finish…</span>
      )}
      {gate.pass_rate !== undefined && gate.pass_rate !== null && (
        <span>
          pass rate {pct(gate.pass_rate)} (min {pct(gate.min_pass_rate)}), {gate.passed}/
          {gate.scored} scored
          {gate.unscored ? `, ${gate.unscored} unscored` : ''}
        </span>
      )}
      {gate.reason && <span className="muted"> {gate.reason}</span>}
      {gate.error && <span className="muted"> {gate.error}</span>}
      {!!gate.cases?.length && gate.status !== 'running' && (
        <details>
          <summary>{gate.cases.length} case(s)</summary>
          <ul className="list-tight">
            {gate.cases.map((c) => (
              <li key={c.case_id}>
                <span
                  className={`badge ${c.verdict === 'passed' ? 'good' : c.verdict === 'failed' ? 'bad' : ''}`}
                >
                  {c.verdict}
                </span>{' '}
                {c.title || `case ${c.case_id}`}{' '}
                <span className="muted">
                  ({c.category}, {c.outcome})
                </span>
              </li>
            ))}
          </ul>
        </details>
      )}
    </div>
  );
}

function actionsFor(rev: Revision): LifecycleOp[] {
  if (rev.status === 'draft') return ['stage', 'promote'];
  if (rev.status === 'staged') return ['unstage', 'promote'];
  if (rev.status === 'retired' && rev.activated_at) return ['rollback'];
  return [];
}

const OP_LABEL: Record<LifecycleOp, string> = {
  stage: 'Stage',
  unstage: 'Unstage',
  promote: 'Promote',
  rollback: 'Roll back to this',
};

function RevisionEditor({
  agentId,
  initial,
  onDone,
}: {
  agentId: number;
  initial: string;
  onDone: () => void;
}) {
  const [text, setText] = useState(initial);
  const [note, setNote] = useState('');
  const [issues, setIssues] = useState<SpecIssue[]>([]);
  const create = useCreateRevision(agentId);
  const [result, setResult] = useState<string | null>(null);
  const save = (e: React.FormEvent) => {
    e.preventDefault();
    setIssues([]);
    create.mutate(
      { spec: text, note: note || undefined },
      {
        onSuccess: (r) => {
          setResult(
            r.created
              ? `Saved as draft revision ${r.number}.`
              : `Unchanged - identical to revision ${r.number}.`,
          );
          if (r.created) onDone();
        },
        onError: (err) => err instanceof ApiError && setIssues(specIssues(err.detail)),
      },
    );
  };
  return (
    <form className="card stack" onSubmit={save} aria-label="New revision">
      <h3 className="card-title-h3">New revision</h3>
      <div className="field">
        <label htmlFor="rev-spec">Spec</label>
        <textarea
          id="rev-spec"
          rows={18}
          className="mono"
          value={text}
          onChange={(e) => setText(e.target.value)}
        />
      </div>
      <div className="field">
        <label htmlFor="rev-note">Note</label>
        <input
          id="rev-note"
          value={note}
          onChange={(e) => setNote(e.target.value)}
          placeholder="What changed and why"
        />
      </div>
      <SpecIssueList issues={issues} />
      {create.error && !issues.length && <ErrorBox error={create.error} />}
      {result && <Banner kind="info">{result}</Banner>}
      <div className="row">
        <button type="submit" disabled={create.isPending}>
          Save as draft
        </button>
      </div>
    </form>
  );
}

/** The agent page's Harness tab: the active spec (read-only), every revision with its lifecycle actions and gate
 * results, and a draft editor (spec `agent-harness-governance`). */
export default function HarnessPanel({ agentId }: { agentId: number }) {
  const { data: agent, isLoading, error } = useHostedAgent(agentId);
  const { data: revisions } = useRevisions(agentId);
  const activeNumber = agent?.active_revision?.number ?? null;
  const { data: active } = useRevision(agentId, activeNumber);
  const action = useRevisionAction(agentId);
  const [editing, setEditing] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const [last, setLast] = useState<{ op: LifecycleOp; number: number; acks: string[] } | null>(
    null,
  );

  if (isLoading) return <Spinner label="Loading harness" />;
  if (error) return <ErrorBox error={error} title="Could not load this hosted agent." />;
  if (!agent) return null;
  // A revision naming a hosted provider this agent has not acknowledged yet (same rule as registration).
  const ackNeeded =
    action.error instanceof ApiError && action.error.code === 'ack_required'
      ? ((action.error.detail as { provider?: string } | undefined)?.provider ?? null)
      : null;

  const run = (op: LifecycleOp, number: number, acks: string[] = []) => {
    setMessage(null);
    setLast({ op, number, acks });
    action.mutate(
      { op, number, providerAcks: acks },
      {
        onSuccess: (r) =>
          setMessage(
            r.status === 'gating'
              ? `Revision ${number} is staged and its evaluation gate is running; it is promoted if the gate passes.`
              : `Revision ${number}: ${r.status ?? r.revision?.status ?? op}.`,
          ),
      },
    );
  };

  return (
    <div className="stack">
      {message && <Banner kind="info">{message}</Banner>}
      {ackNeeded && last ? (
        <Banner kind="warn">
          Revision {last.number} uses a model from <strong>{ackNeeded}</strong>, which sends this
          agent&apos;s conversations to that provider.{' '}
          <button
            type="button"
            className="link"
            onClick={() => run(last.op, last.number, [...last.acks, ackNeeded])}
          >
            Acknowledge and {OP_LABEL[last.op].toLowerCase()}
          </button>
        </Banner>
      ) : (
        action.error && <ErrorBox error={action.error} title="That action failed." />
      )}

      <section className="card" aria-labelledby="active-spec-h">
        <div className="card-head">
          <h2 id="active-spec-h">Active spec</h2>
          {agent.active_revision ? (
            <span className="badge good">revision {agent.active_revision.number}</span>
          ) : (
            <span className="badge warn">no active revision</span>
          )}
          {agent.active_revision && (
            <code className="small muted" title="content hash">
              {agent.active_revision.spec_hash.slice(0, 12)}
            </code>
          )}
          <span className="spacer" />
          <button
            type="button"
            className="secondary"
            onClick={() => setEditing((v) => !v)}
            disabled={!active?.spec_yaml}
          >
            {editing ? 'Close editor' : 'Edit as new revision'}
          </button>
        </div>
        <TierTable spec={active?.spec} />
        {active?.spec && (
          <EscalationBlock
            escalation={(active.spec as { escalation?: EscalationSpec | null }).escalation}
            runtime="hosted"
          />
        )}
        {active?.spec_yaml ? (
          <pre className="output" aria-label="Active spec YAML">
            {active.spec_yaml}
          </pre>
        ) : (
          <p className="muted">No active revision yet.</p>
        )}
      </section>

      {editing && active?.spec_yaml && (
        <RevisionEditor
          agentId={agentId}
          initial={active.spec_yaml}
          onDone={() => setEditing(false)}
        />
      )}

      <section className="card" aria-labelledby="revisions-h">
        <h2 id="revisions-h">Revisions</h2>
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th scope="col">#</th>
                <th scope="col">Status</th>
                <th scope="col">Created</th>
                <th scope="col">Note</th>
                <th scope="col">Gate</th>
                <th scope="col">Actions</th>
              </tr>
            </thead>
            <tbody>
              {(revisions ?? [])
                .slice()
                .reverse()
                .map((rev) => (
                  <tr key={rev.id}>
                    <td>{rev.number}</td>
                    <td>
                      <span className={`badge ${STATUS_BADGE[rev.status] ?? ''}`}>
                        {rev.status}
                      </span>
                    </td>
                    <td className="small">
                      {fmtDate(rev.created_at)} <span className="muted">by {rev.created_by}</span>
                    </td>
                    <td className="small">{rev.note}</td>
                    <td>
                      {rev.gate_result ? (
                        <GateView agentId={agentId} number={rev.number} initial={rev.gate_result} />
                      ) : (
                        '-'
                      )}
                    </td>
                    <td>
                      <div className="row">
                        {actionsFor(rev).map((op) => (
                          <button
                            key={op}
                            type="button"
                            className={op === 'promote' ? '' : 'secondary'}
                            disabled={action.isPending}
                            onClick={() => run(op, rev.number)}
                          >
                            {OP_LABEL[op]}
                          </button>
                        ))}
                      </div>
                    </td>
                  </tr>
                ))}
            </tbody>
          </table>
        </div>
      </section>

      <RevisionDiff agentId={agentId} revisions={revisions ?? []} />
    </div>
  );
}
