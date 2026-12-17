import type { ModelInfo } from '../../api/types';
import { groupModels } from '../ModelPicker';
import { Empty, ErrorBox, Spinner } from '../ui';

interface Props {
  models: ModelInfo[] | undefined;
  loading: boolean;
  error: unknown;
  /** every model this agent declares, across all its task types - an evaluator matching any one of them is
   * never selectable (spec `agent-registry`: "A multi-model agent is checked against all of its declared
   * models, not just one"). This is a client-side UX hint only, by exact name; the backend's `same_model` check
   * (digest-aware) is authoritative regardless. */
  declaredModels: string[];
  selected: string[];
  onChange: (names: string[]) => void;
  /** provider names the current settings form has acknowledged in this session, in addition to `provider_acks` */
  acknowledgedProviders: string[];
}

/** Same local/cloud grouping as the benchmark-run model picker (spec `agent-registry`: an evaluator equal to any
 * of the agent's declared models is never selectable, and a hosted evaluator needs its provider acknowledged
 * first). */
export default function EvaluatorPicker({
  models,
  loading,
  error,
  declaredModels,
  selected,
  onChange,
  acknowledgedProviders,
}: Props) {
  const toggle = (name: string) =>
    onChange(selected.includes(name) ? selected.filter((n) => n !== name) : [...selected, name]);

  if (loading) return <Spinner label="Loading models" />;
  if (error) return <ErrorBox error={error} title="Could not load models." />;
  if (!models || models.length === 0) return <Empty title="No models available to evaluate with" />;

  // A configured evaluator no longer in the model list (a renamed or removed model, e.g. a bare name from before
  // gateway-qualified `@group/model` names) is still used by the evaluation worker - so it must stay visible here,
  // where it can be removed, instead of being kept silently by the form.
  const known = new Set(models.map((m) => m.name));
  const unlisted = selected.filter((n) => !known.has(n));

  return (
    <div className="stack" role="group" aria-label="Evaluators">
      {unlisted.length > 0 && (
        <fieldset className="m-0">
          <legend>Configured, not in the model list</legend>
          <div className="model-list">
            {unlisted.map((name) => (
              <div key={name} className="model-card selected">
                <label className="check">
                  <input
                    type="checkbox"
                    aria-label={name}
                    aria-describedby={`evaluator-reason-${name}`}
                    checked
                    onChange={() => toggle(name)}
                  />
                  <span>{name}</span>
                </label>
                <div className="row mt-sm">
                  <span className="badge warn">not in the model list</span>
                </div>
                <div id={`evaluator-reason-${name}`} className="small muted mt-xs">
                  Still used for evaluation. Untick and save to remove it.
                </div>
              </div>
            ))}
          </div>
        </fieldset>
      )}
      {groupModels(models).map((g) => (
        <fieldset key={g.key} className="m-0">
          <legend>{g.title}</legend>
          <div className="model-list">
            {g.models.map((m) => {
              const isSelf = declaredModels.includes(m.name);
              const needsAck =
                m.source === 'cloud' && !!m.provider && !acknowledgedProviders.includes(m.provider);
              const disabled = isSelf || !m.available;
              const on = selected.includes(m.name);
              const reasonId = `evaluator-reason-${m.name}`;
              return (
                <div key={m.name} className={`model-card${on ? ' selected' : ''}`}>
                  <label className="check">
                    <input
                      type="checkbox"
                      aria-label={m.name}
                      aria-describedby={disabled || needsAck ? reasonId : undefined}
                      checked={on}
                      disabled={disabled}
                      onChange={() => toggle(m.name)}
                    />
                    <span>{m.source === 'cloud' ? (m.display_name ?? m.name) : m.name}</span>
                  </label>
                  <div className="small muted">
                    <code>{m.name}</code>
                  </div>
                  <div className="row mt-sm">
                    {m.source === 'cloud' && <span className="badge info">cloud</span>}
                    {isSelf && (
                      <span className="badge warn">one of this agent&apos;s own models</span>
                    )}
                    {!m.available && !isSelf && <span className="badge warn">unavailable</span>}
                    {needsAck && !isSelf && (
                      <span className="badge warn">needs acknowledgment</span>
                    )}
                  </div>
                  {isSelf && (
                    <div id={reasonId} className="small muted mt-xs">
                      An agent cannot evaluate any of its own declared models.
                    </div>
                  )}
                  {!isSelf && !m.available && (
                    <div id={reasonId} className="small muted mt-xs">
                      {m.unavailable_reason}
                    </div>
                  )}
                  {!isSelf && needsAck && m.available && (
                    <div id={reasonId} className="small muted mt-xs">
                      Acknowledge data sharing with {m.provider} below before adding it as an
                      evaluator.
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        </fieldset>
      ))}
    </div>
  );
}
