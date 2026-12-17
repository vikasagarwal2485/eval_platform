import { useMemo, useState } from 'react';
import { useRevision, type Revision } from '../../api/harness';
import { lineDiff } from '../../lib/diff';

/** Compare any two revisions of an agent, line by line over their spec YAML - a hosted agent's harness spec or an
 * external agent's governance spec (both live in the same revision store). Defaults to the two newest. */
export default function RevisionDiff({
  agentId,
  revisions,
}: {
  agentId: number;
  revisions: Revision[];
}) {
  const numbers = revisions.map((r) => r.number).sort((x, y) => x - y);
  // only the user's picks are state: the defaults follow the list, which may arrive after the first render
  const [picked, setPicked] = useState<{ from: number | null; to: number | null }>({
    from: null,
    to: null,
  });
  const from = picked.from ?? (numbers.length > 1 ? numbers[numbers.length - 2] : null);
  const to = picked.to ?? (numbers.length ? numbers[numbers.length - 1] : null);
  const setFrom = (n: number) => setPicked((p) => ({ ...p, from: n }));
  const setTo = (n: number) => setPicked((p) => ({ ...p, to: n }));
  const { data: a } = useRevision(agentId, from);
  const { data: b } = useRevision(agentId, to);
  const lines = useMemo(
    () =>
      a?.spec_yaml !== undefined && b?.spec_yaml !== undefined
        ? lineDiff(a.spec_yaml, b.spec_yaml)
        : [],
    [a?.spec_yaml, b?.spec_yaml],
  );
  if (numbers.length < 2) return null;
  return (
    <section className="card stack" aria-labelledby="rev-diff-h">
      <h2 id="rev-diff-h">Compare revisions</h2>
      <div className="row">
        <label htmlFor="rev-diff-from">From</label>
        <select
          id="rev-diff-from"
          value={from ?? ''}
          onChange={(e) => setFrom(Number(e.target.value))}
        >
          {numbers.map((n) => (
            <option key={n} value={n}>
              revision {n}
            </option>
          ))}
        </select>
        <label htmlFor="rev-diff-to">To</label>
        <select id="rev-diff-to" value={to ?? ''} onChange={(e) => setTo(Number(e.target.value))}>
          {numbers.map((n) => (
            <option key={n} value={n}>
              revision {n}
            </option>
          ))}
        </select>
      </div>
      <pre className="output" aria-label="Revision diff">
        {lines.map((l, i) => (
          <div
            key={i}
            className={
              l.kind === 'added' ? 'diff-added' : l.kind === 'removed' ? 'diff-removed' : ''
            }
          >
            {l.kind === 'added' ? '+ ' : l.kind === 'removed' ? '- ' : '  '}
            {l.text}
          </div>
        ))}
      </pre>
    </section>
  );
}
