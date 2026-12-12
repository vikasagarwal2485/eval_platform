# reference-tiered-agents Specification

## Purpose

Ships a reference "default agent" pattern - a router that emits a difficulty signal and hands off to tiered
chatbot and reasoning agents - that teams copy and adapt, without changing any existing reference agent.

## Requirements

### Requirement: A reference default router emits difficulty
The platform SHALL ship a reference spec `default-router-agent` that classifies and routes like the existing
reference router, emits a difficulty score for every routed input, and hands single-step inputs to a tiered
chatbot target and multi-step inputs to a tiered reasoning target. It SHALL validate against the published
`harness/v1` schema and SHALL be registered by the existing seeding command, idempotently.

#### Scenario: Seeding registers the default router pattern
- **WHEN** an operator runs the harness seeding command twice
- **THEN** `default-router-agent` and its two tiered targets exist exactly once each, alongside the unchanged
  existing reference agents

#### Scenario: Shape and tier are decided separately
- **WHEN** the default router receives a short factual question and, separately, a multi-step maths problem
- **THEN** the first is handed to the tiered chatbot with a low difficulty, the second to the tiered reasoning
  agent with a high difficulty, and each target chooses its own tiers

### Requirement: Reference tiered targets use local models
The reference tiered specs SHALL declare only local models, so they run with no cloud provider registered:
- the chatbot's `default` slot tiered `low` `qwen2.5:0.5b`, `medium` `qwen3:8b` and `high` `gemma4:e4b`;
- the reasoning pipeline's `reasoning` slot tiered `low` `qwen2.5:0.5b`, `medium` `qwen3:8b` and `high` `gemma4:e4b`,
  with `classification`
  (`qwen2.5:0.5b`) and `generation` (`qwen3:8b`) untiered.

Each SHALL declare a tiering objective with a quality floor and a per-turn cost ceiling. A team adds a cloud tier by
revision. Should a tiered reference spec name a tier on the `azure-openai` provider, the seeding command SHALL leave
that tier out, with a reported note, when the provider is not registered or its data sharing is not acknowledged.
The seeding command SHALL NOT acknowledge data sharing on the operator's behalf.

#### Scenario: Seeding registers the tiered targets as declared
- **WHEN** the seeding command runs with no cloud provider registered
- **THEN** the tiered chatbot and reasoning agents are registered with exactly their declared local tiers, and no
  tier is reported as left out

#### Scenario: Seeding never acknowledges data sharing
- **WHEN** an `azure-openai` provider is registered and the seeding command runs
- **THEN** no acknowledgment is recorded on any tiered agent

#### Scenario: A cloud tier is added by revision once acknowledged
- **WHEN** an operator acknowledges `azure-openai` for the tiered chatbot and creates a revision moving its `high`
  tier onto it
- **THEN** the revision is created with that tier on the Azure model

### Requirement: Existing reference agents are untouched
This change SHALL NOT modify any file under `agents/`, the six existing reference specs, or their parity cases.

#### Scenario: The parity suite is unchanged
- **WHEN** the existing parity suite runs after this change
- **THEN** every existing case passes without modification
