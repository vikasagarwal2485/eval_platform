import { useState } from 'react';
import {
  TIERS,
  isTieredSlot,
  slotModelRef,
  tierRanges,
  useAnalyseSweep,
  useApplyAnalysis,
  useEstimateSweep,
  useHostedAgent,
  useStartSweep,
  useTierAnalyses,
  useTierSweep,
  useTierSweeps,
  type RunSpan,
  type SweepEstimate,
  type Tier,
  type TierAnalysis,
  type TierCell,
  type TierFinding,
} from '../../api/harness';
import { useSuites } from '../../api/hooks';
import { fmtDate, fmtPct } from '../../lib/format';
import { Banner, Empty, ErrorBox, Spinner } from '../ui';
import { AgreementPanel } from './Catalog';

// ------------------------------------------------------------------ shared bits
const usd = (v: number | null | undefined) =>
  v === null || v === undefined ? '-' : `$${v.toFixed(4)}`;
const range = (from: number, to: number) => `${from.toFixed(2)}-${to.toFixed(2)}`;

/** A tiered slot's tiers as a table: model, the difficulty range it covers, and which tier is the default
 * (add-tiered-model-routing, design.md D14). Renders nothing for a spec without tiered slots. */
export function TierTable({ spec }: { spec: Record<string, unknown> | undefined }) {
  const models = (spec?.models ?? {}) as Record<string, unknown>;
  const tiered = Object.entries(models).filter(([, v]) => isTieredSlot(v));
  if (!tiered.length) return null;
  return (
    <div className="stack" aria-label="Model tiers">
      {tiered.map(([slot, value]) => {
        if (!isTieredSlot(value)) return null;
        return (
          <div key={slot} className="table-wrap">
            <table aria-label={`Tiers of ${slot}`}>
              <caption className="small muted">
                <code>{slot}</code> - tier chosen per call from the run&apos;s difficulty
              </caption>
              <thead>
                <tr>
                  <th scope="col">Tier</th>
                  <th scope="col">Model</th>
                  <th scope="col">Difficulty</th>
                  <th scope="col">Default</th>
                </tr>
              </thead>
              <tbody>
                {tierRanges(value).map(({ tier, from, to, reachable }) => (
                  <tr key={tier}>
                    <td>
                      <span className="badge">{tier}</span>
                    </td>
                    <td>
                      <code>{slotModelRef(value.tiers[tier])}</code>
                    </td>
                    <td className="small">
                      {reachable ? range(from, to) : <span className="muted">unreachable</span>}
                    </td>
                    <td>
                      {value.default === tier ? <span className="badge good">default</span> : ''}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        );
      })}
    </div>
  );
}

/** The tier a span's call used, and the tier difficulty selected when the cost ceiling stepped it down. */
export function TierChip({ span }: { span: RunSpan }) {
  const h = span.harness ?? {};
  const used = h['harness.tier.used'];
  if (used === undefined) {
    const difficulty = h['harness.difficulty'];
    return difficulty === undefined ? null : (
      <span className="badge info" title={`difficulty source: ${h['harness.difficulty_source']}`}>
        difficulty {Number(difficulty).toFixed(2)}
      </span>
    );
  }
  const selected = h['harness.tier.selected'];
  const reason = h['harness.tier.stepdown_reason'];
  const difficulty = h['harness.tier.difficulty'];
  const title = [
    `slot ${h['harness.tier.slot']}`,
    difficulty !== undefined ? `difficulty ${Number(difficulty).toFixed(2)}` : 'no difficulty',
    `source ${h['harness.tier.difficulty_source']}`,
  ].join(', ');
  return (
    <span
      className={`badge ${reason ? 'warn' : 'info'}`}
      title={title}
      aria-label={`tier ${String(used)}`}
    >
      {String(used)}
      {reason ? ` <- ${String(selected)}, ${String(reason)}` : ''}
    </span>
  );
}

// ------------------------------------------------------------------ the Tiering tab
function CellView({
  cell,
  floor,
  ceiling,
}: {
  cell?: TierCell;
  floor: number | null;
  ceiling: number | null;
}) {
  if (!cell) return <span className="muted">-</span>;
  const belowFloor = floor !== null && cell.score !== null && cell.score < floor;
  const overCeiling = ceiling !== null && cell.cost !== null && cell.cost > ceiling;
  return (
    <span className="small">
      <span className={belowFloor ? 'field-error' : ''}>{fmtPct(cell.score)}</span>{' '}
      <span className={overCeiling ? 'field-error' : 'muted'}>{usd(cell.cost)}</span>{' '}
      <span className="muted">n={cell.n}</span>
    </span>
  );
}

function findingText(f: TierFinding): string {
  const where = f.range ? `${f.slot}, difficulty ${range(f.range[0], f.range[1])}` : f.slot;
  switch (f.type) {
    case 'floor_unmet':
      return f.tier_meeting_floor
        ? `${where}: the quality floor of ${fmtPct(f.quality_floor)} needs the ${f.tier_meeting_floor} tier at ${usd(
            f.tier_meeting_floor_cost,
          )} per turn; the best within the ${usd(f.ceiling)} ceiling is ${f.best_tier_within_ceiling} at ${fmtPct(
            f.best_score_within_ceiling,
          )}.`
        : `${where}: no tier reaches the quality floor of ${fmtPct(f.quality_floor)}; the best within the ceiling is ${
            f.best_tier_within_ceiling
          } at ${fmtPct(f.best_score_within_ceiling)}.`;
    case 'ceiling_unmet':
      return `${where}: every tier costs more than the ${usd(f.ceiling)} ceiling (cheapest ${usd(f.cheapest_cost)}).`;
    case 'live_divergence':
      return `${where}: live turns on the recommended ${f.tier} tier average ${fmtPct(f.live_score)} over ${
        f.observations
      } turns, below the ${fmtPct(f.quality_floor)} floor.`;
    default:
      return `${f.slot}: ${f.message ?? 'not enough data for a recommendation.'}`;
  }
}

export function AnalysisView({ agentId, analysis }: { agentId: number; analysis: TierAnalysis }) {
  const apply = useApplyAnalysis(agentId);
  const floor = analysis.objective.quality_floor;
  const ceiling = analysis.objective.max_cost_per_turn_usd;
  const applied = apply.data?.revision.number ?? analysis.applied_revision;
  return (
    <section className="card stack" aria-label={`Analysis ${analysis.id}`}>
      <div className="card-head">
        <h3 className="card-title-h3">
          Analysis {analysis.id}{' '}
          <span className="muted small">of revision {analysis.source_revision}</span>
        </h3>
        <span className="spacer" />
        <span className="small muted">
          floor {floor === null ? 'none' : fmtPct(floor)}, ceiling{' '}
          {ceiling === null ? 'none' : usd(ceiling)}
        </span>
      </div>
      {analysis.findings.length > 0 && (
        <Banner kind="warn">
          <ul className="list-tight" aria-label="Findings">
            {analysis.findings.map((f, i) => (
              <li key={i}>{findingText(f)}</li>
            ))}
          </ul>
        </Banner>
      )}
      {Object.entries(analysis.recommendations).map(([slot, rec]) => (
        <div key={slot} className="stack">
          <div className="small">
            <code>{slot}</code>: thresholds <code>{rec.current.thresholds.join(', ')}</code> -&gt;{' '}
            <code>{rec.thresholds ? rec.thresholds.join(', ') : 'no recommendation'}</code>, default{' '}
            <code>{rec.current.default}</code> -&gt; <code>{rec.default ?? '-'}</code>
          </div>
          <div className="table-wrap">
            <table aria-label={`Recommendation for ${slot}`}>
              <thead>
                <tr>
                  <th scope="col">Difficulty</th>
                  {TIERS.map((t) => (
                    <th key={t} scope="col">
                      {t}
                    </th>
                  ))}
                  <th scope="col">Choice</th>
                </tr>
              </thead>
              <tbody>
                {rec.buckets.map((b) => (
                  <tr key={b.bucket}>
                    <td className="small">{range(b.range[0], b.range[1])}</td>
                    {TIERS.map((t) => (
                      <td key={t}>
                        <CellView cell={b.cells[t as Tier]} floor={floor} ceiling={ceiling} />
                      </td>
                    ))}
                    <td>
                      {b.choice ? <span className="badge">{b.choice}</span> : '-'}{' '}
                      <span className="small muted">
                        {b.reason === 'floor_unmet' ? 'floor unmet' : ''}
                        {b.inherited ? 'inherited' : ''}
                        {b.smoothed ? ' smoothed' : ''}
                      </span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      ))}
      {apply.error && <ErrorBox error={apply.error} title="Could not create the draft revision." />}
      <div className="row">
        {applied ? (
          <span className="small">
            Draft revision <strong>{applied}</strong> was created from this analysis - review, stage
            and promote it on the Harness tab.
          </span>
        ) : (
          <button
            type="button"
            onClick={() => apply.mutate(analysis.id)}
            disabled={apply.isPending}
          >
            {apply.isPending ? 'Creating…' : 'Create draft revision'}
          </button>
        )}
      </div>
    </section>
  );
}

function EstimateView({ estimate }: { estimate: SweepEstimate }) {
  return (
    <div className="small stack" aria-label="Sweep estimate">
      <div>
        {estimate.runs} run(s), estimated <strong>{usd(estimate.total_cost_usd)}</strong>; case
        difficulty from {estimate.difficulty_source.replace('_', ' ')}
        {estimate.difficulty_runs ? ` (${estimate.difficulty_runs} rating call(s))` : ''}.
      </div>
      <ul className="list-tight">
        {TIERS.filter((t) => estimate.tiers[t]).map((t) => (
          <li key={t}>
            <span className="badge">{t}</span> {estimate.tiers[t]!.calls} call(s),{' '}
            {usd(estimate.tiers[t]!.cost_usd)}
          </li>
        ))}
      </ul>
      {estimate.unpriced.length > 0 && (
        <Banner kind="warn">
          No price is known for {estimate.unpriced.join(', ')}; the estimate is a lower bound.
        </Banner>
      )}
    </div>
  );
}

function SweepProgress({ agentId, sweepId }: { agentId: number; sweepId: number }) {
  const { data } = useTierSweep(agentId, sweepId);
  const analyse = useAnalyseSweep(agentId);
  if (!data) return <Spinner label="Loading sweep" />;
  const finished = ['done', 'stopped', 'error'].includes(data.status);
  return (
    <div className="stack" aria-label={`Sweep ${data.id}`}>
      <div className="small">
        Sweep {data.id} of revision {data.revision}:{' '}
        <span className={`badge ${data.status === 'done' ? 'good' : finished ? 'warn' : 'info'}`}>
          {data.status}
        </span>{' '}
        {data.completed}/{data.total} runs, spent {usd(data.spent_usd)} of {usd(data.budget_usd)}
      </div>
      {data.error && <ErrorBox error={data.error} />}
      {analyse.error && <ErrorBox error={analyse.error} title="Could not analyse the sweep." />}
      {(data.status === 'done' || data.status === 'stopped') && (
        <div className="row">
          <button
            type="button"
            onClick={() => analyse.mutate(data.id)}
            disabled={analyse.isPending}
          >
            {analyse.isPending ? 'Analysing…' : 'Analyse'}
          </button>
        </div>
      )}
      {analyse.data && <AnalysisView agentId={agentId} analysis={analyse.data} />}
    </div>
  );
}

/** The hosted agent's Tiering tab (add-tiered-model-routing, design.md D14): estimate and start a tier sweep with a
 * confirmed budget, follow its progress, analyse it (findings first) and turn the recommendation into a draft
 * revision. */
export default function TieringPanel({ agentId }: { agentId: number }) {
  const { data: agent } = useHostedAgent(agentId);
  const { data: suites } = useSuites();
  const { data: sweeps } = useTierSweeps(agentId);
  const { data: analyses } = useTierAnalyses(agentId);
  const estimate = useEstimateSweep(agentId);
  const start = useStartSweep(agentId);
  const revisions = [agent?.active_revision, agent?.staged_revision].filter(Boolean);
  const [revision, setRevision] = useState<number | null>(null);
  const [suite, setSuite] = useState('');
  const [budget, setBudget] = useState('');
  const [current, setCurrent] = useState<number | null>(null);

  const rev = revision ?? agent?.active_revision?.number ?? null;
  const target = rev !== null && suite ? { revision: rev, suite } : null;
  const est = estimate.data;
  const budgetValue = Number(budget);
  const budgetOk = est !== undefined && budget !== '' && budgetValue >= est.total_cost_usd;

  return (
    <div className="stack">
      {/* add-harness-task-catalog: a router's classifier agreement and labelled-dataset export */}
      {agent?.kind === 'router' && <AgreementPanel agentId={agentId} />}
      <section className="card stack" aria-labelledby="sweep-h">
        <h2 id="sweep-h">Tier sweep</h2>
        <p className="small muted mt-0">
          Replays a test suite once per tier of a revision, forcing that tier, and scores every
          answer - the data a recommendation is drawn from. Sweep runs are never live traffic.
        </p>
        <div className="row">
          <div className="field m-0">
            <label htmlFor="sweep-revision">Revision</label>
            <select
              id="sweep-revision"
              value={rev ?? ''}
              onChange={(e) => {
                setRevision(Number(e.target.value));
                estimate.reset();
              }}
            >
              {revisions.map((r) => (
                <option key={r!.number} value={r!.number}>
                  {r!.number} ({r!.status})
                </option>
              ))}
            </select>
          </div>
          <div className="field m-0">
            <label htmlFor="sweep-suite">Suite</label>
            <select
              id="sweep-suite"
              value={suite}
              onChange={(e) => {
                setSuite(e.target.value);
                estimate.reset();
              }}
            >
              <option value="">Choose a suite</option>
              {(suites ?? []).map((s) => (
                <option key={s.id} value={s.name}>
                  {s.name} ({s.case_count})
                </option>
              ))}
            </select>
          </div>
          <button
            type="button"
            className="secondary"
            disabled={!target || estimate.isPending}
            onClick={() => target && estimate.mutate(target)}
          >
            {estimate.isPending ? 'Estimating…' : 'Estimate'}
          </button>
        </div>
        {estimate.error && (
          <ErrorBox error={estimate.error} title="Could not estimate this sweep." />
        )}
        {est && <EstimateView estimate={est} />}
        {est && (
          <div className="row">
            <div className="field m-0">
              <label htmlFor="sweep-budget">Budget (USD)</label>
              <input
                id="sweep-budget"
                type="number"
                min={0}
                step="0.01"
                value={budget}
                onChange={(e) => setBudget(e.target.value)}
              />
            </div>
            <button
              type="button"
              disabled={!budgetOk || start.isPending}
              onClick={() =>
                target &&
                start.mutate(
                  { ...target, confirm_budget_usd: budgetValue },
                  { onSuccess: (s) => setCurrent(s.id) },
                )
              }
            >
              {start.isPending ? 'Starting…' : 'Start sweep'}
            </button>
            {!budgetOk && budget !== '' && (
              <span className="small field-error">The budget must cover the estimate.</span>
            )}
          </div>
        )}
        {start.error && <ErrorBox error={start.error} title="Could not start the sweep." />}
        {current !== null && <SweepProgress agentId={agentId} sweepId={current} />}
      </section>

      <section className="card stack" aria-labelledby="analyses-h">
        <h2 id="analyses-h">Analyses</h2>
        {!analyses?.length && (
          <Empty title="No analysis yet">
            Run a sweep, then analyse it to get a recommendation.
          </Empty>
        )}
        {(analyses ?? []).map((a) => (
          <AnalysisView key={a.id} agentId={agentId} analysis={a} />
        ))}
      </section>

      {!!sweeps?.length && (
        <section className="card" aria-labelledby="sweeps-h">
          <h2 id="sweeps-h">Past sweeps</h2>
          <ul className="list-tight">
            {sweeps.map((s) => (
              <li key={s.id} className="small">
                <button type="button" className="link" onClick={() => setCurrent(s.id)}>
                  Sweep {s.id}
                </button>{' '}
                revision {s.revision}, {s.status}, {s.completed}/{s.total} runs, {usd(s.spent_usd)}{' '}
                - {fmtDate(s.created_at)}
              </li>
            ))}
          </ul>
        </section>
      )}
    </div>
  );
}
