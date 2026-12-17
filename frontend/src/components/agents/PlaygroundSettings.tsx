import { useState } from 'react';
import { useAgentCatalog, usePlaygroundMutations } from '../../api/hooks';
import type { Agent } from '../../api/types';
import { useConfirm } from '../ConfirmDialog';
import { useToast } from '../Toast';
import { Banner, ErrorBox, Spinner } from '../ui';

/** The Settings section that makes an external agent spawnable by the platform (spec `agent-playground`): pick the
 * catalog flavor its own script matches, and the platform captures an ingest token and mints a scoped gateway key
 * for it. Spawning itself happens in the Test console, which runs that script with an input, an optional system
 * prompt and skills, against the agent's live or staged governance revision. */
export default function PlaygroundSettings({ agent }: { agent: Agent }) {
  const { data: catalog, isLoading, error } = useAgentCatalog();
  const { enable, disable, rotate } = usePlaygroundMutations(agent.id);
  const confirm = useConfirm();
  const toast = useToast();
  const [selectedFlavor, setSelectedFlavor] = useState('');
  const [shownToken, setShownToken] = useState<string | null>(null);

  const matchingFlavors = (catalog ?? []).filter((f) => f.kind === agent.kind);
  const needsHandoff = agent.kind === 'router' && agent.handoff_agent_names.length === 0;

  return (
    <section className="card stack" aria-labelledby="playground-h">
      <div className="card-head">
        <h2 id="playground-h">Playground</h2>
        {agent.playground_eligible ? (
          <span className="badge good">enabled · {agent.flavor}</span>
        ) : (
          <span className="badge">not enabled</span>
        )}
      </div>
      <p className="small muted mt-0">
        Lets the platform spawn this agent&apos;s own script, so the{' '}
        <a href={`/agents/${agent.id}?tab=console`}>Test console</a> can run it with an input, a
        system prompt and skills, against its live or staged governance revision.
      </p>

      {isLoading && <Spinner label="Loading agent catalog" />}
      {error && <ErrorBox error={error} title="Could not load the agent catalog." />}

      {!agent.playground_eligible && catalog && (
        <>
          {matchingFlavors.length === 0 ? (
            <p className="small">
              No catalog flavor matches this agent&apos;s kind (&quot;{agent.kind}&quot;), so the
              platform can&apos;t spawn it yet.
            </p>
          ) : (
            <>
              <div className="field">
                <label htmlFor="flavor-select">Flavor</label>
                <select
                  id="flavor-select"
                  value={selectedFlavor}
                  onChange={(e) => setSelectedFlavor(e.target.value)}
                >
                  <option value="" disabled>
                    Select a flavor…
                  </option>
                  {matchingFlavors.map((f) => (
                    <option key={f.id} value={f.id}>
                      {f.id} — {f.description}
                    </option>
                  ))}
                </select>
                <p className="small muted">
                  The catalog flavor this agent&apos;s own script matches. The platform captures a
                  usable ingest token and mints a scoped gateway virtual key for it.
                </p>
              </div>
              {enable.error && (
                <ErrorBox error={enable.error} title="Could not enable the Playground." />
              )}
              <div className="row">
                <button
                  type="button"
                  disabled={!selectedFlavor || enable.isPending}
                  onClick={() =>
                    enable.mutate(selectedFlavor, {
                      onSuccess: (a) => setShownToken(a.token ?? null),
                    })
                  }
                >
                  {enable.isPending ? 'Enabling…' : 'Enable Playground'}
                </button>
              </div>
            </>
          )}
        </>
      )}

      {agent.playground_eligible && (
        <>
          {needsHandoff && (
            <Banner kind="warn">
              This router has no hand-off agents configured yet - set at least one above before
              running it.
            </Banner>
          )}
          {!agent.playground_gateway_key_configured && agent.kind !== 'chatbot' && (
            <Banner kind="warn">
              No gateway virtual key is stored for this agent yet (minting may have failed when it
              was enabled) - rotate its credentials before running it.
            </Banner>
          )}
          <p className="small mt-0">
            Gateway key:{' '}
            {agent.playground_gateway_key_configured ? (
              <span className="badge good">configured</span>
            ) : (
              <span className="badge warn">not configured</span>
            )}
          </p>
          <div className="row">
            <button
              type="button"
              onClick={() =>
                rotate.mutate(undefined, {
                  onSuccess: (a) => {
                    setShownToken(a.token ?? null);
                    toast.success('Playground credentials rotated.');
                  },
                  onError: () => toast.error('Could not rotate playground credentials.'),
                })
              }
              disabled={rotate.isPending}
            >
              {rotate.isPending ? 'Rotating…' : 'Rotate credentials'}
            </button>
            <button
              type="button"
              className="link"
              onClick={async () => {
                if (
                  await confirm({
                    title: 'Disable the Playground for this agent?',
                    body: 'The Test console can no longer run it until it is re-enabled.',
                    confirmLabel: 'Disable',
                    danger: true,
                  })
                )
                  disable.mutate();
              }}
              disabled={disable.isPending}
            >
              Disable Playground
            </button>
          </div>
        </>
      )}
      {shownToken && (
        <Banner kind="info">
          New ingest token (shown once): <code>{shownToken}</code>
        </Banner>
      )}
    </section>
  );
}
