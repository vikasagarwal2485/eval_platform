import type { TurnGovernanceDetail } from '../../api/types';
import { AUDIT_ONLY_NOTE } from './GovernanceSpecPanel';

/** add-external-agent-policy-specs: an external turn's audit-only `output` policy findings - counts, never the
 * matched text - and whether the stored answer was redacted. */
export function OutputFindings({ detail }: { detail?: TurnGovernanceDetail | null }) {
  const findings = detail?.output_findings ?? [];
  if (!findings.length) return null;
  return (
    <section aria-label="Output policy findings" className="stack gap-sm">
      <div className="row">
        <strong className="small">Output policies</strong>
        <span className="badge warn">audit only</span>
        {detail?.output_redacted && <span className="badge">stored answer redacted</span>}
        {!!detail?.output_policy_violation?.length && (
          <span className="badge bad">violation flagged</span>
        )}
      </div>
      <ul className="list-tight small">
        {findings.map((f, i) => (
          <li key={i}>
            <code>{f.policy_id}</code> ({f.source}) {f.action === 'deny' ? 'flagged' : 'redacted'}
            {Object.keys(f.counts).length
              ? `: ${Object.entries(f.counts)
                  .map(([t, n]) => `${t} ${n}`)
                  .join(', ')}`
              : ''}
          </li>
        ))}
      </ul>
      <p className="small muted mt-0">{AUDIT_ONLY_NOTE}</p>
    </section>
  );
}
