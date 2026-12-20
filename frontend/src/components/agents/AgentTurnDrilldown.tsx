import { useState } from 'react';
import type {
  AgentEvaluation,
  AgentJudgement,
  AgentTurnDetail,
  EvaluatorExclusion,
} from '../../api/types';
import { useAgent, useEvaluateTurn } from '../../api/hooks';
import { Link } from 'react-router-dom';
import { useTurnControl, useTurnRun } from '../../api/harness';
import { RunDetail } from '../harness/RunLedger';
import { fmtDate, fmtMs, fmtPct } from '../../lib/format';
import TraceView from '../TraceView';
import { Fields, Trunc } from '../DetailParts';
import { TurnDecisionsTable } from './TestTurnCard';
import RoutingCheck from './RoutingCheck';
import { OutputFindings } from './OutputFindings';
import { OutcomeBadge } from '../ui';
import { HandoffBriefLine, HandoffDetail, turnHref } from './Escalation';

function scoreBadge(value: number | null | undefined): string {
  if (value === null || value === undefined) return '';
  return value >= 0.7 ? 'good' : value >= 0.4 ? 'warn' : 'bad';
}

/** One evaluator's criteria: fixed columns, the reason cut to one line (full on hover, or click to wrap). */
function CriteriaTable({
  criteria,
  judge,
  notApplicable = [],
}: {
  criteria: Record<string, { score: number; reason: string }>;
  judge: string;
  notApplicable?: string[];
}) {
  return (
    <table className="detail-table" aria-label={`Criteria from ${judge}`}>
      <colgroup>
        <col className="w-25" />
        <col className="w-10" />
        <col />
      </colgroup>
      <thead>
        <tr>
          <th>Criterion</th>
          <th className="num">Score</th>
          <th>Reason</th>
        </tr>
      </thead>
      <tbody>
        {Object.entries(criteria).map(([name, c]) => (
          <CriterionRow key={name} name={name} score={c.score} reason={c.reason} />
        ))}
        {notApplicable.map((name) => (
          <tr key={name}>
            <td>
              <Trunc text={name} />
            </td>
            <td className="num muted">n/a</td>
            <td className="muted">
              Not applicable: the hand-off was refused, so no person received it.
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function CriterionRow({ name, score, reason }: { name: string; score: number; reason: string }) {
  const [full, setFull] = useState(false);
  return (
    <tr>
      <td>
        <Trunc text={name} />
      </td>
      <td className="num">
        <span className={`badge ${scoreBadge(score / 5)}`}>{score}/5</span>
      </td>
      <td
        className={`muted clickable${full ? ' kv-full' : ''}`}
        onClick={() => setFull((f) => !f)}
        title={full ? undefined : reason}
      >
        <span className={full ? 'wrap' : 'trunc'}>{reason || '—'}</span>
      </td>
    </tr>
  );
}

/** One evaluator's row in an attempt: model, score, outcome; opens its criteria. */
function JudgementRow({ j, defaultOpen }: { j: AgentJudgement; defaultOpen: boolean }) {
  const [open, setOpen] = useState(defaultOpen);
  const criteria = j.criteria ?? {};
  const expandable = Object.keys(criteria).length > 0 || !!j.error;
  return (
    <>
      <tr
        className={`detail-row${open ? ' selected' : ''}`}
        onClick={expandable ? () => setOpen((o) => !o) : undefined}
      >
        <td>
          {expandable ? (
            <button
              type="button"
              className="link detail-row-toggle trunc"
              aria-expanded={open}
              title={j.judge_model}
              onClick={(e) => {
                e.stopPropagation();
                setOpen((o) => !o);
              }}
            >
              <span aria-hidden="true">{open ? '▾' : '▸'} </span>
              {j.judge_model}
            </button>
          ) : (
            <Trunc text={j.judge_model} />
          )}
        </td>
        <td className="num">
          {j.outcome === 'judged' ? (
            <span className={`badge ${scoreBadge(j.value)}`}>{fmtPct(j.value)}</span>
          ) : (
            '—'
          )}
        </td>
        <td>
          {j.outcome === 'judged' ? (
            <span className="badge good">judged</span>
          ) : (
            <span className="badge bad">failed</span>
          )}
        </td>
        <td className="num muted">{Object.keys(criteria).length || '—'}</td>
      </tr>
      {open && (
        <tr className="detail-expanded">
          <td colSpan={4}>
            {j.error && <div className="field-error">{j.error}</div>}
            {Object.keys(criteria).length > 0 && (
              <CriteriaTable
                criteria={criteria}
                judge={j.judge_model}
                notApplicable={j.not_applicable}
              />
            )}
          </td>
        </tr>
      )}
    </>
  );
}

/** add-config-first-agent-harness: a hosted agent's turn links to the run, revision and spec hash that produced it. */
function HostedRunLink({ agentId, turnId }: { agentId: number; turnId: number }) {
  const { data: agent } = useAgent(agentId);
  const hosted = agent?.runtime === 'hosted';
  const { data: run } = useTurnRun(agentId, turnId, hosted);
  if (!hosted || !run) return null;
  return (
    <details className="mt-sm small detail-section">
      <summary>
        Hosted run <code>{run.id.slice(0, 8)}</code> · revision {run.revision} ·{' '}
        <code>{run.spec_hash.slice(0, 12)}</code>
        {run.children.length > 0 &&
          ` · routed to ${run.children.map((c) => c.agent_name ?? `agent ${c.agent_id}`).join(', ')}`}
      </summary>
      <RunDetail run={run} />
    </details>
  );
}

/** An external agent's turn, shown like a hosted turn's run: the governance revision and traffic it ran under, the Test
 * console run it belongs to, its usage, and each control-plane decision with its policies. */
function ExternalRunLink({ agentId, turnId }: { agentId: number; turnId: number }) {
  const { data: agent } = useAgent(agentId);
  const external = agent !== undefined && agent.runtime !== 'hosted';
  const { data: ctl } = useTurnControl(agentId, turnId, external);
  if (!external || !ctl) return null;
  const counts = Object.entries(ctl.decision_counts)
    .map(([d, n]) => `${d} ${n}`)
    .join(', ');
  const u = ctl.usage;
  return (
    <details className="mt-sm small detail-section">
      <summary>
        External run · {ctl.traffic} traffic
        {ctl.governance_revision !== null && ` · revision ${ctl.governance_revision}`} ·{' '}
        {ctl.decisions.length} decision{ctl.decisions.length === 1 ? '' : 's'}
        {counts && ` (${counts})`}
      </summary>
      <div className="stack run-detail" aria-label={`Governance of turn ${turnId}`}>
        <Fields
          items={[
            ['Traffic', ctl.traffic],
            ['Revision', ctl.governance_revision !== null ? String(ctl.governance_revision) : null],
            [
              'Test console run',
              ctl.test_run_id ? (
                <Link to={`/agents/${agentId}?tab=runs&run=${ctl.test_run_id}`}>
                  {ctl.test_run_id.slice(0, 8)}
                </Link>
              ) : null,
            ],
            ['Model calls', String(u.llm_calls)],
            ['Tool calls', String(u.tool_calls)],
            ['Tokens', String(u.tokens)],
            ['Cost', u.cost ? `$${u.cost.toFixed(4)}` : null],
          ]}
        />
        {ctl.decisions.length > 0 ? (
          <TurnDecisionsTable decisions={ctl.decisions} />
        ) : (
          <p className="muted mt-0">No control-plane decisions were recorded for this turn.</p>
        )}
      </div>
    </details>
  );
}

const SKIP_REASON_TEXT: Record<string, string> = {
  no_eligible_evaluator:
    'every configured evaluator wrote part of this answer, and a model never scores its own work.',
  agent_model_unknown: "the turn's model could not be determined.",
  provider_not_allowed:
    "the org baseline does not allow any of the configured evaluators' providers for this turn's data classification.",
  backlog: 'the evaluation backlog exceeded its limit.',
};

function stepText(steps: EvaluatorExclusion['steps']): string {
  const named = steps
    .filter((s) => s.agent)
    .map((s) => (s.step ? `${s.agent}'s ${s.step} step` : `${s.agent}`));
  return [...new Set(named)].join(', ');
}

/** Why no evaluator could score the answer: each one is a model that wrote part of it, and where. */
function SkippedEvaluation({ evaluation }: { evaluation: AgentEvaluation }) {
  const excluded = evaluation.excluded ?? [];
  return (
    <div className="muted small">
      Answer not scored: {SKIP_REASON_TEXT[evaluation.skip_reason ?? ''] ?? evaluation.skip_reason}
      {excluded.length > 0 && (
        <ul className="list-tight">
          {excluded.map((x) => {
            const where = stepText(x.steps);
            return (
              <li key={x.evaluator}>
                <code>{x.evaluator}</code> is <code>{x.model}</code>
                {where ? `, used by ${where}` : ', one of the models that wrote this turn'}.
              </li>
            );
          })}
        </ul>
      )}
      {evaluation.skip_reason === 'no_eligible_evaluator' && (
        <div>
          To score answers like this one, add an evaluator that is none of this turn&apos;s models.
        </div>
      )}
    </div>
  );
}

/** One evaluation attempt: overall score, and each evaluator's own criteria and reasons (per-judge breakdown,
 * matching the style of the benchmark-run drill-down's cross-model judge block). */
function EvaluationBlock({ evaluation, open }: { evaluation: AgentEvaluation; open?: boolean }) {
  if (evaluation.status === 'pending' || evaluation.status === 'running')
    return <div className="muted">Evaluation {evaluation.status}…</div>;
  if (evaluation.status === 'skipped') return <SkippedEvaluation evaluation={evaluation} />;

  const judgements = evaluation.detail.judgements ?? [];
  const ok = judgements.filter((j) => j.outcome === 'judged').length;
  return (
    <details open={open || evaluation.status === 'error'} className="small detail-section">
      <summary>
        Attempt {evaluation.attempt_no}:{' '}
        {evaluation.status === 'done' ? (
          <span className={`badge ${scoreBadge(evaluation.value)}`}>
            {fmtPct(evaluation.value)}
          </span>
        ) : (
          <span className="badge bad">all evaluators failed</span>
        )}
        {judgements.length > 1 ? ` · ${ok} of ${judgements.length} evaluators judged` : ''}
        {evaluation.detail.self_judged ? ' · self-judged' : ''}
        {evaluation.finished_at ? ` · ${fmtDate(evaluation.finished_at)}` : ''}
      </summary>
      <table className="detail-table" aria-label="By evaluator">
        <colgroup>
          <col />
          <col className="w-15" />
          <col className="w-15" />
          <col className="w-15" />
        </colgroup>
        <thead>
          <tr>
            <th>Evaluator</th>
            <th className="num">Score</th>
            <th>Outcome</th>
            <th className="num">Criteria</th>
          </tr>
        </thead>
        <tbody>
          {judgements.map((j: AgentJudgement) => (
            <JudgementRow key={j.judge_model} j={j} defaultOpen={!!open} />
          ))}
        </tbody>
      </table>
      {evaluation.reference_result && (
        <div className="small mt-sm">
          Reference correctness: <OutcomeBadge outcome={evaluation.reference_result.outcome} />
        </div>
      )}
    </details>
  );
}

/** The hand-off's own judgement (`handoff_v1`), shown beside what the destination reported - neither changes the
 * answer's score above. */
function HandoffEvaluation({ turn }: { turn: AgentTurnDetail }) {
  const evals = [...(turn.handoff_evaluations ?? [])].reverse();
  const outcomes = [
    ...new Set((turn.handoffs ?? []).flatMap((h) => (h.events ?? []).map((e) => e.type))),
  ];
  return (
    <section aria-label="Hand-off evaluation" className="mt-sm">
      <h3 className="mb-xs">Hand-off</h3>
      <div className="small mb-xs">
        Reported outcome:{' '}
        {outcomes.length ? (
          outcomes.map((o) => (
            <span key={o} className={`badge ml-sm ${o === 'info_requested' ? 'warn' : ''}`}>
              {o.replace('_', ' ')}
            </span>
          ))
        ) : (
          <span className="muted">none yet</span>
        )}
      </div>
      {evals.length === 0 && <div className="muted">Not evaluated yet.</div>}
      {evals.map((e, i) => (
        <EvaluationBlock key={e.id} evaluation={e} open={i === 0} />
      ))}
    </section>
  );
}

export default function AgentTurnDrilldown({
  agentId,
  turn,
}: {
  agentId: number;
  turn: AgentTurnDetail;
}) {
  const [evaluators, setEvaluators] = useState('');
  const evaluate = useEvaluateTurn(agentId);
  const evaluations = [...turn.evaluations].reverse(); // latest first

  return (
    <div>
      <div className="row mb-xs">
        {turn.author !== 'person' && (
          <OutcomeBadge outcome={turn.status === 'ok' ? 'pass' : turn.status} />
        )}
        <span className="small">
          <strong>Turn #{turn.id}</strong>
        </span>
        <span className="muted small">{fmtDate(turn.ended_at)}</span>
        <span className="spacer" />
        {turn.author !== 'person' && <span className="muted small">{fmtMs(turn.latency_ms)}</span>}
      </div>

      {turn.system_prompt && (
        <details className="small mb-xs">
          <summary>System prompt</summary>
          <pre className="output">{turn.system_prompt}</pre>
        </details>
      )}
      {turn.author === 'person' ? (
        <p className="small">
          <span className="badge info">person</span> Written by a person at{' '}
          <strong>{turn.governance_detail?.replied_by ?? 'a hand-off destination'}</strong> in reply
          to hand-off <code>{String(turn.governance_detail?.handoff_id ?? '')}</code>. A reply is
          not an agent answer, so it is never evaluated.
        </p>
      ) : (
        <div className="small">
          <strong>Input</strong>
          <pre className="output">{turn.input || '(empty)'}</pre>
        </div>
      )}
      <div className="small">
        <strong>{turn.author === 'person' ? 'Reply' : 'Output'}</strong>
        {turn.traffic === 'test' && <span className="badge info ml-sm">test traffic</span>}
        {turn.governance_revision != null && (
          <span className="badge ml-sm">governance revision {turn.governance_revision}</span>
        )}
        <pre className="output">
          {turn.output || (turn.status === 'error' ? '(no output)' : '(empty)')}
        </pre>
      </div>
      {(turn.handoffs_to_person ?? []).map((b) => (
        <div key={b.id} className="mb-xs">
          <HandoffBriefLine brief={b} agentId={agentId} />
        </div>
      ))}
      {/* add-external-agent-policy-specs: audit-only `output` policy findings */}
      <OutputFindings detail={turn.governance_detail} />
      {turn.error && <div className="field-error">Error: {turn.error}</div>}
      {turn.reference && (
        <div className="small">
          Reference: <code>{turn.reference}</code>
        </div>
      )}

      <TraceView key={turn.id} traceId={turn.trace_id} defaultOpen />
      {!turn.trace_id && turn.spans.length > 0 && (
        // A turn from before this capability existed: no trace_id, but its calls were still recorded
        // locally at the time (the retired `span` event type) - shown as a fallback, not lost.
        <details>
          <summary>Spans ({turn.spans.length}) · recorded before live tracing</summary>
          {turn.spans.map((s) => (
            <div key={s.id} className="small mb-sm">
              <div className="row">
                <span className="badge">{s.kind}</span>
                {s.model && <code>{s.model}</code>}
                {s.name && <code>{s.name}</code>}
                <span className="muted">{fmtMs(s.latency_ms)}</span>
              </div>
              {s.thinking && (
                <details>
                  <summary>Reasoning</summary>
                  <pre className="output">{s.thinking}</pre>
                </details>
              )}
              <pre className="output">{s.output || s.error || '(no output)'}</pre>
            </div>
          ))}
        </details>
      )}

      <HostedRunLink agentId={agentId} turnId={turn.id} />
      <ExternalRunLink agentId={agentId} turnId={turn.id} />

      {/* add-human-handoff-ledger: where the conversation went when it left the agent */}
      {(turn.handoffs ?? []).length > 0 && (
        <section aria-labelledby={`handoff-h-${turn.id}`}>
          <h2 className="eval-heading" id={`handoff-h-${turn.id}`}>
            Human hand-off
          </h2>
          {turn.handoffs!.map((h) => (
            <div key={h.id} className="stack mb-sm">
              <div className="row">
                <span className="badge">
                  {h.runtime === 'hosted' ? 'delivered by the platform' : 'reported by the agent'}
                </span>
                <span className="muted small">trigger: {h.trigger}</span>
                <span className="muted small">{fmtDate(h.created_at)}</span>
              </div>
              <HandoffDetail handoff={h} />
            </div>
          ))}
        </section>
      )}

      {/* a router's turn: the agent it routed to raised the hand-off - stored there, shown here too */}
      {(turn.routed_handoffs ?? []).length > 0 && (
        <section aria-labelledby={`routed-handoff-h-${turn.id}`}>
          <h2 className="eval-heading" id={`routed-handoff-h-${turn.id}`}>
            Human hand-off
          </h2>
          {turn.routed_handoffs!.map((h) => (
            <div key={h.id} className="stack mb-sm">
              <div className="row">
                <span className="badge">
                  raised by {h.raised_by.agent_name ?? `agent ${h.raised_by.agent_id}`}
                </span>
                {h.raised_by.turn_id !== null && (
                  <Link className="small" to={turnHref(h.raised_by.agent_id, h.raised_by.turn_id)}>
                    its turn #{h.raised_by.turn_id}
                  </Link>
                )}
                <span className="muted small">trigger: {h.trigger}</span>
                <span className="muted small">{fmtDate(h.created_at)}</span>
              </div>
              <p className="small muted">
                This agent routed the request; the agent it routed to handed the conversation to a
                person. The hand-off is evaluated on that agent&apos;s turn.
              </p>
              <HandoffDetail handoff={h} />
            </div>
          ))}
        </section>
      )}

      {/* add-human-handoff-ledger D10: a person's reply is not an agent answer - nothing to evaluate */}
      {turn.author !== 'person' && (
        <>
          <h2 className="eval-heading">Evaluation</h2>
          {/* a routed turn is judged twice, separately: the answer by live evaluation, the routing decision by the
          improvement loop - an evaluator excluded from one can still do the other */}
          {(turn.routing_check || (turn.handoffs ?? []).length > 0) && (
            <h3 className="mb-xs">Answer</h3>
          )}
          {evaluations.length === 0 && <div className="muted">Not evaluated yet.</div>}
          {evaluations.map((e, i) => (
            <EvaluationBlock key={e.id} evaluation={e} open={i === 0} />
          ))}

          {turn.status === 'ok' && (
            <div className="row mt-sm">
              <input
                aria-label="Evaluators for re-evaluation (comma-separated, optional)"
                placeholder="Evaluators (comma-separated; leave blank to reuse the agent's current ones)"
                value={evaluators}
                onChange={(e) => setEvaluators(e.target.value)}
                className="min-w-320"
              />
              <button
                type="button"
                onClick={() =>
                  evaluate.mutate({
                    turnId: turn.id,
                    evaluators: evaluators.trim()
                      ? evaluators
                          .split(',')
                          .map((s) => s.trim())
                          .filter(Boolean)
                      : undefined,
                  })
                }
                disabled={evaluate.isPending}
              >
                {evaluate.isPending ? 'Re-evaluating…' : 'Re-evaluate'}
              </button>
            </div>
          )}
        </>
      )}

      {(turn.handoffs ?? []).length > 0 && <HandoffEvaluation turn={turn} />}

      {turn.routing_check && <RoutingCheck check={turn.routing_check} />}
    </div>
  );
}
