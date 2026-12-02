import { useState } from 'react';
import { useAgentDecisions } from '../../api/hooks';
import { DATA_CLASSIFICATIONS, type Agent, type ControlDecisionRow } from '../../api/types';
import { fmtDate } from '../../lib/format';
import { Empty, ErrorBox, Spinner } from '../ui';
import GovernanceBadge from './GovernanceBadge';

const DECISION_BADGE: Record<string, string> = {
  allow: 'good',
  substitute: 'info',
  redact: 'info',
  deny: 'bad',
};

function reasonsText(row: ControlDecisionRow): string {
  return (row.reasons?.reasons ?? [])
    .map((r) => (r.source === 'policy' ? `policy ${r.policy}` : r.source))
    .join(', ');
}

/** add-shared-control-plane: how the control plane governs this external agent - its status over the last 7
 * days, its settings, and every decision (model calls, tool calls, routes) with the reasons behind it. */
export default function GovernancePanel({ agent }: { agent: Agent }) {
  const [decision, setDecision] = useState('');
  const [classification, setClassification] = useState('');
  const { data, isLoading, error } = useAgentDecisions(agent.id, { decision, classification });
  const status = agent.governance_status;
  const gov = agent.governance;
  return (
    <div className="stack">
      <section className="card" aria-label="Governance status">
        <div className="card-head">
          <h2>Governance</h2>
          <GovernanceBadge status={status} />
        </div>
        {status && (
          <p className="small mt-0">
            {status.turns ?? 0} turn(s) in the last 7 days
            {status.by_governance && Object.keys(status.by_governance).length > 0 && (
              <>
                {' '}
                (
                {Object.entries(status.by_governance)
                  .map(([g, n]) => `${n} ${g}`)
                  .join(', ')}
                )
              </>
            )}
            {!!status.would_deny && <> - {status.would_deny} call(s) would have been refused</>}
          </p>
        )}
        {status?.last_ungoverned_turn && (
          <p className="small field-error" role="alert">
            Turn <code>{status.last_ungoverned_turn.turn_id}</code> was{' '}
            {status.last_ungoverned_turn.governance}: {status.last_ungoverned_turn.reason}
          </p>
        )}
        {gov && (
          <dl className="small">
            <dt>Data classification</dt>
            <dd>{gov.data_classification}</dd>
            <dt>Enforcement</dt>
            <dd>{gov.enforcement_mode}</dd>
            <dt>Policy fallbacks</dt>
            <dd>
              {Object.entries(gov.policy_fallbacks)
                .map(([k, m]) => `${k}: ${m}`)
                .join(', ') || 'none'}
            </dd>
            <dt>Allowed connectors</dt>
            <dd>{gov.connector_allowlist.join(', ') || 'none'}</dd>
          </dl>
        )}
      </section>

      <section className="card stack" aria-label="Control-plane decisions">
        <div className="row wrap">
          <div className="field">
            <label htmlFor="decision-filter">Decision</label>
            <select
              id="decision-filter"
              value={decision}
              onChange={(e) => setDecision(e.target.value)}
            >
              <option value="">All</option>
              <option value="allow">allow</option>
              <option value="substitute">substitute</option>
              <option value="redact">redact</option>
              <option value="deny">deny</option>
            </select>
          </div>
          <div className="field">
            <label htmlFor="classification-filter">Classification</label>
            <select
              id="classification-filter"
              value={classification}
              onChange={(e) => setClassification(e.target.value)}
            >
              <option value="">All</option>
              {DATA_CLASSIFICATIONS.map((c) => (
                <option key={c} value={c}>
                  {c}
                </option>
              ))}
            </select>
          </div>
        </div>
        {isLoading && <Spinner label="Loading decisions" />}
        {!!error && <ErrorBox error={error} />}
        {data && data.length === 0 && <Empty title="No control-plane decisions" />}
        {data && data.length > 0 && (
          <div className="table-wrap">
            <table aria-label="Decisions">
              <thead>
                <tr>
                  <th scope="col">When</th>
                  <th scope="col">Call</th>
                  <th scope="col">Decision</th>
                  <th scope="col">Classification</th>
                  <th scope="col">Why</th>
                </tr>
              </thead>
              <tbody>
                {data.map((d) => (
                  <tr key={d.id}>
                    <td className="small">{fmtDate(d.ts)}</td>
                    <td className="small">
                      {d.kind} <code>{d.model ?? d.group}</code>
                      {d.turn_id && <div className="muted">turn {d.turn_id}</div>}
                    </td>
                    <td>
                      <span className={`badge ${DECISION_BADGE[d.decision] ?? ''}`}>
                        {d.decision}
                      </span>
                      {d.would_decision && d.would_decision !== d.decision && (
                        <div className="small muted">would {d.would_decision} (monitor)</div>
                      )}
                    </td>
                    <td className="small">
                      {d.classification}
                      {reasonsText(d) && <div className="muted">from {reasonsText(d)}</div>}
                    </td>
                    <td className="small">
                      {d.code && <code>{d.code}</code>} {d.reason}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  );
}
