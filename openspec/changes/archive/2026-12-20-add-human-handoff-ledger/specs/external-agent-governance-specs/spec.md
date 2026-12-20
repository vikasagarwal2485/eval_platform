# Spec Delta

## ADDED Requirements

### Requirement: An external agent's governance spec may declare how it escalates to a person
An ExternalAgentSpec MAY declare an `escalation` block with:
- `destinations`: the org-baseline destination ids the agent may hand off to;
- `release`: the personal-data types the agent may release unredacted.

The block SHALL be validated as for hosted specs. An agent of kind `router` SHALL NOT declare it: a router
coordinates, and the agent it hands off to decides whether to escalate. It SHALL follow the same draft, staged, active lifecycle as the
rest of the revision, and changes to it SHALL be audited.

The hand-off decision SHALL be enforced, since the platform decides before the agent delivers. Delivery itself
SHALL be shown as "reported by the agent" on the Harness tab and the turn page, stating that the platform cannot
verify what the agent delivered.

#### Scenario: A staged revision adds a destination
- **WHEN** an operator stages a revision that adds `fraud-desk` to `escalation.destinations` and runs a Test
  console turn under its test grant
- **THEN** a hand-off to `fraud-desk` in that turn is decided under the staged revision, while live traffic still
  denies it

#### Scenario: Delivery is labelled as reported
- **WHEN** an operator opens an external agent's hand-off
- **THEN** its delivery is labelled "reported by the agent", with the reason

#### Scenario: An external router may not escalate
- **WHEN** a governance revision of an external agent of kind `router` declares an `escalation` block
- **THEN** the revision is rejected at `escalation` with `escalation_on_router`
