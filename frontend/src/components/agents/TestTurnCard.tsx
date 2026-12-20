import type { ControlDecisionRow, TurnGovernanceDetail } from '../../api/types';
import TraceView from '../TraceView';
import { OutputFindings } from './OutputFindings';

/** What a test turn card shows - a turn from the turns API or from a test run's detail. */
export interface TestTurnView {
  external_id: string;
  status: string;
  output: string | null;
  governance_revision?: number | null;
  governance_detail?: TurnGovernanceDetail | null;
  trace_id: string | null;
  traffic?: string;
}

type PolicyRecord = {
  policy_id?: string;
  decision?: string;
  source?: string;
  meta?: { types?: string[] };
};

/** One turn's control-plane decisions, each with the revision it was made under and the test grant's outcome. */
export function TurnDecisionsTable({ decisions }: { decisions: ControlDecisionRow[] }) {
  return (
    <div className="table-wrap">
      <table aria-label="Decisions of this turn">
        <thead>
          <tr>
            <th scope="col">Call</th>
            <th scope="col">Decision</th>
            <th scope="col">Revision</th>
            <th scope="col">Classification</th>
            <th scope="col">Policies</th>
          </tr>
        </thead>
        <tbody>
          {decisions
            .filter((d) => d.runtime !== 'evaluation')
            .map((d) => (
              <tr key={d.id}>
                <td>
                  {d.kind === 'handoff'
                    ? 'hand-off to'
                    : d.kind === 'handoff_reply'
                      ? 'reply from'
                      : d.kind}{' '}
                  <span className="muted small">{d.group}</span>
                </td>
                <td>
                  <span
                    className={`badge ${d.decision === 'deny' ? 'bad' : d.decision === 'allow' ? 'good' : 'warn'}`}
                  >
                    {d.decision}
                  </span>
                  {d.decision === 'deny' && (d.code || d.reason) && (
                    <div className="small muted">
                      {d.code} {d.reason}
                    </div>
                  )}
                </td>
                <td className="small">
                  {d.governance_revision ?? '-'}
                  {d.test_grant && (
                    <span className={`badge ml-sm ${d.test_grant === 'valid' ? 'info' : 'bad'}`}>
                      grant {d.test_grant}
                    </span>
                  )}
                </td>
                <td>{d.classification ?? '-'}</td>
                <td className="small">
                  {d.handoff && (
                    <div>
                      released {d.handoff.released.join(', ') || 'nothing'}
                      {d.handoff.withheld.length > 0 &&
                        `; withheld ${d.handoff.withheld.map((w) => `${w.type} (${w.by})`).join(', ')}`}
                    </div>
                  )}
                  {(d.policies as PolicyRecord[])
                    .filter((p) => p.policy_id)
                    .map((p, i) => (
                      <div key={i}>
                        <code>{p.policy_id}</code> ({p.source}) {p.decision}
                        {p.meta?.types?.length ? `: ${p.meta.types.join(', ')}` : ''}
                      </div>
                    ))}
                </td>
              </tr>
            ))}
        </tbody>
      </table>
    </div>
  );
}

/** A test turn as the Test console and the external Runs tab show it: its answer, audit-only output findings, its
 * trace (each model call's messages as sent and its redaction counts) and its decisions. A router's hand-off child's
 * turn is labelled with that agent and links to its own turn page. */
export default function TestTurnCard({
  turn,
  decisions,
  handoff,
}: {
  turn: TestTurnView;
  decisions: ControlDecisionRow[];
  handoff?: { agentId: number; agentName: string | null; turnId: number };
}) {
  return (
    <section className="card stack" aria-label={`Test turn ${turn.external_id}`}>
      <div className="card-head">
        <h3 className="card-title-h3">Turn {turn.external_id}</h3>
        {handoff && (
          <span className="badge">
            hand-off ·{' '}
            <a href={`/agents/${handoff.agentId}?tab=conversations`}>
              {handoff.agentName ?? `agent ${handoff.agentId}`}
            </a>
          </span>
        )}
        {turn.traffic === 'live' ? (
          <span className="badge good">live traffic</span>
        ) : (
          <span className="badge info">test traffic</span>
        )}
        {turn.governance_revision != null && (
          <span className="badge">revision {turn.governance_revision}</span>
        )}
        <span className={`badge ${turn.status === 'ok' ? 'good' : 'bad'}`}>{turn.status}</span>
      </div>
      <div className="field">
        <span className="small muted">Answer</span>
        <pre className="output">{turn.output || '(no answer)'}</pre>
      </div>
      <OutputFindings detail={turn.governance_detail} />
      <TraceView traceId={turn.trace_id} />
      <TurnDecisionsTable decisions={decisions} />
    </section>
  );
}
