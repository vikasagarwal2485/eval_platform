## ADDED Requirements

### Requirement: A Test console invocation can replace a revision's instructions as test traffic
A hosted agent's invocation SHALL accept an optional system prompt and an optional list of skills. When either is
given, it SHALL replace that part of the chosen revision's `instructions` for that one run. The run SHALL then be
test traffic, even on the active revision: recorded in the run ledger only, never ingested as a live turn or
evaluated. The trace SHALL mark that the instructions were overridden. An unknown skill name SHALL reject the
invocation before any model is called. Live traffic SHALL NOT carry an override.

#### Scenario: Trying another prompt on the active revision
- **WHEN** an operator invokes a hosted chatbot's active revision with the system prompt "You are a pirate." and
  the skill `terse`
- **THEN** the model receives the skill's instructions followed by that prompt, the run is recorded as test traffic
  in the run ledger, and no live turn is created

#### Scenario: An unknown skill rejects the invocation
- **WHEN** the invocation names a skill that is not registered
- **THEN** it is rejected as `unknown_skill` and no model is called
