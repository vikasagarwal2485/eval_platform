import { useSkills } from '../../api/hooks';

/** A Test console's system prompt and skills - the same pair for an external agent (passed to its script as
 * `--system-prompt` / `--skill`) and a hosted one (replacing its revision's `instructions` for the run). */
export default function InstructionsFields({
  idPrefix,
  systemPrompt,
  onSystemPrompt,
  skills,
  onSkills,
  promptPlaceholder,
}: {
  idPrefix: string;
  systemPrompt: string;
  onSystemPrompt: (v: string) => void;
  skills: string[];
  onSkills: (v: string[]) => void;
  promptPlaceholder?: string;
}) {
  const { data: all } = useSkills();
  // a skill the revision names but which no longer exists still shows, so it can be unticked
  const names = [...new Set([...(all ?? []).map((s) => s.name), ...skills])];
  return (
    <>
      <div className="field">
        <label htmlFor={`${idPrefix}-system-prompt`}>System prompt (optional)</label>
        <textarea
          id={`${idPrefix}-system-prompt`}
          rows={3}
          value={systemPrompt}
          onChange={(e) => onSystemPrompt(e.target.value)}
          placeholder={promptPlaceholder}
        />
      </div>
      <div className="field">
        <span id={`${idPrefix}-skills-label`}>Skills (optional)</span>
        <div className="row" role="group" aria-labelledby={`${idPrefix}-skills-label`}>
          {names.length === 0 && <span className="small muted">No skills registered yet.</span>}
          {names.map((name) => (
            <label key={name} className="check">
              <input
                type="checkbox"
                checked={skills.includes(name)}
                onChange={(e) =>
                  onSkills(e.target.checked ? [...skills, name] : skills.filter((n) => n !== name))
                }
              />
              <span>{name}</span>
            </label>
          ))}
        </div>
      </div>
    </>
  );
}
