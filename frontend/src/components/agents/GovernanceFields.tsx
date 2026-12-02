import { useConnectors } from '../../api/harness';
import {
  DATA_CLASSIFICATIONS,
  type AgentGovernance,
  type DataClassification,
  type EnforcementMode,
} from '../../api/types';

export const DEFAULT_GOVERNANCE: AgentGovernance = {
  data_classification: 'internal',
  enforcement_mode: 'enforce',
  policy_fallbacks: {},
  connector_allowlist: [],
};

/** The governance fields that differ from `before` - what a settings update needs to send. */
export function governanceChanges(
  before: AgentGovernance,
  after: AgentGovernance,
): Partial<AgentGovernance> {
  const out: Partial<AgentGovernance> = {};
  if (before.data_classification !== after.data_classification)
    out.data_classification = after.data_classification;
  if (before.enforcement_mode !== after.enforcement_mode)
    out.enforcement_mode = after.enforcement_mode;
  if (JSON.stringify(before.policy_fallbacks) !== JSON.stringify(after.policy_fallbacks))
    out.policy_fallbacks = after.policy_fallbacks;
  if (JSON.stringify(before.connector_allowlist) !== JSON.stringify(after.connector_allowlist))
    out.connector_allowlist = after.connector_allowlist;
  return out;
}

/** add-shared-control-plane: how the platform's control plane governs an external agent - its data
 * classification, whether decisions are enforced or only recorded, a local model per declared model for requests
 * the org baseline does not let reach its provider, and the registered connectors it may call. */
export default function GovernanceFields({
  value,
  onChange,
  declaredKeys,
}: {
  value: AgentGovernance;
  onChange: (next: AgentGovernance) => void;
  declaredKeys: string[];
}) {
  const { data: connectors } = useConnectors();
  const set = (patch: Partial<AgentGovernance>) => onChange({ ...value, ...patch });
  const setFallback = (key: string, model: string) => {
    const next = { ...value.policy_fallbacks };
    if (model.trim()) next[key] = model.trim();
    else delete next[key];
    set({ policy_fallbacks: next });
  };
  return (
    <fieldset className="stack gap-sm" aria-label="Data governance">
      <legend>Data governance</legend>
      <p className="small muted mt-0">
        Every model call this agent makes through the gateway is checked by the platform&apos;s
        control plane against the org baseline&apos;s allowed providers for the request&apos;s data
        classification.
      </p>
      <div className="row wrap">
        <div className="field">
          <label htmlFor="gov-classification">Data classification</label>
          <select
            id="gov-classification"
            value={value.data_classification}
            onChange={(e) => set({ data_classification: e.target.value as DataClassification })}
          >
            {DATA_CLASSIFICATIONS.map((c) => (
              <option key={c} value={c}>
                {c}
              </option>
            ))}
          </select>
        </div>
        <div className="field">
          <label htmlFor="gov-mode">Enforcement</label>
          <select
            id="gov-mode"
            value={value.enforcement_mode}
            onChange={(e) => set({ enforcement_mode: e.target.value as EnforcementMode })}
          >
            <option value="enforce">Enforce - refused calls are not sent</option>
            <option value="monitor">Monitor - calls are sent, decisions only recorded</option>
          </select>
        </div>
      </div>
      {declaredKeys.filter((k) => k.trim()).length > 0 && (
        <div className="stack gap-sm">
          <span className="small">
            Policy fallback (used when a request may not reach the model&apos;s provider)
          </span>
          {declaredKeys
            .filter((k) => k.trim())
            .map((key) => (
              <div className="field" key={key}>
                <label htmlFor={`gov-fallback-${key}`}>Policy fallback for {key}</label>
                <input
                  id={`gov-fallback-${key}`}
                  placeholder="e.g. qwen3:8b (a local model)"
                  value={value.policy_fallbacks[key] ?? ''}
                  onChange={(e) => setFallback(key, e.target.value)}
                />
              </div>
            ))}
        </div>
      )}
      <div className="stack gap-sm" role="group" aria-label="Allowed connectors">
        <span className="small">Allowed connectors</span>
        {(connectors ?? []).map((c) => (
          <label key={c.name} className="check">
            <input
              type="checkbox"
              checked={value.connector_allowlist.includes(c.name)}
              onChange={(e) =>
                set({
                  connector_allowlist: e.target.checked
                    ? [...value.connector_allowlist, c.name]
                    : value.connector_allowlist.filter((n) => n !== c.name),
                })
              }
            />
            <span>{c.name}</span>
          </label>
        ))}
        {connectors && connectors.length === 0 && (
          <p className="small muted mt-0">No connectors are registered.</p>
        )}
      </div>
    </fieldset>
  );
}
