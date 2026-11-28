import { useState } from 'react';
import { ApiError } from '../../api/client';
import { useHostedAgent, useInvoke, type InvokeResult } from '../../api/harness';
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
 * session", so a chatbot's history carries across turns. */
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

  const send = (e: React.FormEvent) => {
    e.preventDefault();
    const text = input;
    invoke.mutate(
      { input: text, mode, session_id: sessionId ?? undefined, reference: reference || undefined },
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
