/** add-human-handoff-ledger: the hand-offs an agent raised, on its Quality tab - the ones a person still owes the
 * customer a reply first, longest-waiting first, then the rest, newest first. */
import { Link } from 'react-router-dom';
import { useAgentHandoffs } from '../../api/hooks';
import type { AgentHandoffRow } from '../../api/types';
import { dash, fmtDate } from '../../lib/format';
import { ErrorBox, Spinner } from '../ui';
import { turnHref } from './Escalation';

export function fmtMinutes(m: number | null | undefined): string {
  if (m == null) return dash;
  if (m < 1) return `${Math.max(1, Math.round(m * 60))} s`;
  if (m < 90) return `${Math.round(m)} min`;
  if (m < 48 * 60) return `${(m / 60).toFixed(1)} h`;
  return `${(m / 1440).toFixed(1)} d`;
}

const STATE_LABEL: Record<string, [string, string]> = {
  replied: ['replied', 'good'],
  resolved: ['resolved', 'good'],
  refused: ['refused', 'bad'],
  delivery_failed: ['delivery failed', 'bad'],
};

function State({ row }: { row: AgentHandoffRow }) {
  if (row.waiting)
    return (
      <span className="badge warn">
        {row.state === 'delivered'
          ? 'waiting for pick-up'
          : `waiting for a reply (${row.state.replace('_', ' ')})`}
      </span>
    );
  const [label, kind] = STATE_LABEL[row.state] ?? [row.state.replace('_', ' '), ''];
  return <span className={`badge ${kind}`}>{label}</span>;
}

export default function HandoffList({ agentId }: { agentId: number }) {
  const { data: rows, isLoading, error } = useAgentHandoffs(agentId);
  if (isLoading) return <Spinner label="Loading hand-offs" />;
  if (error) return <ErrorBox error={error} title="Could not load hand-offs." />;
  if (!rows || rows.length === 0) return null;
  const waiting = rows.filter((r) => r.waiting).length;
  return (
    <section className="card" aria-labelledby="handoff-list-h">
      <h2 id="handoff-list-h">Hand-offs raised by this agent</h2>
      <p className="small muted mt-0">
        {waiting > 0
          ? `${waiting} waiting for a person, longest first. `
          : 'None waiting for a person. '}
        A reply joins this agent&apos;s conversation, after the turn that escalated; the link opens
        it.
      </p>
      <div className="table-wrap">
        <table aria-label="Hand-offs raised by this agent">
          <thead>
            <tr>
              <th scope="col">Raised</th>
              <th scope="col">Turn</th>
              <th scope="col">Destination</th>
              <th scope="col">Ticket</th>
              <th scope="col">State</th>
              <th scope="col">Waiting / first reply</th>
              <th scope="col">Reply</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.id}>
                <td className="small">{fmtDate(r.created_at)}</td>
                <td className="small">
                  {r.turn_id != null ? (
                    <Link to={turnHref(r.agent_id, r.turn_id)}>#{r.turn_id}</Link>
                  ) : (
                    dash
                  )}
                </td>
                <td className="small">
                  <code>{r.destination}</code>
                </td>
                <td className="small">{r.external_ref ?? dash}</td>
                <td>
                  <State row={r} />
                </td>
                <td className="small">
                  {r.waiting
                    ? `waiting ${fmtMinutes(r.waiting_minutes)}`
                    : r.reply_minutes != null
                      ? `replied after ${fmtMinutes(r.reply_minutes)}`
                      : dash}
                </td>
                <td className="small">
                  {r.replies.length
                    ? r.replies.map((x) => (
                        <Link key={x.turn_id} to={turnHref(x.agent_id, x.turn_id)}>
                          turn #{x.turn_id}
                        </Link>
                      ))
                    : dash}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}
