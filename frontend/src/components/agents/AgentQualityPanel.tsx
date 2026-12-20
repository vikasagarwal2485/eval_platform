import { useState } from 'react';
import { useAgentAttention, useAgentSummary } from '../../api/hooks';
import { dash, fmtMs, fmtPct } from '../../lib/format';
import { Empty, ErrorBox, Spinner } from '../ui';
import HandoffList from './HandoffList';

const WINDOWS = [
  { value: '1h', label: 'Last hour' },
  { value: '24h', label: 'Last 24 hours' },
  { value: '7d', label: 'Last 7 days' },
];

export default function AgentQualityPanel({
  agentId,
  hosted = false,
}: {
  agentId: number;
  hosted?: boolean;
}) {
  const [window, setWindow] = useState('24h');
  // add-tiered-model-routing: a hosted agent's figures can be narrowed to turns that used one model tier.
  const [tier, setTier] = useState('');
  const { data: summary, isLoading, error } = useAgentSummary(agentId, window, tier || undefined);
  const { data: attention } = useAgentAttention(agentId, window);

  return (
    <div className="stack">
      <div className="row">
        <div className="field m-0">
          <label htmlFor="quality-window">Window</label>
          <select id="quality-window" value={window} onChange={(e) => setWindow(e.target.value)}>
            {WINDOWS.map((w) => (
              <option key={w.value} value={w.value}>
                {w.label}
              </option>
            ))}
          </select>
        </div>
        {hosted && (
          <div className="field m-0">
            <label htmlFor="quality-tier">Model tier</label>
            <select id="quality-tier" value={tier} onChange={(e) => setTier(e.target.value)}>
              <option value="">All tiers</option>
              <option value="low">Low</option>
              <option value="medium">Medium</option>
              <option value="high">High</option>
            </select>
          </div>
        )}
      </div>

      {isLoading && <Spinner label="Loading quality figures" />}
      {!!error && <ErrorBox error={error} title="Could not load the summary." />}

      {summary && (
        <>
          <section className="card">
            <h2>Overview</h2>
            <div className="grid-2">
              <div>
                <div className="muted small">Quality (mean)</div>
                <div className="text-display">{fmtPct(summary.quality.mean)}</div>
                <div className="small muted">
                  {summary.quality.evaluated} evaluated · {summary.quality.below_threshold} below
                  threshold
                </div>
              </div>
              <div>
                <div className="muted small">Latency</div>
                <div className="text-display">{fmtMs(summary.latency_ms.p95)} p95</div>
                <div className="small muted">p50 {fmtMs(summary.latency_ms.p50)}</div>
              </div>
              <div>
                <div className="muted small">Error rate</div>
                <div className="text-display">{fmtPct(summary.error_rate)}</div>
                <div className="small muted">{summary.turns.total} turns</div>
              </div>
              <div>
                <div className="muted small">Tokens</div>
                <div className="text-display">{summary.tokens.completion}</div>
                <div className="small muted">{summary.tokens.prompt} prompt</div>
              </div>
            </div>
            {summary.backlog.pending > 0 && (
              <p className="small muted">{summary.backlog.pending} evaluations pending.</p>
            )}
          </section>

          <section className="card">
            <h2>Quality over time</h2>
            {summary.series.length === 0 ? (
              <p className="muted small">No turns in this window yet.</p>
            ) : (
              <table>
                <caption className="sr-only">Turn count and mean quality per time bucket</caption>
                <thead>
                  <tr>
                    <th scope="col">When</th>
                    <th scope="col">Turns</th>
                    <th scope="col">Mean quality</th>
                  </tr>
                </thead>
                <tbody>
                  {summary.series.map((p) => (
                    <tr key={p.bucket}>
                      <td>{p.bucket}</td>
                      <td>{p.count}</td>
                      <td>{fmtPct(p.quality_mean)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </section>

          {summary.handoffs && summary.handoffs.total > 0 && (
            <section className="card" aria-labelledby="handoffs-h">
              <h2 id="handoffs-h">Hand-offs to a person</h2>
              <p className="small muted mt-0">
                Judged separately from the answers above; outcomes are what each destination
                reported.
              </p>
              <div className="grid-2">
                <div>
                  <div className="muted small">Hand-off rate</div>
                  <div className="text-display">{fmtPct(summary.handoffs.rate)}</div>
                  <div className="small muted">
                    {summary.handoffs.total} hand-off{summary.handoffs.total === 1 ? '' : 's'} ·{' '}
                    {summary.handoffs.denied} refused
                  </div>
                </div>
                <div>
                  <div className="muted small">Median pick-up</div>
                  <div className="text-display">
                    {summary.handoffs.median_pickup_minutes == null
                      ? dash
                      : `${Math.round(summary.handoffs.median_pickup_minutes)} min`}
                  </div>
                  <div className="small muted">{summary.handoffs.picked_up} picked up</div>
                </div>
                <div>
                  <div className="muted small">Resolved</div>
                  <div className="text-display">{fmtPct(summary.handoffs.resolved_share)}</div>
                  <div className="small muted">
                    info requested on {fmtPct(summary.handoffs.info_requested_share)}
                  </div>
                </div>
                <div>
                  <div className="muted small">Replied by a person</div>
                  <div className="text-display">
                    {fmtPct(summary.handoffs.replied_share ?? null)}
                  </div>
                  <div className="small muted">
                    median first reply{' '}
                    {summary.handoffs.median_reply_minutes == null
                      ? dash
                      : `${Math.round(summary.handoffs.median_reply_minutes)} min`}
                  </div>
                </div>
                <div>
                  <div className="muted small">Hand-off judgement (mean)</div>
                  <div className="text-display">{fmtPct(summary.handoffs.score_mean)}</div>
                  <div className="small muted">{summary.handoffs.scored} judged</div>
                </div>
              </div>
              {summary.handoffs.no_outcome_after_7d > 0 && (
                <p className="small muted">
                  {summary.handoffs.no_outcome_after_7d} delivered hand-off
                  {summary.handoffs.no_outcome_after_7d === 1 ? ' has' : 's have'} reported no
                  outcome after 7 days (any window).
                </p>
              )}
            </section>
          )}
          <HandoffList agentId={agentId} />

          <section className="card">
            <h2>Evaluator strictness</h2>
            {summary.evaluators.length === 0 ? (
              <p className="muted small">No evaluations yet.</p>
            ) : (
              <table>
                <caption className="sr-only">Average score and error count per evaluator</caption>
                <thead>
                  <tr>
                    <th scope="col">Evaluator</th>
                    <th scope="col">Average score</th>
                    <th scope="col">Judged</th>
                    <th scope="col">Errors</th>
                  </tr>
                </thead>
                <tbody>
                  {summary.evaluators.map((e) => (
                    <tr key={e.model}>
                      <td>
                        <code>{e.model}</code>
                      </td>
                      <td>{fmtPct(e.mean_score)}</td>
                      <td>{e.judged}</td>
                      <td>{e.errors}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </section>

          <section className="card" aria-labelledby="attention-h">
            <h2 id="attention-h">Needs attention</h2>
            {!attention || attention.length === 0 ? (
              <Empty title="Nothing below the threshold right now" />
            ) : (
              <ul className="list-plain">
                {attention.map((a) => (
                  <li key={a.turn_id}>
                    <strong>{fmtPct(a.value)}</strong> - {a.input?.slice(0, 80) || dash}
                  </li>
                ))}
              </ul>
            )}
          </section>
        </>
      )}
    </div>
  );
}
