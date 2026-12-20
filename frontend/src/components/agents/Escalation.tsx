/** add-human-handoff-ledger: an agent's `escalation` block (where it may hand a conversation to a person), and the
 * turn drill-down's "Human hand-off" section. */
import type { ReactNode } from 'react';
import { Link } from 'react-router-dom';
import { useHandoffDestinations } from '../../api/harness';
import type { Handoff, HandoffBrief, HandoffEvent } from '../../api/types';
import { fmtDate } from '../../lib/format';

/** A link to one turn of an agent: its Conversations tab with the turn open. */
export function turnHref(agentId: number, turnId: number): string {
  return `/agents/${agentId}?tab=conversations&turn=${turnId}`;
}

const STATE_BADGE: Record<string, string> = {
  replied: 'good',
  resolved: 'good',
  refused: 'bad',
  failed: 'bad',
};

/** "to a person" with where it went and how far it got - the words only, for a place a link cannot go (a list row
 * that is itself a button). */
export function HandoffBadge({ brief }: { brief: HandoffBrief }) {
  return (
    <span className="small" aria-label={`Hand-off to a person: ${brief.destination}`}>
      <span className={`badge ${STATE_BADGE[brief.state] ?? 'warn'}`}>to a person</span>{' '}
      {brief.destination}
      {brief.external_ref ? ` · ${brief.external_ref}` : ''} · {brief.state.replace('_', ' ')}
    </span>
  );
}

/** One hand-off to a person, with links: who raised it (when not this agent) and the turns the replies became. */
export function HandoffBriefLine({ brief, agentId }: { brief: HandoffBrief; agentId: number }) {
  return (
    <span className="small">
      <HandoffBadge brief={brief} />
      {brief.agent_id !== agentId && (
        <>
          {' · raised by '}
          {brief.turn_id !== null ? (
            <Link to={turnHref(brief.agent_id, brief.turn_id)}>
              {brief.agent_name ?? `agent ${brief.agent_id}`} turn #{brief.turn_id}
            </Link>
          ) : (
            (brief.agent_name ?? `agent ${brief.agent_id}`)
          )}
        </>
      )}
      {brief.replies.map((r) => (
        <span key={r.turn_id}>
          {' · reply: '}
          <Link to={turnHref(r.agent_id, r.turn_id)}>turn #{r.turn_id}</Link>
        </span>
      ))}
    </span>
  );
}

/** One label/value pair of a `kv-fields` grid (the grid lays out one `div` per pair). */
function Pair({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div>
      <dt>{label}</dt>
      <dd>{children}</dd>
    </div>
  );
}

export interface EscalationSpec {
  destinations: string[];
  release?: string[];
  fallback_reply?: string;
  tool?: boolean;
}

/** The spec's escalation block, with each destination's channel from the org baseline. A hosted agent's hand-offs
 * are delivered by the platform; an external agent delivers its own and reports the reference back. */
export function EscalationBlock({
  escalation,
  runtime,
}: {
  escalation: EscalationSpec | null | undefined;
  runtime: 'hosted' | 'external';
}) {
  const { data: destinations } = useHandoffDestinations();
  const byId = new Map((destinations ?? []).map((d) => [d.id, d]));
  return (
    <section className="stack" aria-label="Human hand-off">
      <h3 className="mb-0">Human hand-off</h3>
      {!escalation ? (
        <p className="small muted mt-0">
          No <code>escalation</code> block: this agent cannot hand a conversation to a person.
        </p>
      ) : (
        <dl className="kv-fields">
          <Pair label="Destinations">
            {escalation.destinations
              .map((id) => {
                const d = byId.get(id);
                return d ? `${id} (${d.channel})` : id;
              })
              .join(', ')}
          </Pair>
          <Pair label="May release">
            {escalation.release?.length
              ? `${escalation.release.join(', ')}, where the destination allows it`
              : 'nothing - every personal-data type is redacted'}
          </Pair>
          <Pair label="Delivery">
            {runtime === 'hosted'
              ? 'by the platform, through each destination’s connector'
              : 'reported by the agent: it delivers the hand-off itself and reports the reference'}
          </Pair>
          {runtime === 'hosted' && (
            <Pair label="Model may escalate">
              {escalation.tool === false
                ? 'no (catalog routes only)'
                : 'yes, with the handoff_to_human tool'}
            </Pair>
          )}
          {escalation.fallback_reply && (
            <Pair label="If refused">“{escalation.fallback_reply}”</Pair>
          )}
        </dl>
      )}
    </section>
  );
}

const BASIS: Record<string, string> = {
  org: 'withheld by the org baseline',
  destination: 'withheld: the destination may not receive it',
  agent: 'withheld: the agent’s spec does not release it',
};

function deliveryLabel(h: Handoff): string {
  if (h.decision === 'deny') return 'not delivered (refused)';
  if (h.delivered_by === 'agent')
    return h.delivery === 'reported'
      ? 'reported by the agent'
      : `${h.delivery} (reported by the agent)`;
  return h.delivery === 'delivery_failed' ? 'delivery failed' : h.delivery;
}

function eventDetail(e: HandoffEvent): string {
  const parts: string[] = [];
  if (e.recipient_category) parts.push(`to ${e.recipient_category.replace('_', ' ')}`);
  if (e.types.length) parts.push(e.types.join(', '));
  if (e.external_ref) parts.push(e.external_ref);
  if (e.note) parts.push(e.note);
  return parts.join(' · ');
}

/** One hand-off on the turn drill-down: what was decided, which personal data went where and why, and what the
 * destination reported afterwards. Types and counts only - never the values. */
export function HandoffDetail({ handoff: h }: { handoff: Handoff }) {
  const types = Object.keys({
    ...h.found,
    ...Object.fromEntries(h.released.map((t) => [t, 0])),
  }).sort();
  const withheld = new Map(h.withheld.map((w) => [w.type, w.by]));
  const events = h.events ?? [];
  return (
    <div className="stack" aria-label={`Hand-off to ${h.destination}`}>
      <dl className="kv-fields">
        <Pair label="Destination">
          <code>{h.destination}</code>
          {h.channel ? ` (${h.channel})` : ''}
        </Pair>
        <Pair label="Decision">
          <span
            className={`badge ${h.decision === 'deny' ? 'bad' : h.decision === 'redact' ? 'warn' : 'good'}`}
          >
            {h.decision}
          </span>
          {h.code ? ` ${h.code}` : ''}
          {h.would_decision ? ` (monitor mode: enforce would ${h.would_decision})` : ''}
        </Pair>
        <Pair label="Delivery">
          {deliveryLabel(h)}
          {h.delivery_error ? `: ${h.delivery_error}` : ''}
        </Pair>
        <Pair label="External reference">
          {h.external_ref ? <code>{h.external_ref}</code> : <span className="muted">none</span>}
        </Pair>
        <Pair label="Classification">{h.classification ?? '-'}</Pair>
      </dl>
      <div className="small">
        <strong>Reason</strong>
        <p className="mt-0">{h.reason || '-'}</p>
        {h.summary && (
          <>
            <strong>Handover summary</strong>
            <p className="mt-0">{h.summary}</p>
            {h.released.length > 0 && (
              <p className="small muted mt-0">
                As stored here: the platform never keeps a personal-data value. The destination
                received {h.released.join(', ')} in the clear.
              </p>
            )}
          </>
        )}
      </div>
      {types.length > 0 && (
        <div className="table-wrap">
          <table aria-label="Personal data in the hand-off">
            <thead>
              <tr>
                <th scope="col">Type</th>
                <th scope="col">Count</th>
                <th scope="col">Outcome</th>
              </tr>
            </thead>
            <tbody>
              {types.map((t) => (
                <tr key={t}>
                  <td>{t}</td>
                  <td className="num">{h.found[t] ?? '-'}</td>
                  <td>
                    {h.released.includes(t)
                      ? 'released: allowed by the destination and the agent’s spec'
                      : (BASIS[withheld.get(t) ?? ''] ?? 'withheld')}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {h.decision !== 'deny' &&
        (events.length === 0 ? (
          <p className="small muted">No outcome reported yet.</p>
        ) : (
          <div className="table-wrap">
            <table aria-label="Hand-off outcome events">
              <thead>
                <tr>
                  <th scope="col">Time</th>
                  <th scope="col">Event</th>
                  <th scope="col">Detail</th>
                </tr>
              </thead>
              <tbody>
                {events.map((e) => (
                  <tr key={e.id}>
                    <td className="small">{fmtDate(e.ts)}</td>
                    <td>{e.type.replace('_', ' ')}</td>
                    <td className="small">
                      {eventDetail(e)}
                      {e.reply && (
                        <>
                          <pre className="output mt-0">{e.reply.message}</pre>
                          the reply is{' '}
                          <Link to={turnHref(e.reply.agent_id, e.reply.turn_id)}>
                            turn #{e.reply.turn_id}
                          </Link>
                        </>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ))}
    </div>
  );
}
