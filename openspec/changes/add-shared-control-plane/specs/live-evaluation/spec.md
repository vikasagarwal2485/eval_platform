# Spec Delta

## ADDED Requirements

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
