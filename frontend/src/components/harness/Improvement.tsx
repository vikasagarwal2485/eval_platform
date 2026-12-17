import { useState } from 'react';
import { ApiError } from '../../api/client';
import {
  type ClassifierRelease,
  type DataClassification,
  type HealthReport,
  type ReleaseBasis,
  type ReviewItem,
  useAttachFrozenGold,
  useEvaluateRelease,
  useHealthReports,
  useImprovementExport,
  useImprovementLoop,
  usePromoteRelease,
  useRegisterRelease,
  useReleases,
  useResolveItem,
  useReviewQueue,
  useRollbackRelease,
  useRunHealthReport,
  useSetImprovementLoop,
  type UnmetCondition,
} from '../../api/harness';
import { fmtDate, fmtPct } from '../../lib/format';
import { Banner, Empty, ErrorBox, Spinner } from '../ui';

const LEVELS: DataClassification[] = ['public', 'internal', 'confidential', 'restricted'];
const DESTINATIONS = ['train', 'gold'] as const;

function unmetOf(error: unknown): UnmetCondition[] {
  if (!(error instanceof ApiError)) return [];
  const d = error.detail as { unmet?: UnmetCondition[] } | undefined;
  return d?.unmet ?? [];
}

function download(name: string, text: string) {
  const url = URL.createObjectURL(new Blob([text], { type: 'text/csv' }));
  const a = document.createElement('a');
  a.href = url;
  a.download = name;
  a.click();
  URL.revokeObjectURL(url);
}

// ------------------------------------------------------------------ the loop
/** Enabling a router's classifier improvement loop: every unmet precondition, and the loop's settings
 * (add-classifier-improvement-loop, spec `classifier-improvement-loop`). */
function LoopSection({ agentId }: { agentId: number }) {
  const { data, isLoading, error } = useImprovementLoop(agentId);
  const set = useSetImprovementLoop(agentId);
  const [days, setDays] = useState('7');
  const [audit, setAudit] = useState('0.02');
  const [limit, setLimit] = useState<DataClassification>('confidential');
  const [labeller, setLabeller] = useState('');
  if (isLoading) return <Spinner label="Loading the improvement loop" />;
  if (error) return <ErrorBox error={error} />;
  if (!data) return null;
  const refused = unmetOf(set.error);
  const unmet = refused.length ? refused : data.unmet;
  return (
    <section className="card stack" aria-labelledby="loop-h">
      <div className="card-head">
        <h2 id="loop-h">Classifier improvement loop</h2>
        <span className="spacer" />
        <span className={data.enabled ? 'badge ok' : 'badge'}>
          {data.enabled ? 'enabled' : 'off'}
        </span>
      </div>
      <p className="small muted mt-0">
        Compares this router's classifier with an independent labeller - one of its evaluators,
        asked after each routed turn, so routing and answers are unaffected. Agreements where the
        classifier was unsure become training rows; disagreements and an audit sample wait for a
        person below. Nothing is ever promoted automatically.
      </p>
      <dl className="small">
        <dt>Classifier</dt>
        <dd>
          <code>{data.classifier ?? '-'}</code>
        </dd>
        <dt>Labeller</dt>
        <dd>
          <code>{data.labeller ?? '-'}</code>
        </dd>
        <dt>Routing model</dt>
        <dd>
          <code>{data.routing ?? '-'}</code>
        </dd>
      </dl>
      {unmet.length > 0 && (
        <Banner kind="warn">
          <strong>Cannot be enabled yet:</strong>
          <ul aria-label="Unmet conditions">
            {unmet.map((u) => (
              <li key={u.condition}>{u.message}</li>
            ))}
          </ul>
        </Banner>
      )}
      {data.enabled ? (
        <div className="row">
          <span className="small">
            Every {data.schedule_days} day(s), audit rate {fmtPct(data.audit_rate ?? 0)}, turns up
            to <code>{data.max_classification}</code>
            {data.last_report_at ? `; last report ${fmtDate(data.last_report_at)}` : ''}.
          </span>
          <span className="spacer" />
          <button type="button" className="btn" onClick={() => set.mutate({ enabled: false })}>
            Disable
          </button>
        </div>
      ) : (
        <div className="row">
          <div className="field m-0">
            <label htmlFor="loop-labeller">Labeller</label>
            <select
              id="loop-labeller"
              value={labeller}
              onChange={(e) => setLabeller(e.target.value)}
            >
              <option value="">first qualified evaluator</option>
              {(data.evaluators ?? []).map((e) => (
                <option key={e}>{e}</option>
              ))}
            </select>
          </div>
          <div className="field m-0">
            <label htmlFor="loop-days">Report every (days)</label>
            <input id="loop-days" value={days} onChange={(e) => setDays(e.target.value)} />
          </div>
          <div className="field m-0">
            <label htmlFor="loop-audit">Audit rate</label>
            <input id="loop-audit" value={audit} onChange={(e) => setAudit(e.target.value)} />
          </div>
          <div className="field m-0">
            <label htmlFor="loop-limit">Use turns up to</label>
            <select
              id="loop-limit"
              value={limit}
              onChange={(e) => setLimit(e.target.value as DataClassification)}
            >
              {LEVELS.map((l) => (
                <option key={l}>{l}</option>
              ))}
            </select>
          </div>
          <button
            type="button"
            className="btn primary"
            disabled={set.isPending}
            onClick={() =>
              set.mutate({
                enabled: true,
                ...(labeller ? { labeller } : {}),
                schedule_days: Number(days),
                audit_rate: Number(audit),
                max_classification: limit,
              })
            }
          >
            Enable
          </button>
        </div>
      )}
      {set.error && !refused.length && <ErrorBox error={set.error} />}
    </section>
  );
}

// ------------------------------------------------------------------ review queue
function ReviewRow({ agentId, item }: { agentId: number; item: ReviewItem }) {
  const resolve = useResolveItem(agentId);
  const [destination, setDestination] = useState<'train' | 'gold'>('train');
  const [choice, setChoice] = useState('');
  const conf = (c: number | null) => (c === null ? '' : ` (${c.toFixed(2)})`);
  return (
    <tr>
      <td className="small">{item.text ?? <span className="muted">text no longer kept</span>}</td>
      <td>
        {item.dimension}
        {item.queue_reason === 'audit' && <span className="badge ml">audit</span>}
      </td>
      <td>
        <code>{item.classifier.value}</code>
        {conf(item.classifier.confidence)}
      </td>
      <td>
        <code>{item.labeller.value}</code>
        {conf(item.labeller.confidence)}
      </td>
      <td>
        <div className="row">
          <select
            aria-label={`Destination for item ${item.id}`}
            value={destination}
            onChange={(e) => setDestination(e.target.value as 'train' | 'gold')}
          >
            {DESTINATIONS.map((d) => (
              <option key={d}>{d}</option>
            ))}
          </select>
          <button
            type="button"
            className="btn"
            onClick={() =>
              resolve.mutate({ itemId: item.id, action: 'accept_classifier', destination })
            }
          >
            Classifier right
          </button>
          <button
            type="button"
            className="btn"
            onClick={() =>
              resolve.mutate({ itemId: item.id, action: 'accept_labeller', destination })
            }
          >
            Labeller right
          </button>
          <input
            aria-label={`Other value for item ${item.id}`}
            placeholder="other value"
            value={choice}
            onChange={(e) => setChoice(e.target.value)}
          />
          <button
            type="button"
            className="btn"
            disabled={!choice}
            onClick={() =>
              resolve.mutate({ itemId: item.id, action: 'choose', value: choice, destination })
            }
          >
            Set
          </button>
          <button
            type="button"
            className="link"
            onClick={() => resolve.mutate({ itemId: item.id, action: 'discard' })}
          >
            Discard
          </button>
        </div>
        {resolve.error && <ErrorBox error={resolve.error} />}
      </td>
    </tr>
  );
}

function ReviewSection({ agentId }: { agentId: number }) {
  const { data, isLoading, error } = useReviewQueue(agentId);
  const exp = useImprovementExport(agentId);
  return (
    <section className="card stack" aria-labelledby="review-h">
      <div className="card-head">
        <h2 id="review-h">Review queue</h2>
        <span className="spacer" />
        <button type="button" className="btn" disabled={exp.isPending} onClick={() => exp.mutate()}>
          Export training and gold data
        </button>
      </div>
      <p className="small muted mt-0">
        Dimensions where the classifier and the labeller disagreed, plus a small random sample of
        agreements (the audit rate), for a person to settle. Confident disagreements come first -
        the likeliest misroutes. Each resolution becomes a training row or a fresh gold row, never
        both.
      </p>
      {exp.data && (
        <Banner kind="info">
          Training: {exp.data.train.rows} row(s), gold: {exp.data.gold.rows} row(s) (catalog v
          {exp.data.catalog.version}).{' '}
          <button
            type="button"
            className="link"
            onClick={() => download('platform-train.csv', exp.data!.train.csv)}
          >
            Download training CSV
          </button>{' '}
          <button
            type="button"
            className="link"
            onClick={() => download('platform-gold.csv', exp.data!.gold.csv)}
          >
            Download gold CSV
          </button>
        </Banner>
      )}
      {exp.error && <ErrorBox error={exp.error} />}
      {isLoading && <Spinner label="Loading the review queue" />}
      {!!error && <ErrorBox error={error} />}
      {data && data.length === 0 && (
        <Empty title="Nothing to review">
          Every labelled turn agreed with the classifier, or was not sampled for audit. Agreements
          where the classifier was unsure became training rows on their own.
        </Empty>
      )}
      {data && data.length > 0 && (
        <div className="table-wrap">
          <table aria-label="Review queue">
            <thead>
              <tr>
                <th scope="col">Request</th>
                <th scope="col">Dimension</th>
                <th scope="col">Classifier</th>
                <th scope="col">Labeller</th>
                <th scope="col">Resolve</th>
              </tr>
            </thead>
            <tbody>
              {data.map((item) => (
                <ReviewRow key={item.id} agentId={agentId} item={item} />
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}

// ------------------------------------------------------------------ health report
function reportLabel(r: HealthReport): string {
  const kind = r.trigger === 'schedule' ? 'Scheduled' : 'On demand';
  return `${kind} · ${r.window_start ? fmtDate(r.window_start) : '…'} – ${fmtDate(r.window_end)} · ${r.body.runs} routed run(s)`;
}

function HealthSection({ agentId }: { agentId: number }) {
  const { data, isLoading, error } = useHealthReports(agentId);
  const run = useRunHealthReport(agentId);
  // the newest report unless an earlier one is picked; a new report is selected as soon as it is made
  const [picked, setPicked] = useState<number | null>(null);
  const latest = data?.find((r) => r.id === picked) ?? data?.[0];
  return (
    <section className="card stack" aria-labelledby="health-h">
      <div className="card-head">
        <h2 id="health-h">Classifier health</h2>
        <span className="spacer" />
        <button
          type="button"
          className="btn"
          disabled={run.isPending}
          onClick={() => run.mutate(undefined, { onSuccess: (r) => setPicked(r.id) })}
          title="A report over the last schedule's length up to now; it does not move the schedule"
        >
          {run.isPending ? 'Reporting…' : 'Report now'}
        </button>
      </div>
      <p className="small muted mt-0">
        Scheduled reports cover the time since the previous scheduled one. <em>Report now</em>{' '}
        covers the last schedule&apos;s length up to now, without moving the schedule. Every report
        is kept.
      </p>
      {run.error && <ErrorBox error={run.error} />}
      {isLoading && <Spinner label="Loading health reports" />}
      {!!error && <ErrorBox error={error} />}
      {data && !latest && <Empty title="No report yet" />}
      {data && data.length > 1 && latest && (
        <div className="field m-0">
          <label htmlFor="health-report">Report</label>
          <select
            id="health-report"
            value={latest.id}
            onChange={(e) => setPicked(Number(e.target.value))}
          >
            {data.map((r) => (
              <option key={r.id} value={r.id}>
                {reportLabel(r)}
              </option>
            ))}
          </select>
        </div>
      )}
      {latest && (
        <>
          <p className="small muted mt-0" aria-label="Report window">
            {reportLabel(latest)} · {latest.body.queue.open} item(s) open for review.
          </p>
          <div className="table-wrap">
            <table aria-label="Decided by the classifier">
              <thead>
                <tr>
                  <th scope="col">Head</th>
                  <th scope="col">Decided on its own</th>
                </tr>
              </thead>
              <tbody>
                {Object.entries(latest.body.decided_share).map(([head, d]) => (
                  <tr key={head}>
                    <th scope="row">{head}</th>
                    <td>
                      {fmtPct(d.share)} <span className="small muted">of {d.turns}</span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {latest.findings.length === 0 ? (
            <p className="small">No findings.</p>
          ) : (
            <ul aria-label="Findings">
              {latest.findings.map((f, i) => (
                <li key={i}>
                  <strong>{f.type}</strong>: {f.message}
                </li>
              ))}
            </ul>
          )}
          {latest.body.suggested_build && (
            <p className="small">
              Targeted training data for the llms build: <code>{latest.body.suggested_build}</code>
            </p>
          )}
        </>
      )}
    </section>
  );
}

// ------------------------------------------------------------------ releases
/** The browser's time zone, e.g. `Asia/Kolkata`: the cut-off is entered and shown in it, and stored in UTC. */
const LOCAL_TZ = Intl.DateTimeFormat().resolvedOptions().timeZone;

const BASIS_LABEL: Record<ReleaseBasis, string> = {
  fresh_gold: 'Fresh gold (reviewed gold turns)',
  frozen_gold: 'Frozen gold (llms reports)',
  both: 'Both',
};

async function readJson(file: File): Promise<unknown> {
  try {
    return JSON.parse(await file.text());
  } catch {
    throw new Error(`${file.name} is not a JSON file`);
  }
}

/** The llms `route_eval` reports a frozen-gold evaluation compares: the candidate's, and the current classifier's. */
function FrozenGoldReports({ agentId, release }: { agentId: number; release: ClassifierRelease }) {
  const attach = useAttachFrozenGold(agentId);
  const [candidate, setCandidate] = useState<File | null>(null);
  const [baseline, setBaseline] = useState<File | null>(null);
  const [readError, setReadError] = useState<string | null>(null);
  const submit = async () => {
    setReadError(null);
    try {
      const frozen_gold = await readJson(candidate!);
      const baseline_frozen_gold = baseline ? await readJson(baseline) : undefined;
      attach.mutate({ releaseId: release.id, frozen_gold, baseline_frozen_gold });
    } catch (e) {
      setReadError((e as Error).message);
    }
  };
  return (
    <details className="small">
      <summary>
        Frozen-gold reports:{' '}
        {release.has_frozen_gold ? 'candidate attached' : 'no candidate report'}
        {release.has_frozen_gold &&
          (release.has_frozen_baseline
            ? ', current classifier attached'
            : ', current classifier from the promoted release (if any)')}
      </summary>
      <p className="muted">
        Run <code>python -m classifier_model.route_eval --backend classifier</code> in the llms
        repository on its frozen <code>gold.csv</code>, once with <code>--artifacts</code> pointing
        at the candidate's bundles and once at the current ones, then attach both JSON reports.
      </p>
      <div className="row">
        <div className="field m-0">
          <label htmlFor={`frozen-cand-${release.id}`}>Candidate report</label>
          <input
            id={`frozen-cand-${release.id}`}
            type="file"
            accept="application/json,.json"
            onChange={(e) => setCandidate(e.target.files?.[0] ?? null)}
          />
        </div>
        <div className="field m-0">
          <label htmlFor={`frozen-base-${release.id}`}>Current classifier report</label>
          <input
            id={`frozen-base-${release.id}`}
            type="file"
            accept="application/json,.json"
            onChange={(e) => setBaseline(e.target.files?.[0] ?? null)}
          />
        </div>
        <button
          type="button"
          className="btn"
          disabled={!candidate || attach.isPending}
          onClick={() => void submit()}
        >
          Attach reports
        </button>
      </div>
      {readError && <Banner kind="error">{readError}</Banner>}
      {attach.error && <ErrorBox error={attach.error} />}
    </details>
  );
}

function ReleaseRow({ agentId, release }: { agentId: number; release: ClassifierRelease }) {
  const evaluate = useEvaluateRelease(agentId);
  const promote = usePromoteRelease(agentId);
  const [thresholds, setThresholds] = useState<Record<string, string>>({});
  const [confirming, setConfirming] = useState(false);
  const [chosen, setChosen] = useState<ReleaseBasis | null>(null);
  const basis: ReleaseBasis =
    chosen ?? release.basis ?? (release.has_frozen_gold ? 'both' : 'fresh_gold');
  const evaluable = ['registered', 'passed', 'failed', 'insufficient'].includes(release.status);
  const values = Object.fromEntries(
    Object.entries(release.recommended).map(([h, v]) => [h, Number(thresholds[h] ?? v)]),
  );
  return (
    <li className="stack">
      <div className="row">
        <strong>
          #{release.id} <code>{release.candidate_provider}</code>
        </strong>
        <span className="badge">{release.status}</span>
        <span className="small muted">
          cut-off {fmtDate(release.training_cutoff)} ({LOCAL_TZ})
        </span>
        {release.basis && (
          <span className="small muted">evaluated on {BASIS_LABEL[release.basis]}</span>
        )}
        <span className="spacer" />
        {evaluable && (
          <>
            <label className="small" htmlFor={`basis-${release.id}`}>
              Evaluate on
            </label>
            <select
              id={`basis-${release.id}`}
              value={basis}
              onChange={(e) => setChosen(e.target.value as ReleaseBasis)}
            >
              {(['fresh_gold', 'frozen_gold', 'both'] as const).map((b) => (
                <option
                  key={b}
                  value={b}
                  disabled={b === 'frozen_gold' && !release.has_frozen_gold}
                >
                  {BASIS_LABEL[b]}
                </option>
              ))}
            </select>
            <button
              type="button"
              className="btn"
              disabled={evaluate.isPending}
              onClick={() => evaluate.mutate({ releaseId: release.id, basis })}
            >
              {evaluate.isPending ? 'Evaluating…' : 'Evaluate'}
            </button>
          </>
        )}
      </div>
      {evaluable && <FrozenGoldReports agentId={agentId} release={release} />}
      {Object.keys(release.gates).length > 0 && (
        <table aria-label={`Gates of release ${release.id}`}>
          <tbody>
            {Object.entries(release.gates).map(([gate, g]) => (
              <tr key={gate}>
                <th scope="row">{gate}</th>
                <td>{g.result}</td>
                <td className="small">
                  {g.candidate !== undefined
                    ? `candidate ${g.candidate} vs current ${g.current}`
                    : (g.reason ?? (g.rows !== undefined ? `${g.rows} row(s)` : ''))}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {release.status === 'passed' && (
        <div className="stack">
          <div className="row">
            {Object.entries(release.recommended).map(([head, v]) => (
              <div className="field m-0" key={head}>
                <label htmlFor={`th-${release.id}-${head}`}>{head} min_confidence</label>
                <input
                  id={`th-${release.id}-${head}`}
                  value={thresholds[head] ?? String(v)}
                  onChange={(e) => setThresholds({ ...thresholds, [head]: e.target.value })}
                />
              </div>
            ))}
          </div>
          {!confirming ? (
            <button type="button" className="btn primary" onClick={() => setConfirming(true)}>
              Promote...
            </button>
          ) : (
            <Banner kind="warn">
              Promoting points <code>{release.provider}</code> at <code>{release.endpoint}</code>{' '}
              and saves the catalog with these thresholds. It affects every router using that
              classifier: {(release.affected_routers ?? []).join(', ') || 'none'}.{' '}
              <button
                type="button"
                className="btn primary"
                onClick={() => promote.mutate({ releaseId: release.id, thresholds: values })}
              >
                Confirm promotion
              </button>{' '}
              <button type="button" className="link" onClick={() => setConfirming(false)}>
                Cancel
              </button>
            </Banner>
          )}
        </div>
      )}
      {evaluate.error && <ErrorBox error={evaluate.error} />}
      {promote.error && <ErrorBox error={promote.error} />}
    </li>
  );
}

function ReleasesSection({ agentId }: { agentId: number }) {
  const { data, isLoading, error } = useReleases(agentId);
  const register = useRegisterRelease(agentId);
  const rollback = useRollbackRelease(agentId);
  const [provider, setProvider] = useState('');
  const [cutoff, setCutoff] = useState('');
  const promoted = data?.some((r) => r.status === 'promoted');
  return (
    <section className="card stack" aria-labelledby="releases-h">
      <div className="card-head">
        <h2 id="releases-h">Classifier releases</h2>
        <span className="spacer" />
        {promoted && (
          <button type="button" className="btn" onClick={() => rollback.mutate(undefined)}>
            Roll back
          </button>
        )}
      </div>
      <p className="small muted mt-0">
        A retrained classifier is served on its own port, registered as a custom-kind provider, and
        compared with the current one. Choose what decides it: <strong>fresh gold</strong> - turns
        you sent to gold in the review queue (at least 30 rows per dimension) - or{' '}
        <strong>frozen gold</strong> - the llms <code>route_eval</code> reports on its hand-checked
        gold set, attached to the release - or both.
      </p>
      <div className="row">
        <div className="field m-0">
          <label htmlFor="release-provider">Candidate provider</label>
          <input
            id="release-provider"
            placeholder="classifier_candidate"
            value={provider}
            onChange={(e) => setProvider(e.target.value)}
          />
        </div>
        <div className="field m-0">
          <label htmlFor="release-cutoff">Training cut-off ({LOCAL_TZ})</label>
          <input
            id="release-cutoff"
            type="datetime-local"
            value={cutoff}
            onChange={(e) => setCutoff(e.target.value)}
          />
        </div>
        <button
          type="button"
          className="btn"
          disabled={!provider || !cutoff || register.isPending}
          onClick={() =>
            register.mutate({
              candidate_provider: provider,
              training_cutoff: new Date(cutoff).toISOString(),
            })
          }
        >
          Register candidate
        </button>
      </div>
      {register.error && <ErrorBox error={register.error} />}
      {rollback.error && <ErrorBox error={rollback.error} />}
      {isLoading && <Spinner label="Loading releases" />}
      {!!error && <ErrorBox error={error} />}
      {data && data.length > 0 && (
        <ul aria-label="Releases" className="stack">
          {data.map((r) => (
            <ReleaseRow key={r.id} agentId={agentId} release={r} />
          ))}
        </ul>
      )}
    </section>
  );
}

/** The router's improvement section on the Tiering tab: the loop, its review queue, health reports and releases. */
export default function ImprovementPanel({ agentId }: { agentId: number }) {
  return (
    <div className="stack">
      <LoopSection agentId={agentId} />
      <HealthSection agentId={agentId} />
      <ReviewSection agentId={agentId} />
      <ReleasesSection agentId={agentId} />
    </div>
  );
}
