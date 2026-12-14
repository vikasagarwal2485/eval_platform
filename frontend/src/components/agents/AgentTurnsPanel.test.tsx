import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, screen } from '@testing-library/react';
import type { AgentTurn } from '../../api/types';
import { mockApi } from '../../test/utils';
import AgentTurnsPanel from './AgentTurnsPanel';

function turn(id: number, input: string, overrides: Partial<AgentTurn> = {}): AgentTurn {
  return {
    id,
    external_id: `t${id}`,
    session_id: 's1',
    seq: id,
    status: 'ok',
    input,
    output: 'answer',
    reference: null,
    system_prompt: null,
    error: null,
    models: ['ollama_chat/qwen3:8b'],
    models_unknown: false,
    truncated: false,
    latency_ms: 100,
    prompt_tokens: null,
    completion_tokens: null,
    cost: null,
    trace_id: null,
    started_at: '2026-12-14T08:00:00Z',
    ended_at: '2026-12-14T08:00:01Z',
    latest_evaluation: { status: 'skipped', value: null },
    ...overrides,
  };
}

describe('add-classifier-improvement-loop: a routed turn judged only on its routing', () => {
  it('is partially evaluated, not "not evaluated", and says which part was judged', async () => {
    mockApi({
      'GET /agents/8/turns': [
        turn(208, 'Solve 2x + 3 = 11', { routing: { checked: true, disagreed: 0 } }),
        turn(207, 'hello', { routing: null }),
        turn(206, 'Who won?', {
          latest_evaluation: { status: 'done', value: 0.44 },
          routing: { checked: true, disagreed: 1 },
        }),
      ],
    });
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: 0 } } });
    render(
      <QueryClientProvider client={qc}>
        <AgentTurnsPanel agentId={8} mode="conversations" />
      </QueryClientProvider>,
    );
    const solved = (await screen.findByText('Solve 2x + 3 = 11')).closest('button')!;
    expect(solved).toHaveTextContent('partially evaluated');
    expect(solved).toHaveTextContent('answer not scored · routing decision checked');
    const hello = screen.getByText('hello').closest('button')!;
    expect(hello).toHaveTextContent('not evaluated');
    expect(hello).not.toHaveTextContent('partially');
    expect(hello).toHaveTextContent('open for the reason');
    const who = screen.getByText('Who won?').closest('button')!;
    expect(who).toHaveTextContent('evaluated 44');
    expect(who).toHaveTextContent('routing: 1 disagreement waiting for review');
  });
});
