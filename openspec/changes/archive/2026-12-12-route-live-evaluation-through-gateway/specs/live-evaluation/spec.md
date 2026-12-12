## ADDED Requirements

### Requirement: Live evaluation calls models only through the LLM gateway
Every judge call the live evaluation worker makes SHALL go through the shared LLM gateway, with the platform's
evaluator credential, on the evaluator model's own evaluator model group. The worker SHALL NOT call a model server or
a model provider directly. The judge request SHALL be the same as before:
- the prompt and the rubric's JSON-schema output;
- temperature 0 and seed 42;
- thinking turned off for an evaluator model that thinks by default.

Each call SHALL identify the turn and session it judges.

#### Scenario: A local evaluator judges through the gateway
- **WHEN** an agent's evaluator is `@ollama-main/gemma4:e4b` and one of its turns is ready to evaluate
- **THEN** the judge call is sent to the gateway on the `gemma4:e4b` evaluator group with the platform evaluator key,
  the turn is scored as before, and no request reaches the Ollama server except through the gateway

#### Scenario: A cloud evaluator judges through the gateway
- **WHEN** an agent's evaluator is a cloud model whose provider the turn's classification allows
- **THEN** the judge call goes through the gateway, and the backend uses no provider credential of its own for it

### Requirement: Live evaluation never falls back to a direct call
When no gateway is configured, or the platform cannot mint or hold its evaluator key, the worker SHALL record the
evaluation as skipped with the reason `gateway_not_configured`, and SHALL make no model call for it. When the gateway
cannot be reached or answers with a server error, the worker SHALL stop the tick and leave the evaluation pending for
the next one, as it does for an unreachable evaluator today. A judge call the gateway refuses (401 or 403) SHALL be
recorded as that evaluator's error judgement, naming the gateway's reason.

#### Scenario: No gateway configured
- **WHEN** the backend runs without a gateway and a turn becomes ready to evaluate
- **THEN** its evaluation is skipped with `gateway_not_configured`, and no model is called directly

#### Scenario: The gateway is down
- **WHEN** the gateway does not answer during a tick
- **THEN** the evaluation returns to pending and is judged on a later tick once the gateway answers

### Requirement: Each live judge call is recorded
Each judge call SHALL be recorded in the control-plane ledger as an evaluation call. The record SHALL carry the
evaluated agent and turn, the evaluator model, the turn's data classification, and the outcome. It SHALL never carry
the turn's text. A judgement's `judge_metrics` SHALL report the latency the worker measured, the prompt and
completion tokens the gateway returned, and the concrete model that answered.

#### Scenario: An evaluation call in the ledger
- **WHEN** a confidential external turn is judged by a local evaluator
- **THEN** the ledger has one evaluation-call row for that turn, with the evaluator model and `confidential`, and
  the judgement's metrics name the model that answered and its token counts
