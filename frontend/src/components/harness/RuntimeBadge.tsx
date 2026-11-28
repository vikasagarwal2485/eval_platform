import type { Agent } from '../../api/types';

/** add-config-first-agent-harness: `hosted` agents run on the platform from a spec; `external` ones run themselves
 * and report in. A missing runtime (an older response) is `external`. */
export default function RuntimeBadge({ agent }: { agent: Pick<Agent, 'runtime'> }) {
  const runtime = agent.runtime ?? 'external';
  return (
    <span className={`badge ${runtime === 'hosted' ? 'info' : ''}`} title={`runtime: ${runtime}`}>
      {runtime}
    </span>
  );
}
