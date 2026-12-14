import type { RoutingCheck as RoutingCheckData, RoutingCheckDimension } from '../../api/types';
import { fmtDate } from '../../lib/format';

const DIMENSION_LABEL: Record<RoutingCheckDimension['dimension'], string> = {
  intent: 'Intent',
  domain: 'Domain',
  band: 'Difficulty',
};

/** Why the improvement loop did not check a routed turn (`compare.skip_reason` and the loop's own rules). */
const SKIP_TEXT: Record<string, string> = {
  guarded: 'a guard answered it directly, so there was no routing decision to check.',
  denied: 'a policy denied the turn.',
  input_withheld: "a policy withheld the turn's input, so it is never sent to the labeller.",
  classification_above_limit:
    "the turn's data classification is stricter than the loop's limit, so it is never sent to the labeller.",
  no_classifier_signal: "the turn did not record the classifier's own answer.",
  not_live: 'only live traffic is checked.',
  not_labelled:
    'the loop passed this turn without labelling it - it ran before the loop was enabled, or the labeller was not allowed or not configured then.',
};

function conf(value: number | null): string {
  return value == null ? '' : ` (${value.toFixed(2)})`;
}

function result(d: RoutingCheckDimension): string {
  if (d.outcome == null) return 'Not compared - one side gave no value';
  if (d.outcome === 'disagreed') {
    if (d.status === 'resolved') return `Disagreed · reviewed: ${d.final_value}`;
    if (d.status === 'discarded') return 'Disagreed · discarded in review';
    return 'Disagreed · waiting for review';
  }
  if (d.outcome === 'agreed_unsure')
    return 'Agreed · classifier was unsure, kept as a training row';
  if (d.status === 'open') return 'Agreed · sampled for review';
  return 'Agreed';
}

/** A router turn's routing decision as the improvement loop's labeller checked it - shown next to the answer's
 * evaluation, because the two are judged separately: an evaluator that wrote part of the answer cannot score it,
 * but can still check a routing decision it took no part in. */
export default function RoutingCheck({ check }: { check: RoutingCheckData }) {
  return (
    <section aria-label="Routing decision" className="mt-sm">
      <h3 className="mb-xs">Routing decision</h3>
      {check.state === 'off' && (
        <div className="muted small">
          Not checked: the improvement loop is not enabled for this router. Enable it on the
          Improvement tab to have its evaluator check each routing decision.
        </div>
      )}
      {check.state === 'pending' && (
        <div className="muted small">
          Waiting for the improvement loop
          {check.labeller ? (
            <>
              {' '}
              (<code>{check.labeller}</code>)
            </>
          ) : null}{' '}
          to check it - it runs every few minutes.
        </div>
      )}
      {check.state === 'skipped' && (
        <div className="muted small">Not checked: {SKIP_TEXT[check.reason] ?? check.reason}</div>
      )}
      {check.state === 'failed' && (
        <div className="muted small">
          <code>{check.labeller}</code> gave no valid answer, so the decision was not compared:{' '}
          {check.error}
        </div>
      )}
      {check.state === 'checked' && (
        <>
          <div className="muted small mb-xs">
            Checked by <code>{check.labeller}</code> against the classifier
            {check.checked_at ? ` · ${fmtDate(check.checked_at)}` : ''}
          </div>
          <div className="table-wrap">
            <table className="small" aria-label="Routing decision check">
              <thead>
                <tr>
                  <th scope="col">Dimension</th>
                  <th scope="col">Classifier</th>
                  <th scope="col">Labeller</th>
                  <th scope="col">Result</th>
                </tr>
              </thead>
              <tbody>
                {check.dimensions.map((d) => (
                  <tr key={d.dimension}>
                    <th scope="row">{DIMENSION_LABEL[d.dimension]}</th>
                    <td>
                      {d.classifier_value ?? '-'}
                      {conf(d.classifier_confidence)}
                    </td>
                    <td>
                      {d.labeller_value ?? '-'}
                      {conf(d.labeller_confidence)}
                    </td>
                    <td>
                      <span
                        className={`badge ${d.outcome === 'disagreed' ? 'warn' : d.outcome ? 'good' : ''}`}
                      >
                        {result(d)}
                      </span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {check.off_catalog.length > 0 && (
            <div className="small muted mt-xs">
              Outside the catalog:{' '}
              {check.off_catalog.map((o) => `${o.dimension} "${o.value}"`).join(', ')}
            </div>
          )}
        </>
      )}
    </section>
  );
}
