import { useState } from 'react';
import { ApiError } from '../../api/client';
import { useHostedAgent, useInvoke, useRevision, type InvokeResult } from '../../api/harness';
import InstructionsFields from '../agents/InstructionsFields';
import { Banner, ErrorBox } from '../ui';

const STATUS_BADGE: Record<string, string> = {
  ok: 'good',
  error: 'bad',
  denied: 'bad',
  budget_exceeded: 'warn',
  timeout: 'warn',
};

/** Invoke a hosted agent from the UI - live (its active revision, recorded and evaluated like any turn) or test (its
 * staged revision on its candidate models, recorded only as a test run). Session continuity is kept until "New
 * session", so a chatbot's history carries across turns. "Try another system prompt or skills" replaces the chosen
 * revision's instructions for the run, which is then always test traffic (Runs only, never evaluated). */
export default function TestConsole({
  agentId,
  onOpenRun,
}: {
  agentId: number;
  onOpenRun?: (runId: string) => void;
}) {
  const { data: agent } = useHostedAgent(agentId);
  const invoke = useInvoke(agentId);
  const [input, setInput] = useState('');
  const [reference, setReference] = useState('');
  const [mode, setMode] = useState<'live' | 'test'>('live');
  const [sessionId, setSessionId] = useState<string | null>(null);
  const [history, setHistory] = useState<{ input: string; result: InvokeResult }[]>([]);
  const [override, setOverride] = useState(false);
  const [systemPrompt, setSystemPrompt] = useState('');
  const [skills, setSkills] = useState<string[]>([]);
  const revisionNumber =
    (mode === 'test' ? agent?.staged_revision?.number : agent?.active_revision?.number) ?? null;
  const { data: revision } = useRevision(agentId, revisionNumber);
  const instructions = (revision?.spec?.instructions ?? {}) as {
    system_prompt?: string | null;
    skills?: string[];
  };
  // start from the chosen revision's own instructions, so the override is an edit of them
  const startOverride = (on: boolean) => {
    setOverride(on);
    if (on) {
      setSystemPrompt(instructions.system_prompt ?? '');
      setSkills(instructions.skills ?? []);
    }
  };

  const send = (e: React.FormEvent) => {
    e.preventDefault();
    const text = input;
    invoke.mutate(
      {
        input: text,
        mode,
        session_id: sessionId ?? undefined,
        reference: reference || undefined,
        ...(override ? { system_prompt: systemPrompt, skills } : {}),
      },
      {
        onSuccess: (result) => {
          setSessionId(result.session_id);
          setHistory((h) => [...h, { input: text, result }]);
          setInput('');
        },
      },
    );
  };

  const resetSession = () => {
    setSessionId(null);
    setHistory([]);
  };

  const noStaged = mode === 'test' && agent && !agent.staged_revision;
  const rejected = invoke.error instanceof ApiError ? invoke.error : null;

  return (
    <div className="stack">
      <form className="card stack" onSubmit={send} aria-label="Test console">
        <div className="row">
          <fieldset className="row" aria-label="Mode">
            <label>
              <input
                type="radio"
                name="mode"
                checked={mode === 'live'}
                onChange={() => setMode('live')}
              />{' '}
              Live (active revision)
            </label>
            <label>
              <input
                type="radio"
                name="mode"
                checked={mode === 'test'}
                onChange={() => setMode('test')}
              />{' '}
              Test (staged revision)
            </label>
          </fieldset>
          <span className="spacer" />
          <span className="small muted">
            {sessionId ? `session ${sessionId.slice(0, 8)}` : 'new session'}
          </span>
          <button type="button" className="link" onClick={resetSession}>
            New session
          </button>
        </div>
        {noStaged && (
          <Banner kind="warn">
            This agent has no staged revision to test - stage one in the Harness tab.
          </Banner>
        )}
        <label className="check">
          <input
            type="checkbox"
            checked={override}
            disabled={!revision}
            onChange={(e) => startOverride(e.target.checked)}
          />
          <span>Try another system prompt or skills on revision {revisionNumber ?? '-'}</span>
        </label>
        {override && (
          <>
            <InstructionsFields
              idPrefix="console"
              systemPrompt={systemPrompt}
              onSystemPrompt={setSystemPrompt}
              skills={skills}
              onSkills={setSkills}
            />
            <p className="small muted mt-0">
              Runs as test traffic: recorded on the Runs tab only, never evaluated or counted in
              live statistics. To keep the change, save it as a new revision on the Harness tab.
            </p>
          </>
        )}
        <div className="field">
          <label htmlFor="console-input">Input</label>
          <textarea
            id="console-input"
            rows={3}
            value={input}
            onChange={(e) => setInput(e.target.value)}
          />
        </div>
        <div className="field">
          <label htmlFor="console-reference">Expected answer (optional)</label>
          <input
            id="console-reference"
            value={reference}
            onChange={(e) => setReference(e.target.value)}
          />
        </div>
        {rejected && (
          <ErrorBox error={rejected} title={`Not run (${rejected.code ?? rejected.status}).`} />
        )}
        <div className="row">
          <button type="submit" disabled={!input.trim() || invoke.isPending}>
            {invoke.isPending ? 'Running…' : 'Send'}
          </button>
        </div>
      </form>

      <ol className="stack list-reset" aria-label="Console turns">
        {history.map(({ input: q, result }) => (
          <li key={result.run_id} className="card">
            <div className="card-head">
              <span className={`badge ${STATUS_BADGE[result.status] ?? ''}`}>{result.status}</span>
              <span className="badge">{result.traffic}</span>
              <span className="small muted">revision {result.revision}</span>
              <span className="spacer" />
              {result.turn_id !== null && (
                <span className="small muted" aria-label="turn id">
                  turn #{result.turn_id}
                </span>
              )}
              {onOpenRun ? (
                <button type="button" className="link" onClick={() => onOpenRun(result.run_id)}>
                  run {result.run_id.slice(0, 8)}
                </button>
              ) : (
                <span className="small muted">run {result.run_id.slice(0, 8)}</span>
              )}
            </div>
            <p>
              <strong>You:</strong> {q}
            </p>
            {result.status === 'ok' ? (
              <pre className="output">{result.output}</pre>
            ) : (
              <Banner kind="error">{result.error}</Banner>
            )}
            <div className="small muted">
              {result.usage.llm_calls} model call(s), {result.usage.tool_calls} tool call(s),{' '}
              {result.usage.total_tokens} tokens
              {result.decisions.length ? `, ${result.decisions.length} policy decision(s)` : ''}
            </div>
          </li>
        ))}
      </ol>
    </div>
  );
}
