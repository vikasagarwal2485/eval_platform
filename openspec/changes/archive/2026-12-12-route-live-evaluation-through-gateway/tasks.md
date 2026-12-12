# Tasks

## 1. Gateway pieces

- [x] 1.1 Add evaluator group naming (`eval__<slug>`, collision-safe) and `ensure_evaluator_group(session, ref, settings)` in `backend/app/core/gateway_sync.py`, using `to_litellm_params` and `_upsert_group` with a 10-minute per-process cache (design.md D2). Verify with tests against the mock gateway: the name and params are right for local, `@ollama-main/...` and cloud references, and a second call within the cache window makes no request.
- [x] 1.2 Add the `platform_credential` table (migration 0027) and `ensure_evaluator_key` / `rotate_evaluator_key` (alias `platform-evaluator`, metadata `runtime: evaluation`, scoped to the evaluator groups, stored encrypted, `/key/update` when a group is added), plus `POST /api/control/v1/admin/rotate-evaluator-key`, audited (D3). Verify with `test_migrations` for 0027 and key tests: minted once, the stored ciphertext decrypts, the key is never in any API response, and rotation deletes the old alias.
- [x] 1.3 Skip `runtime: evaluation` keys in `gateway/control_guard.py` (D4). Verify with a guard test: an evaluation key makes no decide call, and the request passes unchanged.

## 2. Judge client and worker

- [x] 2.1 Implement `GatewayJudgeClient.chat_stream` in `backend/app/core/scoring/gateway_judge.py` (D1, D6). It sends `response_format` json_schema (falling back to json_object on a 400 about it), temperature and seed, `reasoning_effort: "none"` when `think is False`, and the turn and session headers. It yields one final Ollama-shaped chunk, maps a connect error, timeout or 5xx to `OllamaUnreachable` and a 401/403 to `ModelBackendError`. Verify with unit tests against an `httpx.MockTransport` covering each case, and `run_judge` scoring a fake reply end to end.
- [x] 2.2 Switch `EvaluationWorker` to the gateway client: ensure the group and key before judging each model, skip with `gateway_not_configured` when the gateway or secret key is missing or minting fails, keep the direct unload and discovery, and wire it in `app/main.py` (D2, D6, D7). Verify that `test_eval_worker.py` passes on a fake gateway with no chat call reaching the fake Ollama, and that new tests cover `gateway_not_configured` (skipped, no call) and the gateway down (pending, judged on the next tick).
- [x] 2.3 Record one `runtime: evaluation` ledger row per judge call, with the turn's classification and the concrete model, and exclude these rows from `reconcile.agent_status` (D5). Verify with a test: a confidential external turn gets one evaluation row with no text, and its agent's governance status is unchanged.
- [x] 2.4 Port the other live-evaluation tests (`tests/harness/test_data_classification_eval.py`, `tests/test_reference_agents_demo.py`) to the fake gateway. Verify they pass, and that the classification-gated evaluator choice is unchanged.

## 3. Docs and verification

- [x] 3.1 Document in `README.md` (live evaluation) and `gateway/README.md` that live judging goes through the gateway only: the evaluator groups, the `platform-evaluator` key and its rotation, `gateway_not_configured`, the new `judge_metrics` fields, and that benchmarks are unchanged. Verify `tests/control/test_docs.py` passes.
- [x] 3.2 Run the full backend suite, ruff, the frontend suite and `openspec validate route-live-evaluation-through-gateway --strict`, and verify all pass.
- [ ] 3.3 After the backend and gateway restart: verify live that a `chatbot-external` turn is judged through the gateway. The gateway shows the `platform-evaluator` key and the `eval__ollama-main-gemma4-e4b` group, the ledger has the evaluation row, and the evaluation completes with a score.
