import { useState } from 'react';
import { ApiError } from '../../api/client';
import {
  specIssues,
  useCreateRevision,
  useRevision,
  useRevisionAction,
  useRevisions,
  useValidateGovernanceSpec,
  type LifecycleOp,
  type Revision,
  type SpecIssue,
} from '../../api/harness';
import type { Agent } from '../../api/types';
import { fmtDate } from '../../lib/format';
import { Banner, ErrorBox, Spinner } from '../ui';
import { SpecIssueList } from '../harness/HostedAgentForm';
import RevisionDiff from '../harness/RevisionDiff';
import { EscalationBlock, type EscalationSpec } from './Escalation';

/** add-external-agent-policy-specs: where each hook of an external agent's policy is checked, and whether the
 * platform can enforce it there. `output` is only seen once the agent reports its turn. */
export const HOOK_EFFECT: Record<string, { where: string; enforced: boolean }> = {
  input: { where: 'each model call through the gateway, and each catalog route', enforced: true },
  pre_model: { where: 'each model call through the gateway', enforced: true },
  pre_tool: { where: 'each connector tool call (its arguments)', enforced: true },
  post_tool: { where: 'each connector tool call (its result)', enforced: true },
  output: { where: 'the final answer, when the turn is reported', enforced: false },
};

export const AUDIT_ONLY_NOTE =
  'Audit only: the platform checks the answer after the agent has already returned it, so it can redact the ' +
  'stored copy and flag the turn, but cannot stop the user from seeing it.';

const STATUS_BADGE: Record<string, string> = {
  active: 'good',
  staged: 'info',
  draft: '',
  retired: 'warn',
};
const OP_LABEL: Record<LifecycleOp, string> = {
  stage: 'Stage',
  unstage: 'Unstage',
  promote: 'Promote',
  rollback: 'Roll back to this',
};

/** No evaluation gate for an external agent: a draft is staged (and tested in the Test console) before promotion. */
function actionsFor(rev: Revision): LifecycleOp[] {
  if (rev.status === 'draft') return ['stage'];
  if (rev.status === 'staged') return ['unstage', 'promote'];
  if (rev.status === 'retired' && rev.activated_at) return ['rollback'];
  return [];
}

type PolicyDoc = { id: string; type: string; hooks: string[]; action?: string; enabled?: boolean };

/** The policies of a governance spec, each hook marked enforced or audit only. */
export function PolicyTable({ policies }: { policies: PolicyDoc[] }) {
  if (!policies.length)
    return <p className="muted small">No agent policies - only the org baseline&apos;s apply.</p>;
  return (
    <div className="table-wrap">
      <table aria-label="Agent policies">
        <thead>
          <tr>
            <th scope="col">Policy</th>
            <th scope="col">Type</th>
            <th scope="col">Action</th>
            <th scope="col">Hooks</th>
          </tr>
        </thead>
        <tbody>
          {policies.map((p) => (
            <tr key={p.id}>
              <td>
                <code>{p.id}</code>
                {p.enabled === false && <span className="badge ml-sm">disabled</span>}
              </td>
              <td>{p.type}</td>
              <td>{p.action ?? '-'}</td>
              <td>
                {p.hooks.map((h) => {
                  const effect = HOOK_EFFECT[h];
                  return (
                    <span
                      key={h}
                      className={`badge mr-sm ${effect?.enforced === false ? 'warn' : 'info'}`}
                      title={
                        effect
                          ? `${effect.where}${effect.enforced ? '' : ` - ${AUDIT_ONLY_NOTE}`}`
                          : h
                      }
                    >
                      {h}
                      {effect?.enforced === false ? ' · audit only' : ''}
                    </span>
                  );
                })}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {policies.some((p) => p.hooks.includes('output')) && (
        <p className="small muted">{AUDIT_ONLY_NOTE}</p>
      )}
    </div>
  );
}

function SpecEditor({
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
  const [result, setResult] = useState<string | null>(null);
  const check = useValidateGovernanceSpec(agentId);
  const create = useCreateRevision(agentId);
  const onCheck = () => {
    setResult(null);
    check.mutate(text, {
      onSuccess: (r) => {
        setIssues(r.errors);
        if (r.ok)
          setResult(
            r.audit_only_policies.length
              ? `The spec is valid. Audit only: ${r.audit_only_policies.join(', ')}.`
              : 'The spec is valid.',
          );
      },
    });
  };
  const save = (e: React.FormEvent) => {
    e.preventDefault();
    setIssues([]);
    setResult(null);
    create.mutate(
      { spec: text, note: note || undefined },
      {
        onSuccess: (r) => {
          setResult(
            r.created
              ? `Saved as draft revision ${r.number}. Stage it to try it in the Test console.`
              : `Unchanged - identical to revision ${r.number}.`,
          );
          if (r.created) onDone();
        },
        onError: (err) => err instanceof ApiError && setIssues(specIssues(err.detail)),
      },
    );
  };
  return (
    <form className="card stack" onSubmit={save} aria-label="New governance revision">
      <h3 className="card-title-h3">New revision</h3>
      <p className="small muted">
        Hooks:{' '}
        {Object.entries(HOOK_EFFECT)
          .map(([h, e]) => `${h} - ${e.where}${e.enforced ? '' : ' (audit only)'}`)
          .join('; ')}
        . <code>post_model</code> is not enforced for external agents.
      </p>
      <div className="field">
        <label htmlFor="gov-spec">Agent spec</label>
        <textarea
          id="gov-spec"
          rows={18}
          className="mono"
          value={text}
          onChange={(e) => setText(e.target.value)}
        />
      </div>
      <div className="field">
        <label htmlFor="gov-note">Note</label>
        <input
          id="gov-note"
          value={note}
          onChange={(e) => setNote(e.target.value)}
          placeholder="What changed and why"
        />
      </div>
      <SpecIssueList issues={issues} />
      {(create.error || check.error) && !issues.length && (
        <ErrorBox error={create.error ?? check.error} />
      )}
      {result && <Banner kind="info">{result}</Banner>}
      <div className="row">
        <button type="button" className="secondary" onClick={onCheck} disabled={check.isPending}>
          Check
        </button>
        <button type="submit" disabled={create.isPending}>
          Save as draft
        </button>
      </div>
    </form>
  );
}

/** An external agent's Harness tab (add-external-agent-policy-specs): its spec (`ExternalAgentSpec`) - data classification, enforcement
 * mode, policy fallbacks, connectors, policies and budgets as versioned revisions - staged, tested in the Test
 * console, then promoted (no evaluation gate) - enforced by the control plane after the org baseline. */
export default function GovernanceSpecPanel({ agent }: { agent: Agent }) {
  const { data: revisions, isLoading, error } = useRevisions(agent.id);
  const activeNumber = revisions?.find((r) => r.status === 'active')?.number ?? null;
  const { data: active } = useRevision(agent.id, activeNumber);
  const action = useRevisionAction(agent.id);
  const [editing, setEditing] = useState(false);
  const [message, setMessage] = useState<string | null>(null);

  if (isLoading) return <Spinner label="Loading governance spec" />;
  if (error) return <ErrorBox error={error} title="Could not load this agent's governance spec." />;
  const ackNeeded =
    action.error instanceof ApiError && action.error.code === 'ack_required'
      ? ((action.error.detail as { provider?: string } | undefined)?.provider ?? null)
      : null;
  const run = (op: LifecycleOp, number: number, acks: string[] = []) => {
    setMessage(null);
    action.mutate(
      { op, number, providerAcks: acks },
      {
        onSuccess: (r) =>
          setMessage(`Revision ${number}: ${r.status ?? r.revision?.status ?? op}.`),
      },
    );
  };
  const spec = (active?.spec ?? {}) as {
    data_classification?: string;
    enforcement_mode?: string;
    connectors?: string[];
    policy_fallbacks?: Record<string, string>;
    budgets?: Record<string, number>;
    policies?: PolicyDoc[];
    escalation?: EscalationSpec | null;
  };

  return (
    <div className="stack">
      {message && <Banner kind="info">{message}</Banner>}
      {ackNeeded ? (
        <Banner kind="warn">
          This revision uses a policy fallback from <strong>{ackNeeded}</strong>, which sends this
          agent&apos;s conversations to that provider. Acknowledge it in the agent&apos;s settings,
          then retry.
        </Banner>
      ) : (
        action.error && <ErrorBox error={action.error} title="That action failed." />
      )}
      <section className="card stack" aria-labelledby="gov-active-h">
        <div className="card-head">
          <h2 id="gov-active-h">Active governance</h2>
          {active ? (
            <span className="badge good">revision {active.number}</span>
          ) : (
            <span className="badge warn">no active revision</span>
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
        <p className="small muted mt-0">
          Enforced by the control plane on every call through the gateway, connectors and catalog
          routes - after the org baseline, which an agent can add to but never weaken.
        </p>
        <dl className="kv-fields">
          <dt>Data classification</dt>
          <dd>{spec.data_classification ?? '-'}</dd>
          <dt>Enforcement</dt>
          <dd>{spec.enforcement_mode ?? '-'}</dd>
          <dt>Connectors</dt>
          <dd>{spec.connectors?.length ? spec.connectors.join(', ') : 'none'}</dd>
          <dt>Policy fallbacks</dt>
          <dd>
            {Object.entries(spec.policy_fallbacks ?? {})
              .map(([k, v]) => `${k} → ${v}`)
              .join(', ') || 'none'}
          </dd>
          <dt>Per-turn budgets</dt>
          <dd>
            {Object.entries(spec.budgets ?? {})
              .map(([k, v]) => `${k} ${v}`)
              .join(', ') || 'the org caps'}
          </dd>
        </dl>
        <PolicyTable policies={spec.policies ?? []} />
        {active && <EscalationBlock escalation={spec.escalation} runtime="external" />}
        {active?.spec_yaml && (
          <details>
            <summary>YAML</summary>
            <pre className="output" aria-label="Active governance spec YAML">
              {active.spec_yaml}
            </pre>
          </details>
        )}
      </section>

      {editing && active?.spec_yaml && (
        <SpecEditor
          agentId={agent.id}
          initial={active.spec_yaml}
          onDone={() => setEditing(false)}
        />
      )}

      <section className="card" aria-labelledby="gov-revisions-h">
        <h2 id="gov-revisions-h">Revisions</h2>
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th scope="col">#</th>
                <th scope="col">Status</th>
                <th scope="col">Created</th>
                <th scope="col">Note</th>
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
      <RevisionDiff agentId={agent.id} revisions={revisions ?? []} />
    </div>
  );
}
