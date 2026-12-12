# agent-harness-model-tiers Specification

## Purpose

Lets a hosted agent declare low / medium / high model tiers per model slot and choose one tier per call at
runtime from an up-front difficulty signal, within a hard per-turn cost ceiling, recording every choice so its
quality and cost can be measured.

## Requirements

### Requirement: A model slot can declare tiers
A `harness/v1` spec SHALL accept, for any model slot, either a model reference (today's form, meaning one fixed
model) or a tiered slot declaring two or more of the tiers `low`, `medium` and `high`, each a model reference in
any form a slot accepts today (including a fallback and parameters), plus a `default` tier and difficulty
thresholds. Validation SHALL reject a tiered slot whose `default` names an undeclared tier, whose thresholds are
not non-decreasing within (0, 1], or whose thresholds do not match its declared tiers (one threshold between each
adjacent pair of declared tiers). A threshold of 1 makes the tiers above it unreachable by difficulty while still
declared (reachable by a forced tier); equal adjacent thresholds make the tier between them unreachable likewise. Every tier model SHALL be checked by every validation
rule that applies to a slot's model today, including the org baseline's allowed providers for the spec's data
classification. A spec that declares no tiered slot SHALL validate, hash and behave exactly as it does today.

#### Scenario: A tiered slot is accepted
- **WHEN** a spec declares `reasoning` with tiers `low: qwen2.5:7b`, `medium: qwen3:8b`,
  `high: @azure-main/gpt-5`, `default: medium` and thresholds `[0.35, 0.75]`
- **THEN** the spec validates and its declared models include all three tier models

#### Scenario: A threshold of 1 keeps a tier declared but unreachable
- **WHEN** a slot declares `low`, `medium`, `high` with thresholds `[0.4, 1.0]` and a run has difficulty 0.95
- **THEN** the spec validates and the call uses `medium`

#### Scenario: Mismatched thresholds are rejected
- **WHEN** a tiered slot declares three tiers but only one threshold
- **THEN** validation fails with an error at that slot's path naming the expected number of thresholds

#### Scenario: A slot whose every tier the data classification forbids is rejected
- **WHEN** an agent's data classification is `confidential`, the org baseline does not allow the Azure provider
  for `confidential`, and every tier of a slot is an Azure model with no policy fallback
- **THEN** validation fails at each tier's path, exactly as it would for an untiered slot naming that model. A
  forbidden tier is accepted when another tier of its slot, or the slot's policy fallback, is allowed: the runtime
  then skips it for requests it may not serve (`add-classification-aware-model-routing`).

#### Scenario: An untiered spec is unchanged
- **WHEN** an existing reference spec with only plain model references is validated and hashed
- **THEN** its validation report and content hash are identical to those before this change

### Requirement: The router can pass a difficulty signal to its hand-off target
A router driver configured to emit difficulty SHALL obtain a difficulty score in [0, 1] for each routed input -
from its routing call when that call reports one, otherwise from the platform heuristic - and SHALL pass the
score and its source (`routing_llm` or `heuristic`) to the hand-off target together with the input. The router
SHALL NOT choose, name or constrain the target's models. A router not configured to emit difficulty SHALL behave
exactly as it does today, including the parity of the reference router with its script.

#### Scenario: The signal reaches the child
- **WHEN** a difficulty-emitting router hands an input off with a routing-call difficulty of 0.62
- **THEN** the child run receives difficulty 0.62 with source `routing_llm`, and the router's routing span
  records the same score and source

#### Scenario: A garbled score falls back to the heuristic
- **WHEN** the routing call omits the difficulty or reports a value outside [0, 1]
- **THEN** the heuristic's score is used and its source is recorded as `heuristic`

#### Scenario: The reference router is unaffected
- **WHEN** the existing reference router spec (which does not emit difficulty) handles any parity case
- **THEN** its recorded events, spans and outputs are identical to those before this change

### Requirement: The agent that owns the models selects a tier per call
For each call to a tiered slot, the runtime SHALL select that slot's tier from the run's difficulty: the lowest
tier whose upper threshold exceeds the difficulty, or the highest tier reachable by difficulty when none does. When the run has no difficulty, the runtime SHALL use the
score of the spec's difficulty-estimator step if it declares one, and the slot's `default` tier otherwise. The
call SHALL be made through the selected tier's gateway group. A difficulty received from a router SHALL take
precedence over the agent's own estimator. Untiered slots SHALL be called exactly as today.

#### Scenario: Difficulty maps to tiers by threshold
- **WHEN** a slot has thresholds `[0.35, 0.75]` and runs receive difficulties 0.2, 0.5 and 0.9
- **THEN** the calls use the `low`, `medium` and `high` tiers respectively

#### Scenario: Direct invocation uses the default tier
- **WHEN** a tiered agent with no estimator step is invoked directly, with no difficulty
- **THEN** each tiered slot uses its `default` tier and the source is recorded as `default`

#### Scenario: Different slots choose independently
- **WHEN** a reasoning pipeline's `classification` slot is a pinned model and its `reasoning` slot is tiered
- **THEN** the pinned slot always calls its one model, while the tiered slot's tier follows the difficulty

### Requirement: The per-turn cost ceiling is never exceeded by tier selection
When a spec declares a per-turn cost ceiling, before each call to a tiered slot the runtime SHALL estimate the
selected tier's call cost from the platform's model pricing and SHALL step down to the next lower declared tier
while that estimate exceeds the ceiling's remaining amount for the turn. When even the lowest tier exceeds it,
the turn SHALL end with status `budget_exceeded`, exactly as an exhausted cost budget ends a turn today. Every
step-down SHALL be recorded with the originally selected tier and the reason. The ceiling SHALL be applied in
addition to, never instead of, the spec's and org baseline's existing cost budgets; the effective ceiling is the
lower of the two when both apply.

#### Scenario: An expensive tier is stepped down
- **WHEN** difficulty selects `high`, its estimated call cost is $0.03, the turn has $0.02 of ceiling remaining
  and `medium` is a local model priced at $0
- **THEN** the call is made on `medium`, and the span records selected tier `high`, used tier `medium`, reason
  `cost_ceiling`

#### Scenario: Nothing fits the ceiling
- **WHEN** every declared tier's estimated cost exceeds the remaining ceiling
- **THEN** no model is called and the turn ends `budget_exceeded`

### Requirement: Every tier choice is recorded
Each call to a tiered slot SHALL record, on its span and in the run ledger, the slot, the selected tier, the tier
actually used, the difficulty and its source (`router`, `estimator`, `default`) and any step-down reason. The
attributes SHALL be additive to the span's existing attributes, so existing evaluation, monitoring and trace
views continue to work unchanged. The concrete model recorded for the call SHALL be the model the gateway
reports, as today.

#### Scenario: A tiered call is fully described
- **WHEN** a run's reasoning step is called on tier `medium` for difficulty 0.5 received from a router
- **THEN** the span and run ledger show slot `reasoning`, selected `medium`, used `medium`, difficulty 0.5,
  source `router`, and the turn's recorded models include the medium tier's model

### Requirement: Test-mode replays can force a tier
A test-mode invocation SHALL accept an optional forced tier that overrides difficulty-based selection for every
tiered slot of that run (still subject to the cost ceiling), and an optional forced difficulty. Forced values
SHALL be recorded as the source `forced`. Live invocations SHALL reject both options.

#### Scenario: A forced tier in test mode
- **WHEN** a test-mode invocation forces tier `high`
- **THEN** every tiered slot calls its `high` tier, recorded with source `forced`

#### Scenario: Live traffic cannot force a tier
- **WHEN** a live invocation passes a forced tier
- **THEN** the request is rejected and no model is called
