import { useMemo, useState } from 'react';
import { useAgentTurn, useAgentTurns } from '../../api/hooks';
import { useAgentEvents } from '../../api/useAgentEvents';
import type { AgentTurn } from '../../api/types';
import { fmtDate, fmtPct } from '../../lib/format';
import AgentTurnDrilldown from './AgentTurnDrilldown';
import { HandoffBadge } from './Escalation';
import { Empty, ErrorBox, Spinner } from '../ui';

function TurnBadge({ turn }: { turn: AgentTurn }) {
  if (turn.status !== 'ok') return <span className="badge bad">{turn.status}</span>;
  const ev = turn.latest_evaluation;
  if (!ev) return <span className="badge">not sampled</span>;
  if (ev.status === 'pending' || ev.status === 'running')
    return <span className="badge info">evaluating…</span>;
  if (ev.status === 'skipped')
    // the answer was not scored, but a routed turn's routing decision may still have been checked
    return turn.routing?.checked ? (
      <span className="badge warn">partially evaluated</span>
    ) : (
      <span className="badge warn">not evaluated</span>
    );
  if (ev.status === 'error') return <span className="badge bad">evaluation failed</span>;
  return <span className="badge good">evaluated {fmtPct(ev.value)}</span>;
}

/** The line under a turn's input: what was and was not judged, when the badge alone does not say it. */
function TurnNote({ turn }: { turn: AgentTurn }) {
  if (turn.status !== 'ok') return null;
  const skipped = turn.latest_evaluation?.status === 'skipped';
  const routing = turn.routing;
  const parts: string[] = [];
  if (skipped)
    parts.push(
      routing?.checked
        ? 'answer not scored · routing decision checked'
        : 'not evaluated - open for the reason',
    );
  if (routing?.disagreed)
    parts.push(
      `routing: ${routing.disagreed} disagreement${routing.disagreed > 1 ? 's' : ''} waiting for review`,
    );
  if (!parts.length) return null;
  return <span className="muted small">{parts.join(' · ')}</span>;
}

function TurnRow({
  turn,
  selected,
  onSelect,
}: {
  turn: AgentTurn;
  selected: boolean;
  onSelect: () => void;
}) {
  return (
    <li>
      <button
        type="button"
        className={`turn-row${selected ? ' selected' : ''}`}
        onClick={onSelect}
        aria-current={selected}
      >
        <span className="row">
          {turn.author === 'person' ? (
            <span className="badge info">person</span>
          ) : (
            <TurnBadge turn={turn} />
          )}
          <span className="muted small">
            Turn #{turn.id} · {fmtDate(turn.ended_at)}
          </span>
        </span>
        {turn.author === 'person' ? (
          <span className="small">
            Reply from {turn.governance_detail?.replied_by ?? 'a person'}:{' '}
            {turn.output.slice(0, 100)}
          </span>
        ) : (
          <span className="small">{turn.input.slice(0, 100) || '(empty)'}</span>
        )}
        {turn.author !== 'person' && <TurnNote turn={turn} />}
        {(turn.handoffs_to_person ?? []).map((h) => (
          <HandoffBadge key={h.id} brief={h} />
        ))}
      </button>
    </li>
  );
}

export default function AgentTurnsPanel({
  agentId,
  mode,
  initialTurnId = null,
}: {
  agentId: number;
  mode: 'live' | 'conversations';
  /** a turn to open straight away - from a deep link (`?turn=...`), e.g. a hand-off's reply */
  initialTurnId?: number | null;
}) {
  const live = useAgentEvents(agentId, mode === 'live');
  const [sessionFilter, setSessionFilter] = useState('');
  // add-external-agent-policy-specs: Test console turns are kept apart from live traffic, shown when selected
  const [traffic, setTraffic] = useState<'live' | 'test'>('live');
  const {
    data: turns,
    isLoading,
    error,
  } = useAgentTurns(
    agentId,
    mode === 'conversations' ? sessionFilter || null : null,
    null,
    mode === 'conversations' ? traffic : 'live',
  );
  const [selectedId, setSelectedId] = useState<number | null>(initialTurnId);
  const { data: detail } = useAgentTurn(agentId, selectedId);

  const sessions = useMemo(
    () => [...new Set((turns ?? []).map((t) => t.session_id).filter((s): s is string => !!s))],
    [turns],
  );

  return (
    <div className="grid-2">
      <div>
        {mode === 'live' && (
          <p className="small muted" role="status">
            Live feed: {live.connection}
          </p>
        )}
        {mode === 'conversations' && (
          <div className="field">
            <label htmlFor="traffic-filter">Traffic</label>
            <select
              id="traffic-filter"
              value={traffic}
              onChange={(e) => setTraffic(e.target.value as 'live' | 'test')}
            >
              <option value="live">Live</option>
              <option value="test">Test console</option>
            </select>
          </div>
        )}
        {mode === 'conversations' && sessions.length > 0 && (
          <div className="field">
            <label htmlFor="session-filter">Session</label>
            <select
              id="session-filter"
              value={sessionFilter}
              onChange={(e) => setSessionFilter(e.target.value)}
            >
              <option value="">All sessions</option>
              {sessions.map((s) => (
                <option key={s} value={s}>
                  {s}
                </option>
              ))}
            </select>
          </div>
        )}

        {isLoading && <Spinner label="Loading turns" />}
        {!!error && <ErrorBox error={error} title="Could not load turns." />}
        {turns && turns.length === 0 && (
          <Empty title="No turns yet">
            <p>Connect an agent with its ingest token to see its conversations here.</p>
          </Empty>
        )}
        {turns && turns.length > 0 && (
          <ul className="turn-list" aria-label="Turns">
            {turns.map((t) => (
              <TurnRow
                key={t.id}
                turn={t}
                selected={t.id === selectedId}
                onSelect={() => setSelectedId(t.id)}
              />
            ))}
          </ul>
        )}
      </div>
      <div>
        {!selectedId && <p className="muted">Select a turn to see its details.</p>}
        {selectedId && !detail && <Spinner label="Loading turn" />}
        {detail && <AgentTurnDrilldown agentId={agentId} turn={detail} />}
      </div>
    </div>
  );
}
