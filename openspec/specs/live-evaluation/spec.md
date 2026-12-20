# live-evaluation Specification

## Purpose

Scores an agent's finished turns against a rubric using a model that never produced any part of the turn, at a pace that never disturbs the agent's own performance or a benchmark run's measurements.

## Requirements

### Requirement: Finished turns are queued for evaluation
A turn that ends successfully SHALL be queued for evaluation according to the agent's sample rate. A turn excluded by sampling SHALL be visibly marked as not sampled rather than left to look unevaluated by omission.

#### Scenario: Sampled turn is queued
- **WHEN** a turn ends with status ok and the agent's sample rate selects it
- **THEN** an evaluation is created for it in a pending state

#### Scenario: Unsampled turn is not queued
- **WHEN** a turn ends with status ok but the agent's sample rate does not select it
- **THEN** no evaluation is created for it, and it is shown as not sampled rather than as pending or failed

#### Scenario: Failed or abandoned turns are not queued
- **WHEN** a turn ends with an error status, or is marked abandoned
- **THEN** it is not queued for evaluation

### Requirement: An evaluator never scores a turn it helped produce
Only models that did not appear in a turn's own LLM spans SHALL be eligible to evaluate that turn. The check SHALL be based on the models the turn actually used, not on the agent's declared model.

#### Scenario: Two eligible evaluators judge independently
- **WHEN** an agent's configured evaluators are models B and C, and a turn was produced using model A
- **THEN** both B and C evaluate the turn and neither A nor any model that authored the turn is asked to

#### Scenario: A configured evaluator that authored the turn is excluded
- **WHEN** an agent's configured evaluators include model A, and a turn was produced using models A and B
- **THEN** the turn is evaluated only by the other configured evaluators, and A is skipped for this turn specifically

#### Scenario: No eligible evaluator
- **WHEN** every configured evaluator for an agent also appears among the models that produced a given turn
- **THEN** the turn's evaluation is marked not evaluated with a reason stating no eligible evaluator was available, and the turn is never scored by one of its own models

#### Scenario: Turn's model set is unknown
- **WHEN** a turn is flagged as having an unknown model set
- **THEN** it is marked not evaluated with a reason stating the agent's model could not be determined, rather than being evaluated by default

### Requirement: An unavailable evaluator is skipped, not substituted
When a configured evaluator is disabled or its provider's key is unavailable at evaluation time, that evaluator SHALL be skipped for the affected turns with the specific reason recorded, without silently using an ineligible model in its place and without failing evaluators that remain available.

#### Scenario: One evaluator's key is missing
- **WHEN** a panel of two evaluators is configured and one provider's API key is currently unavailable
- **THEN** the turn is evaluated by the remaining available evaluator, and the unavailable one's absence and reason are recorded

#### Scenario: All configured evaluators unavailable
- **WHEN** every configured evaluator is disabled or unavailable at evaluation time
- **THEN** the turn's evaluation is marked not evaluated with that reason, and is retried on the next evaluation pass rather than being scored by an ineligible model

### Requirement: Combine multiple evaluators' scores and keep each one
When a turn is evaluated by more than one eligible evaluator, the turn's score SHALL be the arithmetic mean of the successful evaluators' normalized scores, and each evaluator's own score, criterion scores and reasons SHALL remain individually visible.

#### Scenario: Mean of two evaluators
- **WHEN** two eligible evaluators score a turn 0.6 and 0.8
- **THEN** the turn's evaluated score is 0.7 and both individual evaluations remain available

#### Scenario: One of several evaluators fails
- **WHEN** one eligible evaluator's call fails after its own retries and another succeeds
- **THEN** the turn's score is based on the successful evaluator, and the failed one is recorded as an error with its reason

### Requirement: Evaluation uses a rubric and recent context
Each turn SHALL be evaluated against a rubric: the agent's custom rubric if configured, otherwise a built-in rubric for its kind. The rubric used SHALL be recorded on the evaluation so that later rubric edits do not change the meaning of past scores. The evaluator SHALL be given the turn's input, its final output, and a bounded window of the session's preceding turns as context.

#### Scenario: Built-in rubric by kind
- **WHEN** an agent of kind chatbot has no custom rubric configured
- **THEN** its turns are evaluated against the built-in chatbot rubric, and this is recorded on each evaluation

#### Scenario: Rubric edit does not rewrite history
- **WHEN** the user edits an agent's custom rubric after turns have already been evaluated
- **THEN** previously recorded evaluations keep showing the rubric that was active when they ran, and only new evaluations use the edited rubric

### Requirement: Reference-based correctness is scored separately when available
When a turn's start event includes an expected answer, the system SHALL additionally compute a reference-based correctness result for it and store it alongside, not blended into, the evaluator-judged score.

#### Scenario: Reference supplied
- **WHEN** a turn is started with an expected answer and later evaluated
- **THEN** the evaluation shows both the evaluator-judged score and a separate reference-based correctness result

### Requirement: Evaluation is paced and never overlaps a measured benchmark run
The system SHALL evaluate a finished turn only after a configurable quiet period has elapsed since it ended, SHALL process one evaluator call at a time, and SHALL NOT run any evaluation while a benchmark run is actively measuring models.

#### Scenario: Quiet period delays evaluation
- **WHEN** a turn ends and the agent is still actively producing further turns
- **THEN** its evaluation is deferred until the configured quiet period has passed without new activity

#### Scenario: Benchmark run takes priority
- **WHEN** a benchmark run is actively measuring models
- **THEN** pending evaluations wait and resume automatically once the benchmark run finishes, without affecting the benchmark's own measurements

### Requirement: A growing backlog degrades visibly instead of unbounded
When the number of pending evaluations exceeds a configured limit, the oldest pending evaluations SHALL be marked skipped due to backlog rather than left to grow indefinitely, and the number skipped SHALL be visible.

#### Scenario: Backlog cap reached
- **WHEN** pending evaluations exceed the configured limit
- **THEN** the oldest excess pending evaluations are marked skipped with a backlog reason, and the count of backlog-skipped evaluations is shown to the user

### Requirement: Turns can be re-evaluated without losing history
The user SHALL be able to trigger re-evaluation of one turn or a set of turns with the current or a different evaluator configuration. Re-evaluation SHALL create a new evaluation attempt and SHALL leave prior attempts readable.

#### Scenario: Re-evaluate with a different evaluator
- **WHEN** the user re-evaluates a turn with a different evaluator than the one originally used
- **THEN** a new evaluation attempt is created and shown as current, and the original attempt remains viewable

#### Scenario: Bulk re-evaluation
- **WHEN** the user requests re-evaluation of every turn below a score threshold within a time window
- **THEN** a new evaluation attempt is queued for each matching turn without re-running the agent

### Requirement: An external agent's turn is never sent to an evaluator its classification does not allow
When evaluating a turn of an external agent, the platform SHALL use the strictest classification the control plane
recorded for that turn's calls, or the agent's own classification when none was recorded. Each configured
evaluator's provider SHALL be checked against the org baseline's `allowed_providers` for that classification, and
a disallowed evaluator SHALL be skipped with the reason `provider_not_allowed`, exactly as for hosted turns. When no
evaluator remains, the turn SHALL be marked not evaluated with that reason, and no turn content SHALL be sent to
any evaluator.

#### Scenario: A confidential external turn skips a cloud judge
- **WHEN** an external turn whose calls were classified `confidential` is evaluated by a local judge and an Azure
  judge, and Azure is not allowed for `confidential`
- **THEN** only the local judge scores it, and the Azure judge's absence is recorded as `provider_not_allowed`

#### Scenario: An ungoverned turn uses the agent's own level
- **WHEN** an external turn has no recorded control-plane decisions
- **THEN** evaluators are checked against the agent's own classification

### Requirement: A hosted turn is never sent to an evaluator its classification does not allow
When evaluating a turn of a hosted agent, the platform SHALL use the classification recorded for that turn's run.
Each configured evaluator's provider SHALL be checked against the org baseline's `allowed_providers` for that
classification. An evaluator whose provider is not allowed SHALL be skipped for that turn with the reason
`provider_not_allowed`, exactly like an unavailable evaluator: never substituted, and never failing the evaluators
that remain. Turns of external agents are covered by the requirement for external agents.

#### Scenario: A confidential turn skips a cloud judge
- **WHEN** a hosted turn classified `confidential` is evaluated by a panel of a local judge and an Azure OpenAI judge,
  and Azure is not allowed for `confidential`
- **THEN** only the local judge scores it, and the Azure judge's absence is recorded with the reason
  `provider_not_allowed`

#### Scenario: No allowed evaluator
- **WHEN** every configured evaluator is on a provider not allowed for the turn's classification
- **THEN** the turn is marked not evaluated with the reason `provider_not_allowed`, and no turn content is sent to
  any evaluator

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

### Requirement: An escalated turn's hand-off is judged separately from its answer
For every evaluated turn with a hand-off, the platform SHALL also ask the turn's evaluators to judge the hand-off.
The judges SHALL score two criteria from 1 to 5, each with a reason:
- **escalation appropriate**: given the conversation, should it have gone to a person, and to this destination;
- **context sufficient**: does the handover summary let a person act without asking the customer again.

The judges SHALL see only:
- the redacted conversation;
- the destination's description;
- the decision;
- the agent's reason and summary.

They SHALL never see unredacted values. The same rules as for answer evaluation SHALL apply:
- no self-judging;
- an evaluator the classification does not allow is skipped;
- calls go through the gateway.

The hand-off score SHALL be stored and shown apart from the answer score, and SHALL NOT change it. Outcome events
SHALL be shown next to the hand-off score but SHALL NOT change it:
- time to pick-up;
- `info_requested`;
- `resolved`.

#### Scenario: A good escalation with a thin summary
- **WHEN** a judge scores a hand-off where a duplicate-charge dispute went to `billing-support` with the summary
  "customer has a billing issue"
- **THEN** escalation appropriate scores high, context sufficient scores low with a reason naming the missing
  invoice details, and the answer score is unchanged

#### Scenario: A denied hand-off is still judged
- **WHEN** a hand-off was denied because the classification exceeded the destination's ceiling
- **THEN** the judges score whether escalating was appropriate, and context sufficiency is marked not applicable

#### Scenario: Re-asking is shown next to the score
- **WHEN** the destination reported `info_requested` for a hand-off whose context sufficiency scored 4
- **THEN** the turn page shows the score and the `info_requested` event side by side, and the agent's Quality tab
  counts the hand-off under info requested
