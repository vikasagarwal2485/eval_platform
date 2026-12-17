import { useState } from 'react';
import { ApiError } from '../../api/client';
import {
  BATCH_ACTIVE,
  useCancelBatch,
  useStartBatch,
  useSuiteBatch,
  useSuiteBatches,
  type BatchSuite,
  type SuiteBatch,
} from '../../api/harness';
import { useSuites } from '../../api/hooks';
import type { Suite } from '../../api/types';
import { fmtDate, fmtPct } from '../../lib/format';
import { useToast } from '../Toast';
import { Banner, Empty, ErrorBox, Spinner } from '../ui';

const STATUS_BADGE: Record<string, string> = {
  pending: '',
  running: 'info',
  done: 'good',
  cancelled: 'warn',
  interrupted: 'warn',
  error: 'bad',
};
const RESULT_BADGE: Record<string, string> = { passed: 'good', failed: 'bad', unscored: '' };

function SuitePicker({
  suites,
  order,
  onToggle,
}: {
  suites: Suite[];
  order: number[];
  onToggle: (id: number) => void;
}) {
  const starters = suites.filter((s) => s.is_builtin);
  const own = suites.filter((s) => !s.is_builtin);
  const group = (title: string, list: Suite[]) =>
    list.length > 0 && (
      <fieldset className="stack" aria-label={title}>
        <legend className="small muted">{title}</legend>
        {list.map((s) => {
          const at = order.indexOf(s.id);
          return (
            <label key={s.id} className="row">
              <input type="checkbox" checked={at >= 0} onChange={() => onToggle(s.id)} />
              <span>{s.name}</span>
              <span className="small muted">{s.case_count} case(s)</span>
              {at >= 0 && <span className="badge info">batch {at + 1}</span>}
            </label>
          );
        })}
      </fieldset>
    );
  return (
    <div className="stack">
      {group('Starter suites', starters)}
      {group('Your suites', own)}
    </div>
  );
}

function SuiteRows({ batch }: { batch: SuiteBatch }) {
  const active = BATCH_ACTIVE.includes(batch.status);
  const label = (s: BatchSuite) => {
    if (active && batch.current_suite_id === s.suite_id) return 'running';
    if (s.run === 0) return active ? 'waiting' : 'not run';
    return s.run >= s.cases ? 'done' : 'partial';
  };
  return (
    <div className="table-wrap">
      <table aria-label={`Batch ${batch.id} suites`}>
        <thead>
          <tr>
            <th scope="col">#</th>
            <th scope="col">Suite</th>
            <th scope="col">State</th>
            <th scope="col">Run</th>
            <th scope="col">Passed</th>
            <th scope="col">Failed</th>
            <th scope="col">Unscored</th>
            <th scope="col">Errors</th>
            <th scope="col">Accuracy</th>
          </tr>
        </thead>
        <tbody>
          {batch.suites.map((s, i) => (
            <tr key={s.suite_id}>
              <td>{i + 1}</td>
              <td>{s.name}</td>
              <td>
                <span className={`badge ${label(s) === 'running' ? 'info' : ''}`}>{label(s)}</span>
              </td>
              <td>
                {s.run}/{s.cases}
              </td>
              <td>{s.passed}</td>
              <td>{s.failed}</td>
              <td>{s.unscored}</td>
              <td>{s.errors}</td>
              <td>{s.accuracy === null ? '-' : fmtPct(s.accuracy)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function CaseTable({ agentId, batchId }: { agentId: number; batchId: number }) {
  const { data, isLoading, error } = useSuiteBatch(agentId, batchId);
  if (isLoading) return <Spinner label="Loading cases" />;
  if (error) return <ErrorBox error={error} title="Could not load the batch's cases." />;
  const cases = data?.cases ?? [];
  if (cases.length === 0) return <p className="small muted">No case has run yet.</p>;
  const names = Object.fromEntries((data?.suites ?? []).map((s) => [s.suite_id, s.name]));
  return (
    <div className="table-wrap">
      <table aria-label={`Batch ${batchId} cases`}>
        <thead>
          <tr>
            <th scope="col">Suite</th>
            <th scope="col">Case</th>
            <th scope="col">Category</th>
            <th scope="col">Result</th>
            <th scope="col">Run status</th>
            <th scope="col">Turn</th>
          </tr>
        </thead>
        <tbody>
          {cases.map((c) => (
            <tr key={c.id}>
              <td className="small">{c.suite_id !== null ? names[c.suite_id] : '-'}</td>
              <td>{c.title}</td>
              <td className="small">{c.category}</td>
              <td>
                <span className={`badge ${RESULT_BADGE[c.result] ?? ''}`}>{c.result}</span>{' '}
                {c.outcome && c.outcome !== c.result && (
                  <span className="small muted">{c.outcome}</span>
                )}
              </td>
              <td className="small" title={c.error ?? undefined}>
                {c.status}
              </td>
              <td className="small">{c.turn_id !== null ? `#${c.turn_id}` : '-'}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function BatchCard({ agentId, batch }: { agentId: number; batch: SuiteBatch }) {
  const cancel = useCancelBatch(agentId);
  const toast = useToast();
  const [open, setOpen] = useState(false);
  const active = BATCH_ACTIVE.includes(batch.status);
  return (
    <section className="card stack" aria-label={`Batch ${batch.id}`}>
      <div className="card-head">
        <h3 className="card-title-h3">Batch run {batch.id}</h3>
        <span className={`badge ${STATUS_BADGE[batch.status] ?? ''}`}>{batch.status}</span>
        <span className="badge">{batch.mode}</span>
        <span className="spacer" />
        <span className="small muted">
          {fmtDate(batch.created_at)} by {batch.created_by}
        </span>
        {active && (
          <button
            type="button"
            className="link"
            disabled={batch.cancel_requested || cancel.isPending}
            onClick={() =>
              cancel.mutate(batch.id, {
                onSuccess: () =>
                  toast.success(`Batch run ${batch.id} stops after its current case.`),
              })
            }
          >
            {batch.cancel_requested ? 'Stopping…' : 'Cancel'}
          </button>
        )}
      </div>
      <div className="row">
        <progress
          max={Math.max(batch.total, 1)}
          value={batch.completed}
          aria-label={`Batch ${batch.id} progress`}
        />
        <span className="small">
          {batch.completed}/{batch.total} case(s) · {batch.summary.passed} passed,{' '}
          {batch.summary.failed} failed, {batch.summary.unscored} unscored
          {batch.summary.accuracy !== null && ` · accuracy ${fmtPct(batch.summary.accuracy)}`}
        </span>
      </div>
      {batch.error && (
        <Banner kind={batch.status === 'error' ? 'error' : 'warn'}>{batch.error}</Banner>
      )}
      <SuiteRows batch={batch} />
      <div>
        <button
          type="button"
          className="link"
          aria-expanded={open}
          onClick={() => setOpen((o) => !o)}
        >
          {open ? 'Hide cases' : 'Show cases'}
        </button>
      </div>
      {open && <CaseTable agentId={agentId} batchId={batch.id} />}
    </section>
  );
}

/** Run test suites through a hosted agent (a router, here) in batches: each selected suite is one batch, the batches
 * run one after another in the order they were picked, and each case is sent on its own. In live mode every case is
 * an ordinary turn - evaluated, and labelled by the improvement loop when it is on. */
export default function SuiteBatchesPanel({ agentId }: { agentId: number }) {
  const { data: suites, isLoading } = useSuites();
  const { data: batches } = useSuiteBatches(agentId);
  const start = useStartBatch(agentId);
  const toast = useToast();
  const [order, setOrder] = useState<number[]>([]);
  const [mode, setMode] = useState<'live' | 'test'>('live');
  const [formatPrompts, setFormatPrompts] = useState(true);

  const toggle = (id: number) =>
    setOrder((o) => (o.includes(id) ? o.filter((x) => x !== id) : [...o, id]));
  const byId = Object.fromEntries((suites ?? []).map((s) => [s.id, s]));
  const total = order.reduce((n, id) => n + (byId[id]?.case_count ?? 0), 0);
  const running = (batches ?? []).some((b) => BATCH_ACTIVE.includes(b.status));
  const rejected = start.error instanceof ApiError ? start.error : null;

  const submit = (e: React.FormEvent) => {
    e.preventDefault();
    start.mutate(
      { suite_ids: order, mode, format_prompts: formatPrompts },
      {
        onSuccess: (b) => {
          toast.success(
            `Batch run ${b.id} started: ${b.total} case(s) in ${order.length} batch(es).`,
          );
          setOrder([]);
        },
      },
    );
  };

  return (
    <div className="stack">
      <form className="card stack" onSubmit={submit} aria-labelledby="batches-h">
        <h2 id="batches-h">Run suites in batches</h2>
        <p className="small muted mt-0">
          Pick one or more suites - each one is a batch. The batches run one after another in the
          order you pick them, and each case is sent on its own. In <strong>live</strong> mode every
          case is an ordinary turn of the active revision: it shows up under Live, is scored by the
          agent's evaluators against the case's expected answer and, when the improvement loop is
          on, its routing decision is checked. <strong>Test</strong> mode runs the staged revision
          and keeps the runs in the ledger only.
        </p>
        {isLoading ? (
          <Spinner label="Loading suites" />
        ) : (
          <SuitePicker suites={suites ?? []} order={order} onToggle={toggle} />
        )}
        <fieldset className="row" aria-label="Mode">
          <label>
            <input
              type="radio"
              name="batch-mode"
              checked={mode === 'live'}
              onChange={() => setMode('live')}
            />{' '}
            Live (active revision)
          </label>
          <label>
            <input
              type="radio"
              name="batch-mode"
              checked={mode === 'test'}
              onChange={() => setMode('test')}
            />{' '}
            Test (staged revision)
          </label>
        </fieldset>
        <label className="row">
          <input
            type="checkbox"
            checked={formatPrompts}
            onChange={(e) => setFormatPrompts(e.target.checked)}
          />
          <span>
            Add the answer-format instruction a model evaluation uses{' '}
            <span className="small muted">
              (so classification and reasoning answers can be scored exactly; the router sees it
              too)
            </span>
          </span>
        </label>
        {running && (
          <Banner kind="info">
            A batch run is under way for this agent - start the next one when it finishes.
          </Banner>
        )}
        {rejected && (
          <ErrorBox error={rejected} title={`Not started (${rejected.code ?? rejected.status}).`} />
        )}
        <div className="row">
          <button type="submit" disabled={order.length === 0 || running || start.isPending}>
            {start.isPending
              ? 'Starting…'
              : `Run ${order.length || ''} batch${order.length === 1 ? '' : 'es'}${total ? ` (${total} cases)` : ''}`}
          </button>
        </div>
      </form>

      {batches && batches.length === 0 && (
        <Empty title="No batch runs yet">Pick suites above to run them through this agent.</Empty>
      )}
      {(batches ?? []).map((b) => (
        <BatchCard key={b.id} agentId={agentId} batch={b} />
      ))}
    </div>
  );
}
