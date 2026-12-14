import { useState } from 'react';
import { useParams } from 'react-router-dom';
import { useAgent } from '../api/hooks';
import type { DeclaredModels } from '../api/types';
import AgentQualityPanel from '../components/agents/AgentQualityPanel';
import AgentSettingsPanel from '../components/agents/AgentSettingsPanel';
import GovernancePanel from '../components/agents/GovernancePanel';
import AgentTurnsPanel from '../components/agents/AgentTurnsPanel';
import PlaygroundPanel from '../components/agents/PlaygroundPanel';
import Breadcrumb from '../components/Breadcrumb';
import HarnessPanel from '../components/harness/HarnessPanel';
import RunLedger from '../components/harness/RunLedger';
import TestConsole from '../components/harness/TestConsole';
import ImprovementPanel from '../components/harness/Improvement';
import TieringPanel from '../components/harness/Tiering';
import RuntimeBadge from '../components/harness/RuntimeBadge';
import { ErrorBox, Spinner } from '../components/ui';

/** The model reference out of one declared_models entry, whichever shape it is (mirrors the backend's
 * `declared_model_ref` - `app/schemas.py`). */
function declaredModelRef(entry: DeclaredModels[string]): string {
  return typeof entry === 'string' ? entry : entry.model;
}

const EXTERNAL_TABS = [
  'live',
  'conversations',
  'quality',
  'playground',
  'governance',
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
  'runs',
  'tiering',
  'improvement',
  'settings',
] as const;
// add-classifier-improvement-loop: the loop checks a catalog router's routing decisions, so only a hosted router has it
const ROUTER_ONLY_TABS: readonly string[] = ['improvement'];
type Tab = (typeof EXTERNAL_TABS)[number] | (typeof HOSTED_TABS)[number];
const TAB_LABEL: Record<Tab, string> = {
  live: 'Live',
  conversations: 'Conversations',
  quality: 'Quality',
  playground: 'Playground',
  harness: 'Harness',
  console: 'Test console',
  runs: 'Runs',
  tiering: 'Tiering',
  improvement: 'Improvement',
  governance: 'Governance',
  settings: 'Settings',
};

export default function AgentPage() {
  const { id } = useParams();
  const agentId = Number(id);
  const { data: agent, isLoading, error } = useAgent(agentId);
  const [tab, setTab] = useState<Tab>('live');

  if (isLoading) return <Spinner label="Loading agent" />;
  if (error) return <ErrorBox error={error} title="Could not load this agent." />;
  if (!agent) return null;
  const hosted = agent.runtime === 'hosted';
  const TABS: readonly Tab[] = hosted
    ? HOSTED_TABS.filter((t) => agent.kind === 'router' || !ROUTER_ONLY_TABS.includes(t))
    : EXTERNAL_TABS;

  return (
    <>
      <Breadcrumb listLabel="Agents" listPath="/agents" current={agent.name} />
      <div className="page-head">
        <div className="grow">
          <h1>
            {agent.name} <span className="badge">{agent.kind}</span> <RuntimeBadge agent={agent} />{' '}
            <span
              className={`badge ${agent.liveness === 'live' ? 'good' : agent.liveness === 'offline' ? 'warn' : ''}`}
            >
              {agent.liveness}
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
            aria-selected={tab === t}
            aria-controls={`panel-${t}`}
            className={tab === t ? 'active' : ''}
            onClick={() => setTab(t)}
          >
            {TAB_LABEL[t]}
          </button>
        ))}
      </div>

      {TABS.map(
        (t) =>
          tab === t && (
            <div key={t} role="tabpanel" id={`panel-${t}`} aria-labelledby={`tab-${t}`}>
              {t === 'live' && <AgentTurnsPanel agentId={agent.id} mode="live" />}
              {t === 'conversations' && <AgentTurnsPanel agentId={agent.id} mode="conversations" />}
              {t === 'quality' && <AgentQualityPanel agentId={agent.id} hosted={hosted} />}
              {t === 'playground' && <PlaygroundPanel agent={agent} />}
              {t === 'harness' && <HarnessPanel agentId={agent.id} />}
              {t === 'console' && <TestConsole agentId={agent.id} />}
              {t === 'runs' && <RunLedger agentId={agent.id} />}
              {t === 'tiering' && <TieringPanel agentId={agent.id} />}
              {t === 'improvement' && <ImprovementPanel agentId={agent.id} />}
              {t === 'governance' && <GovernancePanel agent={agent} />}
              {t === 'settings' && <AgentSettingsPanel agent={agent} />}
            </div>
          ),
      )}
    </>
  );
}
