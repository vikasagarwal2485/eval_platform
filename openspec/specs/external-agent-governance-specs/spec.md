# external-agent-governance-specs Specification

## Purpose

Gives each external agent a versioned governance spec - its data classification, enforcement mode, policy fallbacks,
allowed connectors, agent policies and per-turn budgets - that moves through the same draft, staged and active
lifecycle as a hosted spec, is tested in the Test console before promotion, and is enforced by the shared control
plane on every call the platform sits on.

## Requirements

### Requirement: An external agent's governance is a versioned spec
Each external agent SHALL have a governance spec containing exactly:
- a data classification (`public`, `internal`, `confidential` or `restricted`);
- an enforcement mode (`enforce` or `monitor`);
- per declared model key, an optional policy fallback model;
- the connectors it may use;
- an ordered list of policies, using the same policy types, fields and validation as a hosted spec's `policies`;
- optional per-turn budgets: maximum model calls, maximum tool calls, maximum total tokens and maximum cost.

The spec SHALL NOT contain declared models, hand-off agents, evaluators or the agent's kind. Those stay in the
agent's settings.

#### Scenario: A governance spec with a request policy
- **WHEN** an operator saves a governance spec for `support-agent` with classification `internal`, enforcement
  `enforce`, connector `kb-search` and a `pii` policy `request-pii` on hooks `pre_model` and `pre_tool` with action
  `redact`
- **THEN** the spec is accepted and stored as a new draft revision

#### Scenario: Declared models are not part of the spec
- **WHEN** an operator submits a governance spec that includes `declared_models`
- **THEN** it is rejected, naming the unknown field

### Requirement: A governance spec is validated against the org baseline and the agent
Saving a governance spec SHALL be rejected, naming each problem, when:
- the enforcement mode is below the org baseline's minimum for external agents;
- a connector is not registered or not allowed by the org baseline;
- a policy fallback names a key the agent does not declare, or a model that fails declared-model validation;
- a budget exceeds the org baseline's cap for it;
- a policy names a hook its type does not support;
- a policy names `post_model`, which is not enforced for external agents;
- a `pii` policy lists `person` or `address` and the platform cannot run name and address detection.

A policy on the `output` hook SHALL be accepted and marked audit only.

#### Scenario: A budget above the org cap
- **WHEN** the org caps model calls at 50 per turn and a governance spec declares 80
- **THEN** the spec is rejected, naming the budget and the cap

#### Scenario: A post-model policy is refused with the reason
- **WHEN** a governance spec declares a `pii` policy on `post_model`
- **THEN** it is rejected, stating that `post_model` is not enforced for external agents

#### Scenario: An output policy is accepted as audit only
- **WHEN** a governance spec declares a `pii` policy on `output` with action `redact`
- **THEN** it is accepted, and the editor and the stored revision mark that policy audit only

### Requirement: Governance spec revisions follow the draft, staged, active lifecycle
Every change to an external agent's governance spec SHALL create a new immutable revision, numbered sequentially per
agent, storing the full spec, its content hash, its author, an optional note and its creation time. Saving a spec
identical to the latest revision SHALL NOT create a new one. An agent SHALL have at most one active and at most one
staged revision.

An operator SHALL be able to:
- stage a draft;
- unstage a staged revision;
- promote a staged revision, making it active and retiring the previously active one;
- roll back to a retired revision that was previously active.

Promotion and rollback SHALL take effect for the agent's next call. No evaluation gate SHALL be required.

#### Scenario: Promoting a staged revision
- **WHEN** revision 2 of `support-agent` is staged and an operator promotes it
- **THEN** revision 2 becomes active, revision 1 is retired, and the agent's next model call is decided under
  revision 2

#### Scenario: Rolling back
- **WHEN** revision 2 is active and an operator rolls back to revision 1
- **THEN** revision 1 is active again, revision 2 is retired, and the rollback is audited

#### Scenario: An unchanged spec creates no revision
- **WHEN** an operator saves a spec identical to the latest revision
- **THEN** no new revision is created and the existing one is returned

### Requirement: Policy fallback models of a revision are available when it is used
Staging a revision SHALL sync a gateway model group for every policy fallback that differs from the active revision.
It SHALL also let the agent's gateway credential use those groups, so a test run under the staged revision can be
substituted to them. Promotion SHALL make the staged revision's fallback groups the agent's live ones. Activating a
revision whose fallback model is on a provider needing a data-sharing acknowledgment SHALL require that
acknowledgment, as for a hosted revision.

#### Scenario: A new fallback is usable in a staged test
- **WHEN** revision 2 adds a local policy fallback for `default` and is staged
- **THEN** a test run under revision 2 whose `default` provider is not allowed for its classification is
  substituted to that fallback

### Requirement: Governance spec changes are audited
Every creation, staging, unstaging, promotion and rollback of an external agent's governance revision SHALL be
recorded in the audit log, with the actor, the agent, the revision number and its content hash.

#### Scenario: Who changed the policies
- **WHEN** an operator promotes revision 3 of an external agent
- **THEN** the audit log shows the promotion with the operator, the agent, revision 3 and its hash

### Requirement: Each hook is either enforced or audit only, and is shown as such
For an external agent, the platform SHALL treat each hook as follows:

| Hook | Where | Effect |
|---|---|---|
| `input` | each model call through the gateway; each catalog route | enforced |
| `pre_model` | each model call through the gateway | enforced |
| `pre_tool`, `post_tool` | each connector tool call through the platform | enforced |
| `output` | the final answer, when the turn is reported | audit only |

The governance spec editor, each revision's view and each turn's page SHALL label `output` policies and their
findings "audit only", stating that the platform cannot stop the user from seeing the answer.

#### Scenario: The editor explains an audit-only policy
- **WHEN** an operator adds an `output` policy to an external agent's governance spec
- **THEN** the editor shows that policy as audit only, with the reason

### Requirement: The Harness tab replaces Data governance in Agent settings
An external agent's page SHALL have a Harness tab, holding its governance spec (kind `ExternalAgentSpec`; a document
with the earlier kind `ExternalGovernanceSpec` SHALL still be read and stored under the new kind), that shows:
- the active and staged revisions and the revision history;
- a diff between any two revisions;
- an editor that saves a new draft;
- the stage, unstage, promote and rollback actions.

Agent settings SHALL no longer show or accept the data classification, enforcement mode, policy fallbacks or connector
allowlist of an external agent. Registration SHALL still accept them and create revision 1 from them.

#### Scenario: Settings no longer edit governance
- **WHEN** a client sends an external agent's settings update containing `connector_allowlist`
- **THEN** the update is rejected, stating that governance is changed through the agent's governance spec

#### Scenario: Registration creates revision 1
- **WHEN** a team registers an external agent with classification `confidential` and the `kb-search` connector
- **THEN** the agent has an active revision 1 with those settings and no agent policies, and the registration is
  audited

### Requirement: The Test console runs an external agent against its live or staged revision
An external agent that is playground-eligible SHALL have a Test console. It SHALL spawn the agent's real script with
a given input, against the agent's active revision or, when one exists, its staged revision. It SHALL show:
- the resulting turn;
- every control-plane decision of that turn, with the revision it was made under;
- every policy finding, including audit-only `output` findings.

#### Scenario: Trying a staged redaction policy
- **WHEN** an operator runs "I am Maria, mail me at maria@xyz.com" in the Test console against a staged revision
  with a `pre_model` `pii` redaction
- **THEN** the turn's model-call decision is `redact` under the staged revision, naming the policy and the types
  `email` and `person`

### Requirement: A staged revision is used only under a platform-issued test grant
A test spawn against a staged revision SHALL receive a test grant issued by the platform for that agent and that
revision. The grant SHALL expire when the spawn ends or after the spawn timeout, whichever comes first. A model,
tool, route or ingest call SHALL be decided under the staged revision only when it carries a valid, unexpired grant
for the calling agent. Every other call SHALL be decided under the active revision. A call carrying an invalid,
expired or foreign grant SHALL be decided under the active revision, and the decision SHALL record that the grant
was rejected.

#### Scenario: An agent cannot choose its staged spec
- **WHEN** an external agent sends a call claiming test mode without a valid grant, while its staged revision is
  looser than its active one
- **THEN** the call is decided under the active revision, and the decision records the rejected grant

#### Scenario: A grant ends with its spawn
- **WHEN** a test spawn finishes and the same grant is presented again
- **THEN** the call is decided under the active revision

### Requirement: Test turns are test traffic
A turn reported under a valid test grant SHALL be recorded as test traffic, with the revision it ran under. The one
exception is a grant issued for a Test console run of the live revision with no system prompt or skills override.
That grant marks the run's turns as live traffic (see `external-agent-test-runs`). Test traffic SHALL NOT be:
- evaluated;
- labelled by the improvement loop;
- counted in quality, latency or error statistics;
- shown in the live feed.

It SHALL be listed in the Test console and on the agent's page when test traffic is selected.

#### Scenario: A test turn is not evaluated
- **WHEN** a Test console run of an external agent's staged revision finishes
- **THEN** its turn is marked test traffic under the staged revision, and no evaluation is queued for it

### Requirement: Existing external agents start from an equivalent revision 1
When this capability is introduced, every existing external agent SHALL get an active revision 1 whose data
classification, enforcement mode, policy fallbacks and connectors equal its settings at that moment, with no agent
policies and no budgets. The migration SHALL be audited, and no external agent's decisions SHALL change because of
it.

#### Scenario: Upgrading keeps behaviour
- **WHEN** the platform is upgraded with `support-agent` at classification `internal`, enforcement `enforce` and
  connector `kb-search`
- **THEN** `support-agent` has an active revision 1 with exactly those settings, and its next call gets the same
  decision as before the upgrade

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
