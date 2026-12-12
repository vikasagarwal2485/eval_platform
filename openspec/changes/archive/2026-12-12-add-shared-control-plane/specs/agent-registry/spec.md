# Spec Delta

## ADDED Requirements

### Requirement: An external agent carries its governance settings
An external agent SHALL have:
- a data classification (default `internal`);
- an enforcement mode (`enforce` or `monitor`; default `enforce` for a new registration, never below the org
  minimum);
- per declared model, an optional policy fallback model;
- a connector allowlist (default empty).

Each can be set at registration and changed in the agent's settings. Each policy fallback SHALL be validated like a
declared model and synced to its own gateway model group. Every change to these settings SHALL be recorded in the
audit log with the actor, and the values before and after.

#### Scenario: Registering a governed external agent
- **WHEN** a team registers an external chatbot with classification `internal`, enforcement `enforce`, an Azure
  `default` model with a local policy fallback, and the `kb-search` connector
- **THEN** the agent is created with those settings, both models get gateway groups, its gateway credential covers
  both, and the registration is audited

#### Scenario: Setting an agent below the org minimum is refused
- **WHEN** the org minimum external enforcement is `enforce` and an operator sets an agent to `monitor`
- **THEN** the change is refused, naming the org minimum

#### Scenario: Existing external agents are enforced from the start
- **WHEN** the control plane is introduced on a platform with external agents already registered
- **THEN** each becomes `internal` and `enforce`, and that change is audited

### Requirement: The agents list shows each agent's governance status
The agents list and each agent's page SHALL show the agent's governance status, and an agent's page SHALL list its
control-plane decisions.

#### Scenario: An ungoverned agent stands out
- **WHEN** an external agent has an `ungoverned` turn this week
- **THEN** the agents list shows it as `ungoverned`, and its page names the turn and why it was ungoverned
