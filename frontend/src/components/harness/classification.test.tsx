/** add-classification-aware-model-routing task 5.2: the run detail shows the request's data classification, its
 * reasons and the model substitutions it caused. */
import { screen, within } from '@testing-library/react';
import { renderApp } from '../../test/utils';
import type { HarnessRunDetail } from '../../api/harness';
import { RunDetail } from './RunLedger';

const RUN: HarnessRunDetail = {
  id: 'run1aaaaaaaa',
  agent_id: 15,
  revision: 3,
  spec_hash: 'h'.repeat(64),
  traffic: 'live',
  turn_external_id: 't',
  session_id: 's',
  parent_run_id: null,
  depth: 0,
  status: 'ok',
  error: null,
  usage: {
    llm_calls: 1,
    tool_calls: 0,
    prompt_tokens: 1,
    completion_tokens: 1,
    total_tokens: 2,
    cost: null,
    duration_ms: 5,
  },
  decision_count: 2,
  data_classification: 'confidential',
  classification_reasons: {
    level: 'confidential',
    reasons: [
      { source: 'agent', level: 'internal' },
      { source: 'policy', level: 'confidential', policy: 'pii-confidential' },
    ],
    ignored: [{ source: 'caller', level: 'public', reason: 'looser_than_agent' }],
  },
  started_at: '2026-01-01T00:00:00Z',
  ended_at: null,
  input: 'q',
  reference: null,
  output: 'a',
  agent_name: 'default-router-azure',
  turn_id: null,
  children: [],
  spans: [],
  decisions: [
    {
      hook: 'pre_model',
      policy_id: 'org_allowed_providers',
      source: 'org',
      decision: 'substitute',
      reason:
        "'@azure-openai/o3-mini' is not allowed for confidential data; using its policy fallback '@classifier_model/classifier_model'",
      ts: '2026-01-01T00:00:00Z',
      meta: {},
    },
  ],
};

describe('data classification in the run detail', () => {
  it('shows the level, why, an ignored caller label and the substitution', () => {
    renderApp(<RunDetail run={RUN} />);
    const view = screen.getByLabelText('Data classification');
    expect(within(view).getByText('confidential')).toHaveClass('badge', 'warn');
    expect(view).toHaveTextContent('from agent (internal), policy pii-confidential (confidential)');
    expect(view).toHaveTextContent("caller's public ignored");
    const decisions = screen.getByRole('list', { name: 'Policy decisions' });
    expect(within(decisions).getByText('substitute')).toHaveClass('badge', 'info');
    expect(decisions).toHaveTextContent(
      "using its policy fallback '@classifier_model/classifier_model'",
    );
  });

  it("shows a caller label that matched the agent's own level", () => {
    const why = {
      level: 'internal' as const,
      reasons: [{ source: 'agent' as const, level: 'internal' as const }],
      ignored: [],
      declared: 'internal' as const,
    };
    renderApp(
      <RunDetail run={{ ...RUN, data_classification: 'internal', classification_reasons: why }} />,
    );
    expect(screen.getByLabelText('Data classification')).toHaveTextContent(
      "caller sent internal: the agent's own level already",
    );
  });

  it('shows nothing for a run recorded before classifications existed', () => {
    renderApp(
      <RunDetail run={{ ...RUN, data_classification: null, classification_reasons: null }} />,
    );
    expect(screen.queryByLabelText('Data classification')).not.toBeInTheDocument();
  });
});
