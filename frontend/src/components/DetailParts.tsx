import { useState, type ReactNode } from 'react';

/** Shared building blocks for the drill-down detail views (trace spans, hosted runs, evaluations): fixed column
 * widths, text cut to one line with an ellipsis and the full text on hover - so long ids, model names, prompts
 * and reasons never push a panel wider than its column or wrap into a ragged block. */

export type AttrValue = string | number | boolean;

/** One line of text cut to its column's width with an ellipsis; the full text shows on hover. */
export function Trunc({ text, className }: { text: string; className?: string }) {
  return (
    <span className={`trunc${className ? ` ${className}` : ''}`} title={text}>
      {text}
    </span>
  );
}

/** A key/value row: both cut to one line (full text on hover); clicking the value wraps it in full, since a
 * value can be a whole prompt or payload that a tooltip can't usefully hold. */
function KeyValueRow({ k, v }: { k: string; v: string }) {
  const [full, setFull] = useState(false);
  return (
    <tr>
      <th scope="row">
        <Trunc text={k} />
      </th>
      <td
        className={full ? 'kv-full' : undefined}
        onClick={() => setFull((f) => !f)}
        title={full ? undefined : v}
      >
        <code className={full ? undefined : 'trunc'}>{v}</code>
      </td>
    </tr>
  );
}

export function KeyValueTable({
  attributes,
  label,
  sort = true,
}: {
  attributes: Record<string, AttrValue>;
  label: string;
  sort?: boolean;
}) {
  const entries = Object.entries(attributes);
  if (sort) entries.sort(([a], [b]) => a.localeCompare(b));
  if (entries.length === 0) return <div className="muted small">No {label.toLowerCase()}.</div>;
  return (
    <table className="kv-table" aria-label={label}>
      <colgroup>
        <col className="kv-key" />
        <col />
      </colgroup>
      <tbody>
        {entries.map(([k, v]) => (
          <KeyValueRow key={k} k={k} v={String(v)} />
        ))}
      </tbody>
    </table>
  );
}

/** A label/value grid - fixed label width, values cut to fit with the full text on hover. A `null` value is
 * left out; a ReactNode value (a badge, a link) is shown as is. */
export function Fields({ items }: { items: [string, string | ReactNode | null | undefined][] }) {
  return (
    <dl className="kv-fields">
      {items
        .filter(([, value]) => value !== null && value !== undefined && value !== '')
        .map(([label, value]) => (
          <div key={label}>
            <dt>{label}</dt>
            <dd>{typeof value === 'string' ? <Trunc text={value} /> : value}</dd>
          </div>
        ))}
    </dl>
  );
}
