/** A hosted agent's Runs tab: its run ledger (`harness_run`), shown through the shared Runs view (`runs/RunView`) so it
 * reads exactly like an external agent's. `RunDetail` is the compact run summary the turn page embeds. */
import { useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { useRun, useRuns, type HarnessRun, type HarnessRunDetail } from '../../api/harness';
import { fmtDate, fmtMs } from '../../lib/format';
import { Fields, Trunc } from '../DetailParts';
import { Empty, ErrorBox, Spinner } from '../ui';
import { RoutingSignalView } from './Catalog';
import { HandoffBriefLine, turnHref } from '../agents/Escalation';
import {
  ClassificationView,
  DecisionList,
  RunDetailView,
  RunFilters,
  RunsTable,
  SpansTable,
  STATUS_BADGE,
  runHref,
  type RunDetailModel,
  type RunRowModel,
} from '../runs/RunView';

export { ClassificationView, DecisionList, runHref };

function hostedRow(r: HarnessRun): RunRowModel {
  return {
    id: r.id,
    agentId: r.agent_id,
    startedAt: r.started_at,
    status: r.status,
    traffic: r.traffic,
    revision: r.revision != null ? String(r.revision) : '-',
    turnIds: r.turn_id != null ? [r.turn_id] : [],
    routedHere: !!r.parent_run_id,
    routedTo: r.routed_to ?? [],
    usage: {
      llm_calls: r.usage.llm_calls ?? 0,
      tool_calls: r.usage.tool_calls ?? 0,
      tokens: r.usage.total_tokens ?? 0,
    },
    decisions: r.decision_counts ?? {},
    handoffs: r.handoffs_to_person ?? [],
  };
}

/** A hosted run as the shared detail shows it. */
export function hostedDetail(run: HarnessRunDetail): RunDetailModel {
  const u = run.usage;
  return {
    id: run.id,
    agentId: run.agent_id,
    agentName: run.agent_name,
    status: run.status,
    traffic: run.traffic,
    revision: run.revision != null ? String(run.revision) : '-',
    startedAt: run.started_at,
    endedAt: run.ended_at,
    durationMs: u.duration_ms,
    usage: {
      llm_calls: u.llm_calls ?? 0,
      tool_calls: u.tool_calls ?? 0,
      tokens: u.total_tokens ?? 0,
      cost: u.cost,
    },
    input: run.input,
    error: run.error,
    extraFields: [
      ['Spec hash', run.spec_hash],
      [
        'Difficulty',
        run.difficulty != null ? `${run.difficulty.toFixed(2)} (${run.difficulty_source})` : null,
      ],
      [
        'Routed as',
        run.route_intent
          ? run.route_intent + (run.route_domain ? ` · ${run.route_domain}` : '')
          : null,
      ],
    ],
    classification: run,
    routing: run.routing_signal ?? null,
    routedFrom: run.parent
      ? {
          agentId: run.parent.agent_id,
          agentName: run.parent.agent_name,
          runId: run.parent.id,
          status: run.parent.status,
        }
      : null,
    routedTo: run.children.map((c) => ({
      agentId: c.agent_id,
      agentName: c.agent_name,
      runId: c.id,
      status: c.status,
    })),
    handoffs: run.handoffs_to_person ?? [],
    // a run from before the API listed its turns: its own turn, from the run itself
    turns: run.turns ?? [
      {
        turn_id: run.turn_id ?? 0,
        external_id: run.turn_external_id,
        agent_id: run.agent_id,
        agent_name: run.agent_name,
        role: 'own',
        status: run.status,
        input: run.input,
        output: run.output,
        error: run.error,
        traffic: run.traffic,
        governance_revision: run.revision,
        governance_detail: null,
        trace_id: null,
        usage: {
          llm_calls: u.llm_calls ?? 0,
          tool_calls: u.tool_calls ?? 0,
          tokens: u.total_tokens ?? 0,
        },
        decisions: [],
        run_id: run.id,
        spans: run.spans,
        policy_decisions: run.decisions,
      },
    ],
  };
}

/** The compact summary of the run behind one turn, for the turn page: fields, routing links, hand-offs to a person,
 * classification, policy decisions and the recorded spans. */
export function RunDetail({
  run,
  onOpen,
}: {
  run: HarnessRunDetail;
  onOpen?: (agentId: number, runId: string) => void;
}) {
  const link = (agentId: number, runId: string, label: string) =>
    onOpen ? (
      <button
        type="button"
        className="link trunc detail-link"
        title={label}
        onClick={() => onOpen(agentId, runId)}
      >
        {label}
      </button>
    ) : (
      <Link className="trunc" title={label} to={runHref(agentId, runId)}>
        {label}
      </Link>
    );
  const u = run.usage;
  const routing = [
    ...(run.parent ? [{ dir: 'From', ...run.parent }] : []),
    ...run.children.map((c) => ({ dir: 'To', ...c })),
  ];
  return (
    <div className="stack run-detail" aria-label={`Run ${run.id}`}>
      <div className="row">
        <span className={`badge ${STATUS_BADGE[run.status] ?? ''}`}>{run.status}</span>
        <span className="badge">{run.traffic}</span>
        <Trunc text={`Run ${run.id}`} className="mono small run-detail-id" />
      </div>
      <Fields
        items={[
          ['Agent', run.agent_name],
          ['Revision', run.revision !== null ? String(run.revision) : null],
          ['Spec hash', run.spec_hash],
          [
            'Turn',
            run.turn_id != null ? (
              <Link to={turnHref(run.agent_id, run.turn_id)}>#{run.turn_id}</Link>
            ) : null,
          ],
          ['Started', run.started_at ? fmtDate(run.started_at) : null],
          ['Duration', fmtMs(u.duration_ms)],
          ['Model calls', String(u.llm_calls ?? 0)],
          ['Tool calls', String(u.tool_calls ?? 0)],
          ['Tokens', String(u.total_tokens ?? 0)],
          ['Cost', u.cost !== null && u.cost !== undefined ? `$${u.cost.toFixed(4)}` : null],
          [
            'Difficulty',
            run.difficulty !== null && run.difficulty !== undefined
              ? `${run.difficulty.toFixed(2)} (${run.difficulty_source})`
              : null,
          ],
          [
            'Routed as',
            run.route_intent
              ? run.route_intent + (run.route_domain ? ` · ${run.route_domain}` : '')
              : null,
          ],
        ]}
      />
      {run.error && <ErrorBox error={run.error} />}
      {(run.handoffs_to_person ?? []).map((b) => (
        <div key={b.id}>
          <HandoffBriefLine brief={b} agentId={run.agent_id} />
        </div>
      ))}

      {routing.length > 0 && (
        <table className="detail-table" aria-label="Routing">
          <colgroup>
            <col className="w-15" />
            <col />
            <col className="w-20" />
          </colgroup>
          <thead>
            <tr>
              <th>Routing</th>
              <th>Run</th>
              <th>Status</th>
            </tr>
          </thead>
          <tbody>
            {routing.map((h) => (
              <tr key={`${h.dir}-${h.id}`}>
                <td className="muted">{h.dir === 'From' ? 'Routed from' : 'Routed to'}</td>
                <td>
                  {link(h.agent_id, h.id, `${h.agent_name ?? 'agent'} run ${h.id.slice(0, 8)}`)}
                </td>
                <td>
                  <span className={`badge ${STATUS_BADGE[h.status] ?? ''}`}>{h.status}</span>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}

      {run.data_classification && <ClassificationView run={run} />}
      {run.routing_signal && <RoutingSignalView record={run.routing_signal} />}
      <DecisionList decisions={run.decisions} />
      {run.spans.length > 0 && <SpansTable spans={run.spans} />}
    </div>
  );
}

const HOSTED_STATUSES = ['ok', 'error', 'denied', 'budget_exceeded', 'timeout', 'running'];

/** The agent page's Runs tab for a hosted agent (spec `agent-harness-governance`). */
export default function RunLedger({
  agentId,
  initialRunId = null,
}: {
  agentId: number;
  /** a run to open straight away - from a deep link (`?tab=runs&run=...`), e.g. a routing link */
  initialRunId?: string | null;
}) {
  const [traffic, setTraffic] = useState('');
  const [status, setStatus] = useState('');
  const [open, setOpen] = useState<{ agentId: number; runId: string } | null>(
    initialRunId ? { agentId, runId: initialRunId } : null,
  );
  const detailRef = useRef<HTMLElement>(null);
  const { data: runs, isLoading, error } = useRuns(agentId, traffic, status);
  const { data: detail, error: detailError } = useRun(
    open?.agentId ?? agentId,
    open?.runId ?? null,
  );
  // a run opened from a link lands below the ledger table: bring it into view once it has loaded
  const openedId = detail?.id;
  useEffect(() => {
    if (openedId && initialRunId) detailRef.current?.scrollIntoView?.({ block: 'start' });
  }, [openedId, initialRunId]);

  return (
    <div className="stack">
      <p className="small muted mt-0">
        Every run of this agent - live, Test console, gate and sweep - with what it was asked, how
        it was routed, and each turn it produced, its own and those of the agents it routed to.
      </p>
      <RunFilters
        traffic={traffic}
        onTraffic={setTraffic}
        trafficOptions={['live', 'test', 'gate', 'sweep']}
        status={status}
        onStatus={setStatus}
        statusOptions={HOSTED_STATUSES}
      />
      {isLoading && <Spinner label="Loading runs" />}
      {!!error && <ErrorBox error={error} />}
      {runs && runs.length === 0 && <Empty title="No runs yet" />}
      {runs && runs.length > 0 && (
        <RunsTable
          rows={runs.map(hostedRow)}
          openId={open?.runId ?? null}
          onOpen={(id) => setOpen({ agentId, runId: id })}
        />
      )}
      {!!detailError && <ErrorBox error={detailError} title="Could not load this run." />}
      {detail && (
        <section className="card" aria-label="Run detail" ref={detailRef}>
          <RunDetailView
            run={hostedDetail(detail)}
            onOpenRun={(a, id) => setOpen({ agentId: a, runId: id })}
          />
        </section>
      )}
    </div>
  );
}
