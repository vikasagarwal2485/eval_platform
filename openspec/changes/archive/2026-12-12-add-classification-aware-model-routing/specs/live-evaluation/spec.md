# Spec Delta

## ADDED Requirements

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
