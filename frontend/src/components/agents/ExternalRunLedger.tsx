/** add-external-test-run-ledger: an external agent's Runs tab - its Test console runs, newest first - shown through
 * the shared Runs view (`runs/RunView`) so it reads exactly like a hosted agent's. `?tab=runs&run=<id>` opens one. */
import { useEffect, useRef, useState } from 'react';
import {
  useExternalTestRun,
  useExternalTestRuns,
  type ExternalTestRun,
  type ExternalTestRunDetail,
  type RunTurn,
} from '../../api/harness';
import { Empty, ErrorBox, Spinner } from '../ui';
import {
  RunDetailView,
  RunFilters,
  RunsTable,
  type RunDetailModel,
  type RunRowModel,
} from '../runs/RunView';

const EXTERNAL_STATUSES = ['ok', 'running', 'error', 'spawn_failed', 'timeout', 'abandoned'];

function revisionLabel(r: Pick<ExternalTestRun, 'requested_revision' | 'governance_revision'>) {
  return `${r.requested_revision} · ${r.governance_revision ?? '-'}`;
}

/** A list row, seen from `agentId`: for a run routed here, the turns are this agent's (their links point here). */
function externalRow(r: ExternalTestRun, agentId: number): RunRowModel {
  return {
    id: r.id,
    agentId,
    startedAt: r.started_at,
    status: r.status,
    traffic: r.traffic,
    revision: revisionLabel(r),
    actor: r.actor,
    turnIds: r.turn_ids ?? [],
    routedHere: !!r.routed_from,
    routedTo: r.routed_to ?? [],
    usage: { llm_calls: r.usage.llm_calls, tool_calls: r.usage.tool_calls, tokens: r.usage.tokens },
    decisions: r.decisions,
    handoffs: r.handoffs_to_person ?? [],
  };
}

/** A run's detail, seen from `agentId`: for a run routed here, the API sends only this agent's part. */
function externalDetail(run: ExternalTestRunDetail, agentId: number): RunDetailModel {
  const turns = run.turns as RunTurn[];
  const sum = (k: 'llm_calls' | 'tool_calls' | 'tokens') =>
    turns.reduce((n, t) => n + (t.usage?.[k] ?? 0), 0);
  const own = turns.find((t) => t.role === 'own');
  return {
    id: run.id,
    agentId,
    agentName: own?.agent_name ?? null,
    status: run.status,
    traffic: run.traffic,
    revision: revisionLabel(run),
    startedAt: run.started_at,
    endedAt: run.ended_at,
    actor: run.actor,
    usage: { llm_calls: sum('llm_calls'), tool_calls: sum('tool_calls'), tokens: sum('tokens') },
    input: run.input,
    systemPrompt: run.system_prompt,
    skills: run.skills,
    exitCode: run.returncode,
    stderr: run.stderr,
    routing: run.routing_signal ?? null,
    // seen from an agent the run routed to: the agent that started it, on its own Runs tab
    routedFrom: run.routed_from
      ? {
          agentId: run.routed_from.agent_id,
          agentName: run.routed_from.agent_name,
          runId: run.routed_from.id,
          status: run.routed_from.status,
        }
      : null,
    routedTo: [],
    handoffs: run.handoffs_to_person ?? [],
    turns,
  };
}

export default function ExternalRunLedger({
  agentId,
  initialRunId = null,
}: {
  agentId: number;
  initialRunId?: string | null;
}) {
  const [status, setStatus] = useState('');
  const [traffic, setTraffic] = useState('');
  const [open, setOpen] = useState<string | null>(initialRunId);
  const detailRef = useRef<HTMLElement>(null);
  const {
    data: runs,
    isLoading,
    error,
  } = useExternalTestRuns(agentId, status || undefined, traffic || undefined);
  const { data: detail, error: detailError } = useExternalTestRun(agentId, open);
  const openedId = detail?.id;
  useEffect(() => {
    if (openedId && initialRunId) detailRef.current?.scrollIntoView?.({ block: 'start' });
  }, [openedId, initialRunId]);

  return (
    <div className="stack">
      <p className="small muted mt-0">
        Every Test console run of this agent, and every run another agent started that routed to it
        (marked routed): the revision it ran under, how it was routed, and each turn it produced,
        its own and those of the agents it routed to. A live run is an ordinary live turn (Live
        feed, evaluated); a test run is never evaluated or counted in live statistics.
      </p>
      <RunFilters
        traffic={traffic}
        onTraffic={setTraffic}
        trafficOptions={['live', 'test']}
        status={status}
        onStatus={setStatus}
        statusOptions={EXTERNAL_STATUSES}
      />
      {isLoading && <Spinner label="Loading runs" />}
      {!!error && <ErrorBox error={error} />}
      {runs && runs.length === 0 && (
        <Empty title="No test runs yet">
          <p>Runs from the Test console appear here.</p>
        </Empty>
      )}
      {runs && runs.length > 0 && (
        <RunsTable rows={runs.map((r) => externalRow(r, agentId))} openId={open} onOpen={setOpen} />
      )}
      {!!detailError && <ErrorBox error={detailError} title="Could not load this run." />}
      {detail && (
        <section className="card" aria-label="Run detail" ref={detailRef}>
          <RunDetailView run={externalDetail(detail, agentId)} />
        </section>
      )}
    </div>
  );
}
