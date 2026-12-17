import type { RoutingCheck as RoutingCheckData, RoutingCheckDimension } from '../../api/types';
import { fmtDate, fmtMs } from '../../lib/format';
import { Fields, Trunc } from '../DetailParts';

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
  const disagreed =
    check.state === 'checked'
      ? check.dimensions.filter((d) => d.outcome === 'disagreed').length
      : 0;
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
          <Fields
            items={[
              ['Checked by', check.labeller],
              ['Against', 'the classifier'],
              ['Checked at', check.checked_at ? fmtDate(check.checked_at) : null],
              ['Latency', check.latency_ms != null ? fmtMs(check.latency_ms) : null],
              [
                'Outcome',
                <span
                  key="o"
                  className={`badge ${disagreed ? 'warn' : 'good'}`}
                  title={`${disagreed} of ${check.dimensions.length} dimensions disagreed`}
                >
                  {disagreed
                    ? `${disagreed} of ${check.dimensions.length} disagreed`
                    : `all ${check.dimensions.length} agreed`}
                </span>,
              ],
            ]}
          />
          <table className="detail-table" aria-label="Routing decision check">
            <colgroup>
              <col className="w-15" />
              <col className="w-20" />
              <col className="w-20" />
              <col />
            </colgroup>
            <thead>
              <tr>
                <th scope="col">Dimension</th>
                <th scope="col">Classifier</th>
                <th scope="col">Labeller</th>
                <th scope="col">Result</th>
              </tr>
            </thead>
            <tbody>
              {check.dimensions.map((d) => {
                const classifier = `${d.classifier_value ?? '-'}${conf(d.classifier_confidence)}`;
                const labeller = `${d.labeller_value ?? '-'}${conf(d.labeller_confidence)}`;
                const changed =
                  d.classifier_value != null &&
                  d.labeller_value != null &&
                  d.classifier_value !== d.labeller_value;
                return (
                  <tr key={d.dimension}>
                    <th scope="row">{DIMENSION_LABEL[d.dimension]}</th>
                    <td>
                      <Trunc text={classifier} />
                    </td>
                    <td className={changed ? 'text-warn' : undefined}>
                      <Trunc text={labeller} />
                    </td>
                    <td>
                      <span
                        className={`badge trunc ${d.outcome === 'disagreed' ? 'warn' : d.outcome ? 'good' : ''}`}
                        title={result(d)}
                      >
                        {result(d)}
                      </span>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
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
