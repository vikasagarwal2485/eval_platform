import { useState } from 'react';
import { Link } from 'react-router-dom';
import { ApiError } from '../api/client';
import {
  useAudit,
  useCompliance,
  useConnectorAction,
  useConnectors,
  useConnectorTools,
  useHandoffDestinations,
  useOrgPolicy,
  useRotateDestinationToken,
  useSaveConnector,
  useSaveOrgPolicy,
  type Connector,
  type ConnectorIn,
} from '../api/harness';
import { fmtDate } from '../lib/format';
import { Banner, Empty, ErrorBox, Spinner } from '../components/ui';
import { CatalogSection } from '../components/harness/Catalog';

const SECTIONS = ['connectors', 'catalog', 'org', 'audit'] as const;
type Section = (typeof SECTIONS)[number];
const SECTION_LABEL: Record<Section, string> = {
  connectors: 'Connectors',
  catalog: 'Task catalog',
  org: 'Org baseline',
  audit: 'Audit log',
};

// ------------------------------------------------------------------ connectors
function ConnectorTools({ name }: { name: string }) {
  const { data, isLoading, error } = useConnectorTools(name);
  if (isLoading) return <Spinner label="Asking the connector for its tools" />;
  if (error) return <ErrorBox error={error} />;
  return (
    <ul className="list-tight" aria-label={`Tools of ${name}`}>
      {data?.tools.map((t) => (
        <li key={t.name}>
          <code>{t.name}</code>{' '}
          <span className={`badge ${t.allowed ? 'good' : ''}`}>
            {t.allowed ? 'allowed' : 'not allowed'}
          </span>{' '}
          <span className="muted small">{t.description.split('\n')[0]}</span>
        </li>
      ))}
    </ul>
  );
}

function splitList(v: string): string[] {
  return v
    .split(/[\s,]+/)
    .map((s) => s.trim())
    .filter(Boolean);
}

function ConnectorForm({ existing, onDone }: { existing?: Connector; onDone: () => void }) {
  const [name, setName] = useState(existing?.name ?? '');
  const [transport, setTransport] = useState<ConnectorIn['transport']>(
    existing?.transport ?? 'mcp_stdio',
  );
  const [interpreter, setInterpreter] = useState(existing?.stdio?.interpreter ?? 'agents_venv');
  const [command, setCommand] = useState(existing?.stdio?.command ?? '');
  const [args, setArgs] = useState((existing?.stdio?.args ?? []).join(' '));
  const [cwd, setCwd] = useState(existing?.stdio?.cwd ?? '.');
  const [url, setUrl] = useState(existing?.http?.url ?? '');
  const [tools, setTools] = useState((existing?.tools ?? []).join(', '));
  const [creds, setCreds] = useState(
    Object.entries(existing?.credential_env ?? {})
      .map(([k, v]) => `${k}=${v}`)
      .join('\n'),
  );
  const [timeout, setTimeout_] = useState(String(existing?.timeout_s ?? 30));
  const save = useSaveConnector();

  const submit = (e: React.FormEvent) => {
    e.preventDefault();
    const credential_env = Object.fromEntries(
      creds
        .split('\n')
        .map((l) => l.trim())
        .filter(Boolean)
        .map((l) => [l.slice(0, l.indexOf('=')).trim(), l.slice(l.indexOf('=') + 1).trim()]),
    );
    const body: ConnectorIn = {
      name,
      transport,
      tools: splitList(tools),
      credential_env,
      timeout_s: Number(timeout),
      enabled: existing?.enabled ?? true,
      ...(transport === 'mcp_stdio'
        ? {
            stdio: {
              interpreter: interpreter || null,
              command: command || null,
              args: args.split(' ').filter(Boolean),
              cwd,
            },
          }
        : { http: { url } }),
    };
    save.mutate({ body, existing: !!existing }, { onSuccess: onDone });
  };

  return (
    <form
      className="card stack"
      onSubmit={submit}
      aria-label={existing ? `Edit ${existing.name}` : 'New connector'}
    >
      <div className="field">
        <label htmlFor="c-name">Name</label>
        <input
          id="c-name"
          required
          value={name}
          disabled={!!existing}
          onChange={(e) => setName(e.target.value)}
        />
      </div>
      <div className="field">
        <label htmlFor="c-transport">Transport</label>
        <select
          id="c-transport"
          value={transport}
          onChange={(e) => setTransport(e.target.value as ConnectorIn['transport'])}
        >
          <option value="mcp_stdio">MCP over stdio (a local process)</option>
          <option value="mcp_http">MCP over HTTP</option>
        </select>
      </div>
      {transport === 'mcp_stdio' ? (
        <>
          <div className="field">
            <label htmlFor="c-interp">Interpreter</label>
            <select
              id="c-interp"
              value={interpreter ?? ''}
              onChange={(e) => setInterpreter(e.target.value)}
            >
              <option value="agents_venv">Agents venv</option>
              <option value="backend">Backend</option>
              <option value="">None (use the command)</option>
            </select>
          </div>
          <div className="field">
            <label htmlFor="c-command">Command</label>
            <input
              id="c-command"
              value={command ?? ''}
              onChange={(e) => setCommand(e.target.value)}
            />
          </div>
          <div className="field">
            <label htmlFor="c-args">Arguments</label>
            <input
              id="c-args"
              value={args}
              onChange={(e) => setArgs(e.target.value)}
              placeholder="-m harness.connectors.kb_search.server"
            />
          </div>
          <div className="field">
            <label htmlFor="c-cwd">Working directory (relative to the repository root)</label>
            <input id="c-cwd" value={cwd} onChange={(e) => setCwd(e.target.value)} />
          </div>
        </>
      ) : (
        <div className="field">
          <label htmlFor="c-url">URL</label>
          <input id="c-url" value={url} onChange={(e) => setUrl(e.target.value)} />
        </div>
      )}
      <div className="field">
        <label htmlFor="c-tools">Allowed tools</label>
        <input id="c-tools" required value={tools} onChange={(e) => setTools(e.target.value)} />
      </div>
      <div className="field">
        <label htmlFor="c-creds">
          Credentials (one NAME=${'{'}ENV_VAR{'}'} per line - references only, never values)
        </label>
        <textarea
          id="c-creds"
          rows={2}
          className="mono"
          value={creds}
          onChange={(e) => setCreds(e.target.value)}
        />
      </div>
      <div className="field">
        <label htmlFor="c-timeout">Timeout (s)</label>
        <input
          id="c-timeout"
          type="number"
          min={1}
          value={timeout}
          onChange={(e) => setTimeout_(e.target.value)}
        />
      </div>
      {save.error && <ErrorBox error={save.error} />}
      <div className="row">
        <button type="submit" disabled={save.isPending}>
          Save
        </button>
        <button type="button" className="link" onClick={onDone}>
          Cancel
        </button>
      </div>
    </form>
  );
}

function ConnectorsSection() {
  const { data, isLoading, error } = useConnectors();
  const act = useConnectorAction();
  const [editing, setEditing] = useState<Connector | 'new' | null>(null);
  const [toolsOf, setToolsOf] = useState<string | null>(null);
  return (
    <div className="stack">
      <p className="muted">
        MCP tool servers hosted agents may call. The runtime makes every call itself: the spec must
        name the tool, the tool must be on this allowlist, and the org baseline must allow the
        connector.
      </p>
      {isLoading && <Spinner label="Loading connectors" />}
      {!!error && <ErrorBox error={error} />}
      {act.error && <ErrorBox error={act.error} title="That action failed." />}
      {data && data.length === 0 && <Empty title="No connectors registered" />}
      {data?.map((c) => (
        <div key={c.name} className="card">
          <div className="card-head">
            <h2>{c.name}</h2>
            <span className="badge">{c.transport}</span>
            <span className={`badge ${c.enabled ? 'good' : 'warn'}`}>
              {c.enabled ? 'enabled' : 'disabled'}
            </span>
            <span className="spacer" />
            <button
              type="button"
              className="link"
              onClick={() => setToolsOf(toolsOf === c.name ? null : c.name)}
            >
              {toolsOf === c.name ? 'Hide tools' : 'List tools'}
            </button>
            <button type="button" className="link" onClick={() => setEditing(c)}>
              Edit
            </button>
            <button
              type="button"
              className="link"
              onClick={() => act.mutate({ name: c.name, op: c.enabled ? 'disable' : 'enable' })}
            >
              {c.enabled ? 'Disable' : 'Enable'}
            </button>
            <button
              type="button"
              className="link"
              onClick={() => act.mutate({ name: c.name, op: 'delete' })}
            >
              Delete
            </button>
          </div>
          <div className="small muted">
            allowlist: {c.tools.join(', ')} · timeout {c.timeout_s}s
            {Object.keys(c.credential_env).length
              ? ` · credentials: ${Object.values(c.credential_env).join(', ')}`
              : ''}
          </div>
          {toolsOf === c.name && <ConnectorTools name={c.name} />}
          {editing !== 'new' && editing?.name === c.name && (
            <ConnectorForm existing={c} onDone={() => setEditing(null)} />
          )}
        </div>
      ))}
      {editing === 'new' ? (
        <ConnectorForm onDone={() => setEditing(null)} />
      ) : (
        <button type="button" className="secondary" onClick={() => setEditing('new')}>
          Register a connector
        </button>
      )}
    </div>
  );
}

// ------------------------------------------------------------------ org baseline
function OrgSection() {
  const { data, isLoading, error } = useOrgPolicy();
  const { data: compliance } = useCompliance();
  const save = useSaveOrgPolicy();
  const [draft, setDraft] = useState<string | null>(null);
  const text = draft ?? data?.policy_yaml ?? '';
  const errors =
    save.error instanceof ApiError
      ? ((save.error.detail as { errors?: { path: string; message: string }[] })?.errors ?? [])
      : [];
  return (
    <div className="stack">
      {isLoading && <Spinner label="Loading the org baseline" />}
      {!!error && <ErrorBox error={error} />}
      {data && (
        <form
          className="card stack"
          aria-label="Org baseline"
          onSubmit={(e) => {
            e.preventDefault();
            save.mutate(text, { onSuccess: () => setDraft(null) });
          }}
        >
          <div className="card-head">
            <h2>Org baseline</h2>
            <span className="badge">version {data.version}</span>
            <span className="small muted">
              updated {fmtDate(data.updated_at)} by {data.updated_by}
            </span>
          </div>
          <p className="muted small">
            Applies to every hosted agent: org policies run before each agent&apos;s own, required
            policies must be kept, and budgets never exceed the caps. Saving is versioned and
            audited.
          </p>
          <textarea
            aria-label="Org baseline YAML"
            rows={20}
            className="mono"
            value={text}
            onChange={(e) => setDraft(e.target.value)}
          />
          {errors.length > 0 && (
            <Banner kind="error">
              <ul className="list-tight">
                {errors.map((e, i) => (
                  <li key={i}>
                    <code>{e.path}</code> {e.message}
                  </li>
                ))}
              </ul>
            </Banner>
          )}
          {save.error && !errors.length && <ErrorBox error={save.error} />}
          <div className="row">
            <button type="submit" disabled={save.isPending || draft === null}>
              Save new version
            </button>
          </div>
        </form>
      )}
      {data && <DestinationsSection />}
      {compliance && (
        <section className="card" aria-label="Compliance report">
          <h2>Compliance</h2>
          {compliance.out_of_compliance.length === 0 ? (
            <p className="muted">
              Every active and staged revision complies with version {compliance.version}.
            </p>
          ) : (
            <ul className="list-tight">
              {compliance.out_of_compliance.map((r) => (
                <li key={`${r.agent_id}-${r.revision}`}>
                  <Link to={`/agents/${r.agent_id}`}>{r.agent}</Link> revision {r.revision} (
                  {r.status}): {r.issues.map((i) => `${i.path}: ${i.message}`).join('; ')}
                </li>
              ))}
            </ul>
          )}
          {compliance.orphaned_candidate_groups &&
            compliance.orphaned_candidate_groups.length > 0 && (
              <Banner kind="warn">
                Orphaned candidate gateway groups: {compliance.orphaned_candidate_groups.join(', ')}
              </Banner>
            )}
        </section>
      )}
    </div>
  );
}

// ------------------------------------------------------------------ add-human-handoff-ledger: destinations
function DestinationsSection() {
  const { data, error } = useHandoffDestinations();
  const rotate = useRotateDestinationToken();
  const [issued, setIssued] = useState<{ destination: string; token: string } | null>(null);
  return (
    <section className="card stack" aria-label="Human hand-off destinations">
      <h2>Human hand-off destinations</h2>
      <p className="muted small">
        Where an agent may hand a conversation to a person, declared under{' '}
        <code>human_handoff.destinations</code> in the baseline above. Each destination reports what
        happened to a hand-off (picked up, resolved, shared onward) with its own token.
      </p>
      {!!error && <ErrorBox error={error} />}
      {data && data.length === 0 && <Empty title="No destinations declared" />}
      {issued && (
        <Banner kind="warn">
          <p>
            New reporting token for <strong>{issued.destination}</strong>. Copy it now: it is not
            shown again, and the previous token has stopped working.
          </p>
          <code className="mono" aria-label="New destination token">
            {issued.token}
          </code>
          <div className="row">
            <button type="button" className="secondary" onClick={() => setIssued(null)}>
              Done
            </button>
          </div>
        </Banner>
      )}
      {rotate.error && <ErrorBox error={rotate.error} />}
      {data && data.length > 0 && (
        <div className="table-wrap">
          <table aria-label="Hand-off destinations">
            <thead>
              <tr>
                <th scope="col">Destination</th>
                <th scope="col">Channel</th>
                <th scope="col">Max classification</th>
                <th scope="col">May receive unredacted</th>
                <th scope="col">Delivered by</th>
                <th scope="col">Reporting token</th>
                <th scope="col">
                  <span className="sr-only">Actions</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {data.map((d) => (
                <tr key={d.id}>
                  <td>
                    <code>{d.id}</code>
                    {d.description && <div className="small muted">{d.description}</div>}
                  </td>
                  <td>{d.channel}</td>
                  <td>{d.max_classification}</td>
                  <td>
                    {d.unredacted.length ? (
                      d.unredacted.join(', ')
                    ) : (
                      <span className="muted">nothing</span>
                    )}
                  </td>
                  <td>
                    {d.delivery === 'agent' ? (
                      'the agent'
                    ) : (
                      <>
                        the platform, <code>{d.delivery}</code>
                      </>
                    )}
                  </td>
                  <td className="small">
                    {d.token ? (
                      <>
                        <code>{d.token.token_prefix}…</code> rotated {fmtDate(d.token.rotated_at)}
                      </>
                    ) : (
                      <span className="muted">none issued</span>
                    )}
                  </td>
                  <td>
                    <button
                      type="button"
                      className="secondary"
                      disabled={rotate.isPending}
                      onClick={() =>
                        rotate.mutate(d.id, {
                          onSuccess: (r) =>
                            setIssued({ destination: r.destination, token: r.token }),
                        })
                      }
                    >
                      {d.token ? 'Rotate token' : 'Issue token'}
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}

// ------------------------------------------------------------------ audit
function AuditSection() {
  const [targetType, setTargetType] = useState('');
  const { data, isLoading, error } = useAudit(targetType);
  return (
    <div className="stack">
      <div className="row">
        <label htmlFor="audit-type">Target</label>
        <select id="audit-type" value={targetType} onChange={(e) => setTargetType(e.target.value)}>
          <option value="">All</option>
          <option value="agent">Agents and revisions</option>
          <option value="action:agent.governance">Agent governance</option>
          <option value="connector">Connectors</option>
          <option value="catalog">Task catalog</option>
          <option value="org_policy">Org baseline</option>
          <option value="handoff_destination">Hand-off destinations</option>
        </select>
      </div>
      {isLoading && <Spinner label="Loading the audit log" />}
      {!!error && <ErrorBox error={error} />}
      {data && data.length === 0 && <Empty title="No audit events" />}
      {data && data.length > 0 && (
        <div className="table-wrap">
          <table aria-label="Audit events">
            <thead>
              <tr>
                <th scope="col">When</th>
                <th scope="col">Actor</th>
                <th scope="col">Action</th>
                <th scope="col">Target</th>
                <th scope="col">Details</th>
              </tr>
            </thead>
            <tbody>
              {data.map((e) => (
                <tr key={e.id}>
                  <td className="small">{fmtDate(e.ts)}</td>
                  <td>{e.actor}</td>
                  <td>
                    <code>{e.action}</code>
                  </td>
                  <td>
                    {e.target_type} {e.target_id}
                  </td>
                  <td className="small mono">{JSON.stringify(e.details)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

/** Platform-wide harness settings (add-config-first-agent-harness): connectors, the org baseline and its compliance
 * report, and the append-only audit log. Per-agent harness views live on each hosted agent's page. */
export default function HarnessPage() {
  const [section, setSection] = useState<Section>('connectors');
  return (
    <>
      <div className="page-head">
        <div className="grow">
          <h1>Harness</h1>
          <p className="muted">
            Governance for hosted agents: tool connectors, the shared task catalog, the org baseline
            policy, and the audit log.
          </p>
        </div>
      </div>
      <div className="tabs" role="tablist" aria-label="Harness settings">
        {SECTIONS.map((s) => (
          <button
            key={s}
            type="button"
            role="tab"
            id={`harness-tab-${s}`}
            aria-selected={section === s}
            aria-controls={`harness-panel-${s}`}
            className={section === s ? 'active' : ''}
            onClick={() => setSection(s)}
          >
            {SECTION_LABEL[s]}
          </button>
        ))}
      </div>
      <div
        role="tabpanel"
        id={`harness-panel-${section}`}
        aria-labelledby={`harness-tab-${section}`}
      >
        {section === 'connectors' && <ConnectorsSection />}
        {section === 'catalog' && <CatalogSection />}
        {section === 'org' && <OrgSection />}
        {section === 'audit' && <AuditSection />}
      </div>
    </>
  );
}
