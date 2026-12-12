# Design: live evaluation judge through the gateway

## Context

See proposal.md, "Why". Today's path:
- `EvaluationWorker` (`backend/app/core/eval_worker.py`) plans each tick's tasks per evaluator model, then calls
  `run_judge(self.router, judge_model, call, think=...)` (`backend/app/core/scoring/judge.py`).
- `run_judge` drives an Ollama-shaped `chat_stream` and asks for `format = rubric_schema(...)`, `temperature 0`,
  `seed 42`. It reads Ollama's timing fields into `judge_metrics`.
- `ModelRouter` dispatches to Ollama or to an enterprise adapter with the backend's own provider keys.
- Before judging, the worker checks the evaluators against the turn's classification (`_allowed_evaluators`). It
  resolves availability and self-judging from model discovery (installed models and digests), and unloads a local
  evaluator before moving to the next.

What already exists:
- The gateway supports runtime model groups (`gateway_sync._upsert_group` with `to_litellm_params`), virtual keys
  (`mint_virtual_key`) and key metadata (`runtime: hosted | control | external`), which the control guard reads.
- LiteLLM's `ollama_chat` maps `response_format: {type: json_schema}` to Ollama's `format`, and `reasoning_effort` to
  `think`, so the judge's structured output and its thinking-off setting can be expressed through the
  OpenAI-compatible API.

## Goals / Non-Goals

**Goals:**
- Live judge calls go through the gateway only. Scores are produced as before, with no direct fallback.
- Benchmark code paths are untouched. `run_judge` keeps its signature, so benchmark judging is unaffected.

**Non-Goals:**
- Benchmark runs, benchmark and cross-model judging, the tier sweep judge, and Test connection.
- Moving model listing (discovery) or unloading local models behind the gateway. These are model-server management,
  not model calls.
- Per-agent evaluator keys or evaluator budgets.

## Decisions

### D1. A gateway judge client that speaks `run_judge`'s stream contract

A new `GatewayJudgeClient` (`backend/app/core/scoring/gateway_judge.py`) implements the one method `run_judge` uses,
`chat_stream(model=..., messages=..., options=..., think=..., format=...)`, yielding Ollama-shaped chunks.

The request is one non-streaming `POST /chat/completions` on the evaluator group:
- `response_format: {type: json_schema, json_schema: {name: "rubric", schema: format}}`;
- `temperature` and `seed` from `options`;
- `reasoning_effort: "none"` when `think is False`;
- the `x-eval-turn-id` / `x-eval-session-id` headers.

The reply becomes a single final chunk:
- `{"message": {"content": ...}, "done": True}`;
- `eval_count` set to the completion tokens, and `prompt_eval_count` to the prompt tokens;
- `total_duration` set to the measured latency in ns, and `model` to `x-litellm-model-name`.

`run_judge` and its parse, retry and normalize logic are reused unchanged.

Rejected alternatives:
- **Routing through `ModelRouter`** with a "gateway backend". `ModelRouter` is shared with benchmarks, and the scope
  is live evaluation only.
- **Streaming.** The judge only needs the final JSON. Non-streaming keeps the usage fields and the concrete-model
  header simple.

### D2. Evaluator model groups

Each evaluator reference gets the group `eval__<slug>-<hash>`: the reference folded to lower-case kebab-case, plus the
first 4 hex digits of a SHA-1 of the exact reference (for example `eval__ollama-main-gemma4-e4b-xxxx`). The hash is
always present, so two references that fold to the same slug ("a:b" and "a.b") never share a group, with no state
needed to detect a collision. Before a tick judges
with a model, the worker ensures its group exists: `to_litellm_params(session, ref, None, settings)` and then
`_upsert_group`. That is idempotent, and remembered per process for 10 minutes, so it is one call per model, not per
judgement. A group whose provider is disabled is not created: the evaluator is already unavailable through
resolution.

### D3. The evaluator key

- **Minting.** One virtual key, alias `platform-evaluator`, `models` = the current evaluator groups, metadata
  `{"runtime": "evaluation"}`. It is minted with the admin key the first time it is needed.
- **Storage.** It is stored encrypted with `EVAL_SECRET_KEY` in a new table `platform_credential (name, key_enc,
  created_at, rotated_at)` (migration 0027). It is never returned.
- **Scope.** When a new evaluator group is created, the key's `models` list is updated (`/key/update`), so the key
  can reach only evaluator groups.
- **Rotation.** `POST /api/control/v1/admin/rotate-evaluator-key` deletes the old alias and mints and stores a new
  key. It is audited.

The key isn't per agent: one platform credential is enough for the evaluator. The turn headers attribute usage, and
the ledger rows (D5) attribute calls to agents.

### D4. The guard does not decide evaluation calls

`control_guard.py` adds `evaluation` to the runtimes it skips (`hosted`, `control`), with the same reason: the
platform decided in-process. Here the decision is `_allowed_evaluators`, which only lets evaluators whose provider
the turn's classification allows. The gateway's own key scoping still applies, so the evaluator key can't call an
agent's group.

### D5. Ledger record

After each judge call, the worker writes one `ControlDecision` row:
- `runtime: "evaluation"`, `kind: "model"`, `mode: "platform"`;
- `agent_id` and `turn_external_id` of the judged turn;
- `group` and `model` (the concrete model), `provider`;
- `decision: "allow"`, `classification` (the turn's effective level, the one `_allowed_evaluators` used);
- `tokens`.

Skips for `provider_not_allowed` are already recorded on the evaluation and are not duplicated. These rows are not
the agent's own calls, so `runtime != "evaluation"` is filtered in:
- `reconcile.agent_status` (would-deny counts);
- `reconcile_turn` (decided model calls per turn);
- the worker's own lookup of a turn's recorded classification.

### D6. Failure handling

- **No gateway or no secret key.** `EVAL_GATEWAY_URL`, `EVAL_GATEWAY_ADMIN_KEY` or `EVAL_SECRET_KEY` unset, or
  minting fails: each ready evaluation is marked `skipped` with `gateway_not_configured`, and the reason is logged
  once per tick.
- **Gateway unreachable.** A connect error, timeout or 5xx raises `OllamaUnreachable`, the existing signal the worker
  already handles: the tick stops and the evaluation returns to pending.
- **Refused.** A 401 or 403 raises `ModelBackendError` with the gateway's message, so `run_judge` records an error
  judgement.
- **Unloading.** Between evaluators, the worker still unloads a local model directly. That is a memory-management
  call to the Ollama server and sends no turn data.

### D7. Wiring and tests

`create_app` builds the worker with a `judge_client_factory` (settings, session → `GatewayJudgeClient`), plus an
optional `eval_gateway_transport` for tests, following the hosted runtime's `harness_gateway_transport`. Tests use a
dedicated fake, `tests/eval_gateway.py`: the admin side reuses `test_gateway_sync`'s mock, plus a recording
`/chat/completions` that answers the rubric JSON. They assert:
- the request body: `response_format`, `seed`, `temperature`, `reasoning_effort`;
- the headers;
- the absence of any call on the fake Ollama's chat endpoint.

## Risks / Trade-offs

- **[A cloud judge's structured output]** Azure and OpenAI support `json_schema`, and others may only support
  `json_object`. → On a 400 naming `response_format`, the client retries once with `{type: json_object}`. That is
  enough because the rubric parser already validates the JSON.
- **[Thinking-off mapping]** `reasoning_effort: "none"` must map to Ollama's `think: false` for thinking models
  (qwen3). → Verified in a test against the LiteLLM transformation, plus one live check (Migration).
- **[Losing Ollama's timing fields]** Live-evaluation `judge_metrics` lose load and eval durations. → Nothing reads
  them beyond display; benchmark judging, which does report them, is unchanged.
- **[A gateway outage stops evaluation]** This is intended: evaluations wait, then catch up within the existing
  backlog cap.
- **[Group sprawl]** One group per evaluator model is small, bounded by the configured evaluators.

## Migration Plan

1. Deploy the backend (migration 0027) and restart the gateway (guard change).
2. The first tick that judges mints `platform-evaluator` and creates the evaluator groups. Check this in the gateway
   (`/key/list` alias, `/model/info` groups).
3. Live check: a turn on `chatbot-external` is judged by `@ollama-main/gemma4:e4b` through the gateway. LiteLLM logs
   the call, and the ledger has a `runtime: evaluation` row.
4. **Rollback:** redeploy the previous backend. The direct path returns, and the extra key and groups are harmless.
   Revoke the key if desired.
