# Proposal: route the live evaluation judge through the LLM gateway

## Why

Since `add-shared-control-plane`, every agent model call, hosted or external, goes through the shared LLM gateway:
scoped keys, one place to route and fall back, usage and spend per caller. The platform's own live evaluation worker
is the exception. It judges each agent turn by calling Ollama and the cloud providers directly, through the backend's
`ModelRouter`. Two things follow:
- evaluator traffic, which carries every evaluated turn's input and output (often personal data), is invisible to
  the gateway;
- it uses provider credentials the gateway was meant to hold.

The evaluator is the platform's largest steady consumer of model calls, so it should follow the same rule as
everything else: model calls go through the gateway.

## What Changes

- **Judging goes through the gateway.** The live evaluation worker sends every judge call through the gateway's
  OpenAI-compatible API instead of calling a model server or provider directly. The judge prompt, rubric, JSON-schema
  output, temperature 0, seed 42 and the thinking-off setting are unchanged.
- **One evaluator model group per evaluator model.** Each evaluator reference in use (for example
  `@ollama-main/gemma4:e4b` or `qwen3:8b`) gets a gateway model group named `eval__<model>`. Groups are created on
  first use and kept in sync from the same model references the agents' groups use.
- **A platform-held evaluator credential.** One gateway key, `platform-evaluator`, scoped to the `eval__*` groups
  and marked as the platform's evaluation traffic. It is minted on first use, stored encrypted, never shown, and can
  be rotated.
- **Recorded.**
  - Each judge call identifies the turn it judges (the turn and session headers), so gateway usage can be
    attributed.
  - The worker records each call in the control-plane ledger as an evaluation call, with its model and the turn's
    classification.
  - The control guard does not decide these calls again, because the worker already applied the classification
    check before choosing evaluators. That check is unchanged.
- **No direct fallback.** When no gateway is configured, or the platform cannot hold the evaluator key, evaluations
  are skipped with a visible reason (`gateway_not_configured`) rather than sent directly. When the gateway is
  unreachable, the evaluation waits for the next tick, as it does today when Ollama is unreachable.
- **Judge metrics change shape.** Today a judgement's `judge_metrics` are Ollama's own timing fields. They become
  what the gateway returns: latency measured by the worker, prompt and completion tokens, and the concrete model
  that answered. Scores, outcomes and aggregates are unaffected.
- **BREAKING (operational):** a deployment without `EVAL_GATEWAY_URL` / `EVAL_GATEWAY_ADMIN_KEY` / `EVAL_SECRET_KEY`
  stops judging live turns and records them as skipped. Previously it judged them directly.

Out of scope, unchanged on the direct path:
- benchmark runs (the model under test);
- benchmark and cross-model judging;
- the tier sweep's judge;
- the provider "Test connection" probe.

Model listing and unloading a local evaluator between evaluators are model-server management, not model calls. They
also stay as they are.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `live-evaluation`: judge calls go only through the gateway, with the platform's evaluator credential; skip and wait
  behaviour when the gateway is missing or unreachable; the shape of the judge metrics; the ledger record.
- `agent-llm-gateway`: evaluator model groups and the platform evaluator key, which the control guard does not decide
  again.

## Impact

- **Code:**
  - `backend/app/core/eval_worker.py`: its judge client;
  - a new gateway judge client, in the `backend/app/core/scoring` package, presenting the chunk stream `run_judge`
    already consumes;
  - `backend/app/core/gateway_sync.py`: evaluator groups and the evaluator key;
  - `backend/app/control/keys.py`;
  - `backend/app/main.py`: wiring;
  - `gateway/control_guard.py`: an `evaluation` runtime, skipped like `hosted`.
- **Data:** a small encrypted platform-credential table (migration 0027). Ledger rows gain `runtime: evaluation`.
- **Tests:** the live-evaluation tests (`test_eval_worker.py`, `test_data_classification_eval.py`,
  `test_reference_agents_demo.py`) move from the fake Ollama to a fake gateway.
- **Docs:** `README.md` (live evaluation), `gateway/README.md`.
