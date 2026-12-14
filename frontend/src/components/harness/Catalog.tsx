import { useState } from 'react';
import { ApiError } from '../../api/client';
import {
  useAudit,
  routingExportUrl,
  useCatalog,
  useCatalogVersions,
  useRoutingAgreement,
  useSaveCatalog,
  useValidateCatalog,
  type CatalogImpactEntry,
  type NormalisedSignal,
  type Producer,
  type RoutingRecord,
  type SpecIssue,
} from '../../api/harness';
import { fmtDate, fmtPct } from '../../lib/format';
import { Banner, Empty, ErrorBox, Spinner } from '../ui';
import { SpecIssueList } from './HostedAgentForm';

// ------------------------------------------------------------------ the catalog editor (Harness page)
function ImpactList({ impact }: { impact: CatalogImpactEntry[] }) {
  return (
    <ul className="list-tight" aria-label="Catalog impact">
      {impact.map((i) => (
        <li key={i.agent_id}>
          <strong>{i.agent}</strong> (revision {i.revision}): {i.problems.join(' ')}
        </li>
      ))}
    </ul>
  );
}

/** The shared task catalog (add-harness-task-catalog, design.md D2): current version, edit with validation and the
 * impact on catalog routers, and the version history. Every save is versioned, audited and applies to every catalog
 * router's next turn. */
export function CatalogSection({ name = 'tasks' }: { name?: string }) {
  const { data, isLoading, error } = useCatalog(name);
  const { data: versions } = useCatalogVersions(name);
  const validate = useValidateCatalog(name);
  const save = useSaveCatalog(name);
  const [draft, setDraft] = useState<string | null>(null);
  const text = draft ?? data?.document_yaml ?? '';
  const saveDetail =
    save.error instanceof ApiError
      ? (save.error.detail as { errors?: SpecIssue[]; impact?: CatalogImpactEntry[] } | undefined)
      : undefined;
  const issues =
    saveDetail?.errors ?? (validate.data && !validate.data.ok ? validate.data.errors : []);
  const impact = saveDetail?.impact ?? validate.data?.impact ?? [];
  const blocked = save.error instanceof ApiError && save.error.code === 'catalog_impact';

  return (
    <div className="stack">
      {isLoading && <Spinner label="Loading the task catalog" />}
      {!!error && <ErrorBox error={error} />}
      {data && (
        <form
          className="card stack"
          aria-label="Task catalog"
          onSubmit={(e) => {
            e.preventDefault();
            save.mutate({ catalog: text }, { onSuccess: () => setDraft(null) });
          }}
        >
          <div className="card-head">
            <h2>Task catalog</h2>
            <code>{data.name}</code>
            <span className="badge">version {data.version}</span>
            <span className="small muted">
              updated {fmtDate(data.updated_at)} by {data.updated_by}
            </span>
          </div>
          <p className="muted small">
            What a request to a catalog router can be - guards, intents with their domains,
            difficulty bands and overrides - whichever classifier a router uses. Intents pick the
            kind of agent; difficulty picks the model tier. Saving is versioned and audited and
            applies to every catalog router&apos;s next turn.
          </p>
          <textarea
            aria-label="Task catalog YAML"
            rows={24}
            className="mono"
            value={text}
            onChange={(e) => {
              setDraft(e.target.value);
              validate.reset();
              save.reset();
            }}
          />
          <SpecIssueList issues={issues} />
          {impact.length > 0 && (
            <Banner kind="warn">
              <strong>This change affects catalog routers:</strong>
              <ImpactList impact={impact} />
            </Banner>
          )}
          {save.error && !issues.length && !blocked && <ErrorBox error={save.error} />}
          {validate.data?.ok && !impact.length && (
            <Banner kind="info">The catalog is valid and no catalog router is affected.</Banner>
          )}
          <div className="row">
            <button
              type="button"
              className="secondary"
              disabled={draft === null || validate.isPending}
              onClick={() => validate.mutate(text)}
            >
              Validate
            </button>
            <button type="submit" disabled={save.isPending || draft === null}>
              Save new version
            </button>
            {blocked && (
              <button
                type="button"
                className="danger"
                onClick={() =>
                  save.mutate(
                    { catalog: text, acceptImpact: true },
                    { onSuccess: () => setDraft(null) },
                  )
                }
              >
                Save anyway (accept impact)
              </button>
            )}
          </div>
        </form>
      )}
      {!!versions?.length && (
        <section className="card" aria-label="Catalog versions">
          <h2>History</h2>
          <ul className="list-tight">
            {versions.map((v) => (
              <li key={v.version} className="small">
                version {v.version} - {fmtDate(v.updated_at)} by {v.updated_by}{' '}
                <code className="muted">{v.hash.slice(0, 12)}</code>
              </li>
            ))}
          </ul>
        </section>
      )}
      <CatalogAudit name={name} />
    </div>
  );
}

/** Who changed the catalog and when: its control-plane audit events (seed and every saved version), including the
 * routers an accepted change stranded. */
function CatalogAudit({ name }: { name: string }) {
  const { data } = useAudit('catalog');
  const events = (data ?? []).filter((e) => e.target_id === name);
  if (!events.length) return null;
  return (
    <section className="card" aria-label="Catalog audit log">
      <h2>Audit log</h2>
      <ul className="list-tight">
        {events.map((e) => {
          const d = e.details as {
            version?: number;
            previous_version?: number | null;
            impact_accepted?: boolean;
            impacted_agents?: { agent: string; revision: number }[];
          };
          return (
            <li key={e.id} className="small">
              {fmtDate(e.ts)} <strong>{e.actor}</strong> <code>{e.action}</code>
              {d.version != null && (
                <>
                  {' '}
                  - version {d.previous_version != null ? `${d.previous_version} -> ` : ''}
                  {d.version}
                </>
              )}
              {d.impact_accepted && ' '}
              {d.impact_accepted && (
                <span className="badge warn">
                  impact accepted
                  {d.impacted_agents?.length
                    ? `: ${d.impacted_agents.map((x) => `${x.agent} r${x.revision}`).join(', ')}`
                    : ''}
                </span>
              )}
            </li>
          );
        })}
      </ul>
    </section>
  );
}

// ------------------------------------------------------------------ a run's routing signal (Runs tab)
/** design.md D15: how each value was produced - a trained head, an LLM classification, an LLM estimate, ... */
export const METHOD_LABEL: Record<string, string> = {
  classifier_head: 'classifier head',
  llm_classification: 'LLM classification',
  llm_estimate: 'LLM estimate',
  heuristic: 'heuristic',
  default: 'none',
};

export function producerText(p?: Producer | null): string {
  if (!p) return '';
  const parts = [METHOD_LABEL[p.method] ?? p.method];
  if (p.head) parts.push(`${p.head}${p.label ? `=${p.label}` : ''}`);
  if (p.model) parts.push(p.model);
  return parts.join(' · ');
}

function SignalRow({
  label,
  value,
  producer,
  confidence,
}: {
  label: string;
  value: string | null | undefined;
  producer?: Producer | null;
  confidence?: number | null;
}) {
  return (
    <tr>
      <th scope="row">{label}</th>
      <td>{value ?? <span className="muted">-</span>}</td>
      <td className="small muted">{producerText(producer)}</td>
      <td className="small muted">
        {confidence !== null && confidence !== undefined ? fmtPct(confidence) : ''}
      </td>
    </tr>
  );
}

function SignalTable({ signal, label }: { signal: NormalisedSignal; label: string }) {
  const d = signal.difficulty;
  return (
    <table aria-label={label}>
      <thead>
        <tr>
          <th scope="col">Dimension</th>
          <th scope="col">Value</th>
          <th scope="col">Produced by</th>
          <th scope="col">Confidence</th>
        </tr>
      </thead>
      <tbody>
        {Object.entries(signal.guards).map(([id, g]) => (
          <SignalRow
            key={id}
            label={`guard ${id}`}
            value={g.producer ? (g.triggered ? 'triggered' : 'clear') : null}
            producer={g.producer}
            confidence={g.confidence}
          />
        ))}
        <SignalRow label="intent" {...(signal.intent ?? { value: null })} />
        <SignalRow label="domain" {...(signal.domain ?? { value: null })} />
        <SignalRow
          label="difficulty"
          value={
            d && d.value !== null ? `${d.value.toFixed(2)}${d.band ? ` (${d.band})` : ''}` : null
          }
          producer={d?.producer}
          confidence={d?.confidence}
        />
      </tbody>
    </table>
  );
}

/** How a catalog router routed one run: each dimension with its producer and confidence, the decision and the catalog
 * version - and the shadow classifier's signal next to it when the router has one. */
export function RoutingSignalView({ record }: { record: RoutingRecord }) {
  const d = record.decision;
  const outcome =
    d.action === 'handoff'
      ? `handed to ${d.target_agent ?? d.routed_kind} (${d.routed_kind}${
          d.catalog_kind && d.catalog_kind !== d.routed_kind ? ` <- ${d.catalog_kind}` : ''
        })`
      : d.action === 'short_circuit'
        ? `short-circuited by guard ${d.guard}`
        : `no route (${d.reason ?? 'error'})`;
  return (
    <section className="stack" aria-label="Routing signal">
      <div className="small">
        <strong>Routing:</strong> {outcome} - catalog <code>{record.catalog.name}</code> v
        {record.catalog.version}, classifier <code>{record.classifier}</code>
      </div>
      <div className="table-wrap">
        <SignalTable signal={record.signal} label="Signal" />
      </div>
      {record.signal.discarded.length > 0 && (
        <div className="small muted">
          Discarded:{' '}
          {record.signal.discarded
            .map(
              (x) =>
                `${x.dimension} ${String(x.value)} (${x.reason.replace(/_/g, ' ')}${
                  x.producer ? `, ${METHOD_LABEL[x.producer.method] ?? x.producer.method}` : ''
                })`,
            )
            .join('; ')}
        </div>
      )}
      {record.shadow && (
        <div className="small stack">
          <div>
            <strong>Shadow</strong> <code>{record.shadow.classifier}</code> - recorded, not used
            {record.shadow.error && <span className="badge bad">error</span>}
            {record.shadow.skipped && <span className="badge warn">skipped</span>}
          </div>
          {record.shadow.signal && (
            <div className="table-wrap">
              <SignalTable signal={record.shadow.signal} label="Shadow signal" />
            </div>
          )}
          {(record.shadow.error || record.shadow.skipped) && (
            <div className="muted">{record.shadow.error ?? record.shadow.skipped}</div>
          )}
        </div>
      )}
    </section>
  );
}

// ------------------------------------------------------------------ agreement and export (router's Tiering tab)
const WINDOWS = ['24h', '7d', '30d', 'all'];

/** How often the shadow classifier agreed with the router's classifier, per dimension, and the labelled-dataset export
 * that trains a better local classifier (add-harness-task-catalog, design.md D10). */
export function AgreementPanel({ agentId }: { agentId: number }) {
  const [window, setWindow] = useState('7d');
  const [method, setMethod] = useState('llm_classification');
  const [model, setModel] = useState('');
  const { data, isLoading, error } = useRoutingAgreement(agentId, window);
  // add-classifier-improvement-loop: without a shadow there is nothing to compare here - the router's Improvement tab
  // checks its routing decisions instead, and exports reviewed training data
  if (data?.shadow_configured === false) return null;
  return (
    <section className="card stack" aria-labelledby="agreement-h">
      <div className="card-head">
        <h2 id="agreement-h">Classifier agreement</h2>
        <span className="spacer" />
        <div className="field m-0">
          <label htmlFor="agreement-window">Window</label>
          <select id="agreement-window" value={window} onChange={(e) => setWindow(e.target.value)}>
            {WINDOWS.map((w) => (
              <option key={w} value={w}>
                {w}
              </option>
            ))}
          </select>
        </div>
      </div>
      {isLoading && <Spinner label="Loading agreement" />}
      {!!error && <ErrorBox error={error} />}
      {data && data.runs === 0 && (
        <Empty title="No shadowed runs yet">
          Give this router a <code>shadow_classifier</code> to measure it against its classifier.
        </Empty>
      )}
      {data && data.runs > 0 && (
        <>
          <p className="small muted mt-0">
            {data.runs} routed run(s): shadow <code>{data.shadow}</code> against classifier{' '}
            <code>{data.classifier}</code>.
          </p>
          <div className="table-wrap">
            <table aria-label="Agreement by dimension">
              <thead>
                <tr>
                  <th scope="col">Dimension</th>
                  <th scope="col">Agreement</th>
                  <th scope="col">Compared</th>
                  <th scope="col">Disagreements</th>
                </tr>
              </thead>
              <tbody>
                {Object.entries(data.dimensions).map(([dim, d]) => (
                  <tr key={dim}>
                    <th scope="row">{dim}</th>
                    <td>
                      {d.covered ? fmtPct(d.agreement) : <span className="muted">not covered</span>}
                    </td>
                    <td className="small">
                      {d.compared}
                      {d.not_covered ? ` (+${d.not_covered} not covered)` : ''}
                    </td>
                    <td className="small">
                      {Object.entries(d.confusion)
                        .flatMap(([main, row]) =>
                          Object.entries(row)
                            .filter(([shadow]) => shadow !== main)
                            .map(([shadow, n]) => `${main} -> ${shadow}: ${n}`),
                        )
                        .join(', ') || '-'}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </>
      )}
      <div className="row">
        <div className="field m-0">
          <label htmlFor="export-method">Labels produced by</label>
          <select id="export-method" value={method} onChange={(e) => setMethod(e.target.value)}>
            <option value="llm_classification">an LLM classifier</option>
            <option value="classifier_head">a classifier head</option>
            <option value="llm_estimate">an LLM estimate</option>
            <option value="any">any method</option>
          </select>
        </div>
        <div className="field m-0">
          <label htmlFor="export-model">Model (optional)</label>
          <input
            id="export-model"
            placeholder={data?.classifier ?? '@provider/model'}
            value={model}
            onChange={(e) => setModel(e.target.value)}
          />
        </div>
        <a
          className="btn"
          href={routingExportUrl(agentId, window, method, model || undefined)}
          download
        >
          Export labelled dataset (JSONL)
        </a>
      </div>
    </section>
  );
}
