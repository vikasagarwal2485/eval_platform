# agent-harness-governance Specification

## Purpose

Controls how hosted agent definitions change over time: immutable revisions, a reviewable path from draft to
production with an optional evaluation gate, one-step rollback, and a complete record of what ran under which
revision and who changed what.

## Requirements

### Requirement: Spec revisions are immutable and numbered
Every change to a hosted agent's spec SHALL create a new revision, numbered sequentially per agent and storing the
full spec, its content hash, its author, an optional note and its creation time. A stored revision's spec SHALL
never be modified. Submitting a spec whose content hash equals the agent's latest revision SHALL NOT create a new
revision. A revision SHALL be in exactly one of the states `draft`, `staged`, `active` or `retired`, and each agent
SHALL have at most one `active` and at most one `staged` revision.

#### Scenario: Editing creates a revision
- **WHEN** an operator saves a changed spec for a hosted agent
- **THEN** a new draft revision with the next number is created, and earlier revisions are unchanged

#### Scenario: An unchanged save is a no-op
- **WHEN** an operator saves a spec whose content hash equals the latest revision's
- **THEN** no revision is created, and the response identifies the existing revision

#### Scenario: A profile cannot change across revisions
- **WHEN** a new revision declares a different profile from the agent's registered kind
- **THEN** it is rejected, since an agent's kind is fixed at registration

### Requirement: A draft can be staged and tested on its own models
The system SHALL let an operator stage a draft revision. Staging SHALL sync candidate gateway model groups for any
slot whose model differs from the active revision's, SHALL re-mint the agent's scoped key to include them, and
SHALL make the staged revision invocable in test mode. Test-mode invocations SHALL run the staged revision with
its candidate groups and its own policies, SHALL be recorded as runs marked as tests, and SHALL NOT be recorded as
the agent's live turns or evaluated. Staging another draft SHALL replace the staged revision. Unstaging SHALL
remove its candidate groups.

#### Scenario: A staged revision answers with its new model
- **WHEN** a draft changes the `default` slot's model and is staged
- **THEN** test-mode invocations are answered by the new model through a candidate group, while live invocations
  keep using the active revision's model

#### Scenario: Test runs do not pollute live metrics
- **WHEN** an operator runs ten test-mode invocations of a staged revision
- **THEN** none of them appear as the agent's live turns, in its quality metrics or in its evaluation queue

### Requirement: Activating a revision's models requires the agent's data-sharing acknowledgments
Before a revision is staged, promoted or rolled back to, the system SHALL check every model that revision names -
each slot's model and fallback, and every tier of a tiered slot - against the agent's data-sharing
acknowledgments, exactly as registration does: a model of a hosted provider that is not acknowledged for this agent
SHALL reject the action with a distinct `ack_required` error naming the provider, before any gateway group is
synced, key minted, gate started or revision state changed. Models of local, `ollama`-kind and `custom`-kind
providers SHALL need no acknowledgment. The staging, promotion and rollback requests SHALL accept acknowledgments,
which are recorded on the agent and audited. Creating a draft revision SHALL NOT require acknowledgments, since a
draft sends no data anywhere. A promotion completed later by a passing evaluation gate SHALL be checked again.

#### Scenario: Staging a cloud model without acknowledgment is rejected
- **WHEN** an operator stages a draft whose `default` slot names a model of a hosted provider not acknowledged for
  the agent
- **THEN** the request fails with `ack_required` naming that provider, the revision stays a draft, and no candidate
  group is synced and no key is minted

#### Scenario: Acknowledging with the action
- **WHEN** the operator repeats the staging request acknowledging that provider
- **THEN** the revision is staged, the acknowledgment is recorded on the agent and the audit log records it

#### Scenario: A gated promotion is checked before its gate starts
- **WHEN** a draft with an evaluation gate names an unacknowledged hosted provider and is promoted
- **THEN** the promotion is rejected with `ack_required` and no gate starts

### Requirement: Promotion can be gated on an evaluation suite
Promoting a revision SHALL make it the agent's active revision and retire the previously active one. On promotion
the agent's declared models and hand-off targets SHALL be updated from the new revision, triggering the existing
gateway sync and key re-mint. When the revision's governance section or the org baseline requires an evaluation
gate, promotion SHALL first replay the named test suite's cases (optionally filtered by category) against the
staged revision in test mode, compute the deterministic reference-correctness result for each case that has an
expected answer, and promote only if the pass rate meets the required minimum. The gate's per-case results and
its verdict SHALL be stored on the revision. A gate SHALL NOT run model calls while a benchmark run is actively
measuring; it SHALL wait.

#### Scenario: A failing gate blocks promotion
- **WHEN** a revision's gate requires a pass rate of at least 0.8 and its suite replay passes 6 of 10 cases
- **THEN** the revision is not promoted, the active revision is unchanged, and the gate result with per-case
  outcomes is stored on the revision

#### Scenario: A passing gate promotes
- **WHEN** the gate's pass rate meets the minimum
- **THEN** the revision becomes active, the previous one is retired, and the agent's declared models now match the
  new revision

#### Scenario: A gate waits for a measuring benchmark
- **WHEN** a gate is requested while a benchmark run is measuring
- **THEN** the gate reports that it is waiting, and starts its replay only after measurement ends

### Requirement: Rollback reactivates a previous revision in one step
The system SHALL let an operator roll back to any retired revision that was previously active, making it active
again without requiring an evaluation gate, unless the org baseline requires gates on rollback. Rollback SHALL
re-sync gateway groups and the scoped key exactly as promotion does.

#### Scenario: Rolling back after a bad release
- **WHEN** an operator rolls back from revision 5 to revision 4
- **THEN** revision 4 is active, revision 5 is retired, and the next invocation runs revision 4's spec and models

### Requirement: Every hosted run is recorded in a run ledger
The system SHALL record one run per hosted invocation (including hand-off child runs and gate and test runs) with
the agent, the revision and its content hash, the turn and session ids, the parent run (for a hand-off), whether
it was live, test or gate traffic, its status, its usage (model calls, tool calls, tokens, cost, duration), its
policy decisions and its timestamps. Each live turn SHALL be traceable to exactly one run and revision.

#### Scenario: A turn can be traced to the spec that produced it
- **WHEN** an operator opens a hosted agent's turn
- **THEN** the run, the revision number and the content hash that produced it are visible

#### Scenario: A hand-off chain is navigable
- **WHEN** a router run hands off to a reasoning agent
- **THEN** the router's run links to the reasoning agent's run, and the reverse link exists too

### Requirement: Control-plane changes are audited
The system SHALL append an audit event for every creation, staging, unstaging, promotion, gate verdict and
rollback of a revision; every connector creation, update, enabling, disabling and deletion; every org baseline
change; and every hosted agent registration, pause, resume and deletion. Each event SHALL carry a timestamp, the
actor (as identified by the request, or `unknown`), the action, the target and a details object containing no
secret values. Audit events SHALL be append-only through the API and listable with filters by target and time
range.

#### Scenario: A promotion is audited
- **WHEN** an operator promotes revision 3 of an agent
- **THEN** an audit event records the promotion, the actor, the agent, the revision and the gate verdict

#### Scenario: The audit log cannot be edited through the API
- **WHEN** a client attempts to modify or delete an audit event through any API
- **THEN** no such operation exists
