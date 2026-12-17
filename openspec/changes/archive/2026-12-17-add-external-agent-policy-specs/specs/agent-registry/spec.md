# Spec Delta

## MODIFIED Requirements

### Requirement: An external agent carries its governance settings
An external agent SHALL have:
- a data classification (default `internal`);
- an enforcement mode (`enforce` or `monitor`; default `enforce` for a new registration, never below the org
  minimum);
- per declared model, an optional policy fallback model;
- a connector allowlist (default empty).

These SHALL be held in the agent's versioned governance spec (`external-agent-governance-specs`), together with its
agent policies and per-turn budgets. Each can be set at registration, which creates the agent's active revision 1.
Afterwards they SHALL be changed only by creating and promoting a new governance revision, never by an agent
settings update. Each policy fallback SHALL be validated like a declared model and synced to its own gateway model
group. Registration and every revision lifecycle step SHALL be recorded in the audit log with the actor.

#### Scenario: Registering a governed external agent
- **WHEN** a team registers an external chatbot with classification `internal`, enforcement `enforce`, an Azure
  `default` model with a local policy fallback, and the `kb-search` connector
- **THEN** the agent is created with an active governance revision 1 holding those settings, both models get gateway
  groups, its gateway credential covers both, and the registration is audited

#### Scenario: Setting an agent below the org minimum is refused
- **WHEN** the org minimum external enforcement is `enforce` and an operator saves a governance revision with
  enforcement `monitor`
- **THEN** the revision is refused, naming the org minimum

#### Scenario: Existing external agents are enforced from the start
- **WHEN** the control plane is introduced on a platform with external agents already registered
- **THEN** each becomes `internal` and `enforce`, and that change is audited

#### Scenario: Governance is not changed through settings
- **WHEN** a client updates an external agent's settings with a new data classification
- **THEN** the update is rejected, stating that governance is changed through the agent's governance spec, and the
  agent's classification is unchanged
