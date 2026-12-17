import { useState } from 'react';
import { useTestRun, useTurnDecisions } from '../../api/harness';
import { useAgentTurn } from '../../api/hooks';
import type { Agent } from '../../api/types';
import { Banner, ErrorBox, Spinner } from '../ui';
import InstructionsFields from './InstructionsFields';
import TestTurnCard from './TestTurnCard';

function TestTurn({ agentId, turnId }: { agentId: number; turnId: number }) {
  const { data: turn, isLoading } = useAgentTurn(agentId, turnId);
  const { data: decisions } = useTurnDecisions(agentId, turn?.external_id ?? null);
  if (isLoading || !turn) return <Spinner label="Loading the test turn" />;
  return <TestTurnCard turn={turn} decisions={decisions ?? []} />;
}

/** add-external-agent-policy-specs: the Test console of an external agent - spawns its real script with an input,
 * against its live (active) or staged governance revision, under a grant the platform issues for that run. The turn
 * is test traffic: never evaluated, labelled or counted in live statistics. */
export default function ExternalTestConsole({ agent }: { agent: Agent }) {
  const [input, setInput] = useState('');
  const [systemPrompt, setSystemPrompt] = useState('');
  const [skills, setSkills] = useState<string[]>([]);
  const staged = agent.governance_revisions?.staged ?? null;
  const [revision, setRevision] = useState<'live' | 'staged'>(staged ? 'staged' : 'live');
  const run = useTestRun(agent.id);

  if (!agent.playground_eligible)
    return (
      <Banner kind="info">
        The Test console runs this agent&apos;s real script. Enable its Playground first, under{' '}
        <a href={`/agents/${agent.id}?tab=settings`}>Settings</a>.
      </Banner>
    );
  return (
    <div className="stack">
      <form
        className="card stack"
        aria-label="Test console"
        onSubmit={(e) => {
          e.preventDefault();
          run.mutate({
            input,
            revision,
            ...(systemPrompt.trim() ? { system_prompt: systemPrompt.trim() } : {}),
            ...(skills.length ? { skills } : {}),
          });
        }}
      >
        <h2>Test console</h2>
        <p className="small muted mt-0">
          Runs the agent&apos;s script once under a short-lived grant the platform issues for this
          run. <strong>Live</strong> with no system prompt or skills is an ordinary live turn: it
          shows in the Live feed and is evaluated. <strong>Staged</strong>, or any system prompt or
          skills, is test traffic: only that grant makes the control plane decide under the staged
          revision, and the turn is never evaluated. Every run is kept on the Runs tab.
        </p>
        <fieldset className="fieldset-plain row">
          <legend>Revision</legend>
          <label className="check">
            <input
              type="radio"
              name="test-revision"
              checked={revision === 'live'}
              onChange={() => setRevision('live')}
            />{' '}
            Live (revision {agent.governance_revisions?.active ?? '-'})
          </label>
          <label className="check">
            <input
              type="radio"
              name="test-revision"
              disabled={!staged}
              checked={revision === 'staged'}
              onChange={() => setRevision('staged')}
            />{' '}
            Staged {staged ? `(revision ${staged})` : '(none staged)'}
          </label>
        </fieldset>
        <InstructionsFields
          idPrefix="test"
          systemPrompt={systemPrompt}
          onSystemPrompt={setSystemPrompt}
          skills={skills}
          onSkills={setSkills}
          promptPlaceholder="Overrides the script's own default prompt…"
        />
        <div className="field">
          <label htmlFor="test-input">Input</label>
          <textarea
            id="test-input"
            rows={4}
            value={input}
            onChange={(e) => setInput(e.target.value)}
            required
          />
        </div>
        {run.error && <ErrorBox error={run.error} title="The test run failed." />}
        <div className="row">
          <button type="submit" disabled={run.isPending || !input.trim()}>
            {run.isPending ? 'Running…' : 'Run'}
          </button>
        </div>
      </form>
      {run.data && (
        <>
          <Banner kind={run.data.status === 'ok' ? 'info' : 'warn'}>
            Process {run.data.status} under the {run.data.revision} revision (
            {run.data.governance_revision ?? '-'}) as {run.data.traffic ?? 'test'} traffic
            {run.data.turn_ids.length === 0 ? ' - it reported no turn.' : '.'}{' '}
            {run.data.run_id && (
              <a href={`/agents/${agent.id}?tab=runs&run=${run.data.run_id}`}>Open this run</a>
            )}
          </Banner>
          {run.data.stderr && <pre className="output">{run.data.stderr}</pre>}
          {run.data.turn_ids.map((id) => (
            <TestTurn key={id} agentId={agent.id} turnId={id} />
          ))}
        </>
      )}
    </div>
  );
}
