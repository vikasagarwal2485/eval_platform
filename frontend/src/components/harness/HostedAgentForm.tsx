import { useState, type ChangeEvent } from 'react';
import { Link } from 'react-router-dom';
import { ApiError } from '../../api/client';
import {
  specIssues,
  useRegisterHosted,
  useValidateSpec,
  type RegisterHostedResult,
  type SpecIssue,
} from '../../api/harness';
import { Banner, ErrorBox } from '../ui';

/** Every validation issue, each with the path it applies to - a spec is fixed in one pass, not one error at a time. */
export function SpecIssueList({ issues }: { issues: SpecIssue[] }) {
  if (!issues.length) return null;
  return (
    <Banner kind="error">
      <strong>
        The spec has {issues.length === 1 ? '1 problem' : `${issues.length} problems`}:
      </strong>
      <ul className="list-tight" aria-label="Spec problems">
        {issues.map((i, n) => (
          <li key={n}>
            <code>{i.path || '(document)'}</code> {i.message}{' '}
            <span className="muted small">[{i.rule}]</span>
          </li>
        ))}
      </ul>
    </Banner>
  );
}

/** Register a hosted agent from a `harness/v1` spec, pasted or uploaded as YAML/JSON (add-config-first-agent-harness).
 * Validation happens server-side, against the same models and platform state registration uses. */
export default function HostedAgentForm() {
  const [open, setOpen] = useState(false);
  const [text, setText] = useState('');
  const [issues, setIssues] = useState<SpecIssue[]>([]);
  const [created, setCreated] = useState<RegisterHostedResult | null>(null);
  const validate = useValidateSpec();
  const register = useRegisterHosted();

  const onFile = async (e: ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (file) setText(await file.text());
  };

  const runValidate = () => {
    setIssues([]);
    validate.mutate(text, { onSuccess: (r) => setIssues(r.errors) });
  };

  const submit = (e: React.FormEvent) => {
    e.preventDefault();
    setIssues([]);
    register.mutate(text, {
      onSuccess: (r) => {
        setCreated(r);
        setText('');
        setOpen(false);
      },
      onError: (err) => {
        if (err instanceof ApiError) setIssues(specIssues(err.detail));
      },
    });
  };

  if (!open)
    return (
      <div className="stack">
        {created && (
          <Banner kind="info">
            Registered <Link to={`/agents/${created.id}`}>{created.name}</Link> (hosted,{' '}
            {created.active_revision
              ? `revision ${created.active_revision.number} active`
              : 'gate pending'}
            ). Its ingest token is shown once: <code>{created.token}</code> - a hosted agent does
            not need it to run.
            {created.gateway_key_mint?.status !== 'ok' && (
              <div className="small">
                Gateway key: {created.gateway_key_mint?.status}
                {created.gateway_key_mint?.detail ? ` - ${created.gateway_key_mint.detail}` : ''}
              </div>
            )}
          </Banner>
        )}
        <button type="button" className="secondary" onClick={() => setOpen(true)}>
          Register a hosted agent from a spec
        </button>
      </div>
    );

  const apiError =
    register.error instanceof ApiError && specIssues(register.error.detail).length
      ? null
      : register.error;
  return (
    <form className="card stack" onSubmit={submit} aria-label="Register a hosted agent">
      <h2>Register a hosted agent</h2>
      <p className="muted small">
        Paste or upload a <code>harness/v1</code> spec (YAML or JSON). The platform runs it: every
        model call goes through the gateway, with the spec&apos;s policies, budgets and connectors
        enforced.
      </p>
      <div className="field">
        <label htmlFor="spec-file">Upload a spec file</label>
        <input id="spec-file" type="file" accept=".yaml,.yml,.json" onChange={onFile} />
      </div>
      <div className="field">
        <label htmlFor="spec-text">Spec</label>
        <textarea
          id="spec-text"
          rows={16}
          className="mono"
          value={text}
          onChange={(e) => setText(e.target.value)}
          placeholder={
            'apiVersion: harness/v1\nkind: AgentSpec\nname: my-agent\nprofile: chatbot\n...'
          }
        />
      </div>
      <SpecIssueList issues={issues} />
      {validate.data?.ok && !issues.length && (
        <Banner kind="info">
          The spec is valid (hash {validate.data.spec_hash?.slice(0, 12)}).
        </Banner>
      )}
      {apiError && <ErrorBox error={apiError} />}
      <div className="row">
        <button
          type="button"
          className="secondary"
          onClick={runValidate}
          disabled={!text.trim() || validate.isPending}
        >
          Validate
        </button>
        <button type="submit" disabled={!text.trim() || register.isPending}>
          {register.isPending ? 'Registering…' : 'Register'}
        </button>
        <button type="button" className="link" onClick={() => setOpen(false)}>
          Cancel
        </button>
      </div>
    </form>
  );
}
