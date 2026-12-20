import { useParams, useSearchParams } from 'react-router-dom';
import { useAgent } from '../api/hooks';
import type { DeclaredModels } from '../api/types';
import AgentQualityPanel from '../components/agents/AgentQualityPanel';
import AgentSettingsPanel from '../components/agents/AgentSettingsPanel';
import AgentTurnsPanel from '../components/agents/AgentTurnsPanel';
import Breadcrumb from '../components/Breadcrumb';
import HarnessPanel from '../components/harness/HarnessPanel';
import RunLedger from '../components/harness/RunLedger';
import TestConsole from '../components/harness/TestConsole';
import ImprovementPanel from '../components/harness/Improvement';
import ExternalRunLedger from '../components/agents/ExternalRunLedger';
import ExternalTestConsole from '../components/agents/ExternalTestConsole';
import GovernanceSpecPanel from '../components/agents/GovernanceSpecPanel';
import SuiteBatchesPanel from '../components/harness/SuiteBatches';
import TieringPanel from '../components/harness/Tiering';
import RuntimeBadge from '../components/harness/RuntimeBadge';
import { Banner, ErrorBox, Spinner } from '../components/ui';

/** The model reference out of one declared_models entry, whichever shape it is (mirrors the backend's
 * `declared_model_ref` - `app/schemas.py`). */
function declaredModelRef(entry: DeclaredModels[string]): string {
  return typeof entry === 'string' ? entry : entry.model;
}

// add-external-agent-policy-specs: an external agent's governance is a versioned spec, shown on its Harness tab like a
// hosted agent's spec, and tried in the Test console against its live or staged revision. The Test console replaced
// the Playground tab: it spawns the agent's script (enabled under Settings) with an input, a system prompt and skills.
// Each turn's control-plane decisions are on its turn page (and a Test console run's on Runs), so there is no separate
// Governance tab.
const EXTERNAL_TABS = [
  'live',
  'conversations',
  'quality',
  'harness',
  'console',
  'runs',
  'settings',
] as const;
// add-config-first-agent-harness: a hosted agent has no script to spawn, so no Playground - it has the harness
// views instead (its spec and revisions, a test console, and its run ledger).
const HOSTED_TABS = [
  'live',
  'conversations',
  'quality',
  'harness',
  'console',
  'batches',
  'runs',
  'tiering',
  'improvement',
  'settings',
] as const;
// add-classifier-improvement-loop: the loop checks a catalog router's routing decisions, so only a router has it - an
// external router too, since it routes through the platform by the same catalog.
// Suite batches replay test suites through the router, one suite after another
const ROUTER_ONLY_TABS: readonly string[] = ['improvement', 'batches'];
type Tab = (typeof EXTERNAL_TABS)[number] | (typeof HOSTED_TABS)[number];
const TAB_LABEL: Record<Tab, string> = {
  live: 'Live',
  conversations: 'Conversations',
  quality: 'Quality',
  harness: 'Harness',
  console: 'Test console',
  batches: 'Suite batches',
  runs: 'Runs',
  tiering: 'Tiering',
  improvement: 'Improvement',
  settings: 'Settings',
};

export default function AgentPage() {
  const { id } = useParams();
  const agentId = Number(id);
  const { data: agent, isLoading, error } = useAgent(agentId);
  // the open tab (and, on Runs, the open run) live in the URL - `?tab=runs&run=<id>` - so a link from elsewhere,
  // such as a hand-off from another agent's run, opens exactly that run, and back/forward moves between tabs
  const [params, setParams] = useSearchParams();
  // `governance-spec` was the external Harness tab's earlier name: old links still open it
  const requested = params.get('tab');
  const tab = ((requested === 'governance-spec' ? 'harness' : requested) as Tab | null) ?? 'live';
  const runParam = params.get('run');
  // and on Live / Conversations, the open turn - `?tab=conversations&turn=<id>`, e.g. a hand-off's reply
  const turnParam = Number(params.get('turn')) || null;
  const setTab = (t: Tab) => setParams(t === 'live' ? {} : { tab: t });

  if (isLoading) return <Spinner label="Loading agent" />;
  if (error) return <ErrorBox error={error} title="Could not load this agent." />;
  if (!agent) return null;
  const hosted = agent.runtime === 'hosted';
  // an inactive (paused) agent runs nothing - no live conversation and no test - until it is activated in Settings
  const inactive = agent.status === 'paused';
  const TABS: readonly Tab[] = hosted
    ? HOSTED_TABS.filter((t) => agent.kind === 'router' || !ROUTER_ONLY_TABS.includes(t))
    : agent.kind === 'router'
      ? // an external router's Improvement follows Runs, as on a hosted router
        EXTERNAL_TABS.flatMap((t) => (t === 'runs' ? [t, 'improvement' as const] : [t]))
      : EXTERNAL_TABS;
  const current: Tab = TABS.includes(tab) ? tab : 'live';

  return (
    <>
      <Breadcrumb listLabel="Agents" listPath="/agents" current={agent.name} />
      <div className="page-head">
        <div className="grow">
          <h1>
            {agent.name} <span className="badge">{agent.kind}</span> <RuntimeBadge agent={agent} />{' '}
            <span
              className={`badge ${agent.liveness === 'live' ? 'good' : agent.liveness === 'offline' || inactive ? 'warn' : ''}`}
            >
              {inactive ? 'inactive' : agent.liveness}
            </span>
          </h1>
          <p className="muted">
            Declared models:{' '}
            {Object.entries(agent.declared_models)
              .map(([taskType, entry]) => {
                const model = declaredModelRef(entry);
                return taskType === 'default' ? model : `${taskType}: ${model}`;
              })
              .map((label, i) => (
                <code key={i} className="mr-sm">
                  {label}
                </code>
              ))}
          </p>
        </div>
      </div>

      <div className="tabs" role="tablist" aria-label="Agent views">
        {TABS.map((t) => (
          <button
            key={t}
            type="button"
            role="tab"
            id={`tab-${t}`}
            aria-selected={current === t}
            aria-controls={`panel-${t}`}
            className={current === t ? 'active' : ''}
            onClick={() => setTab(t)}
          >
            {TAB_LABEL[t]}
          </button>
        ))}
      </div>

      {TABS.map(
        (t) =>
          current === t && (
            <div key={t} role="tabpanel" id={`panel-${t}`} aria-labelledby={`tab-${t}`}>
              {t === 'live' && (
                <AgentTurnsPanel
                  key={turnParam ?? ''}
                  agentId={agent.id}
                  mode="live"
                  initialTurnId={turnParam}
                />
              )}
              {t === 'conversations' && (
                <AgentTurnsPanel
                  key={turnParam ?? ''}
                  agentId={agent.id}
                  mode="conversations"
                  initialTurnId={turnParam}
                />
              )}
              {t === 'quality' && <AgentQualityPanel agentId={agent.id} hosted={hosted} />}
              {t === 'harness' &&
                (hosted ? (
                  <HarnessPanel agentId={agent.id} />
                ) : (
                  <GovernanceSpecPanel agent={agent} />
                ))}
              {t === 'console' &&
                (inactive ? (
                  <Banner kind="warn">
                    This agent is inactive: no live conversation or test can run until it is
                    activated again, under <a href={`/agents/${agent.id}?tab=settings`}>Settings</a>
                    .
                  </Banner>
                ) : hosted ? (
                  <TestConsole agentId={agent.id} />
                ) : (
                  <ExternalTestConsole agent={agent} />
                ))}
              {t === 'batches' && <SuiteBatchesPanel agentId={agent.id} />}
              {t === 'runs' &&
                (hosted ? (
                  <RunLedger key={runParam ?? ''} agentId={agent.id} initialRunId={runParam} />
                ) : (
                  // add-external-test-run-ledger: an external agent's Test console runs
                  <ExternalRunLedger
                    key={runParam ?? ''}
                    agentId={agent.id}
                    initialRunId={runParam}
                  />
                ))}
              {t === 'tiering' && <TieringPanel agentId={agent.id} />}
              {t === 'improvement' && <ImprovementPanel agentId={agent.id} />}
              {t === 'settings' && <AgentSettingsPanel agent={agent} />}
            </div>
          ),
      )}
    </>
  );
}
