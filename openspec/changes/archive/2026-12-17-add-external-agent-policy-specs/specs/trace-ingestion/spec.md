# Spec Delta

## ADDED Requirements

### Requirement: An external turn's output is audited against output policies
When an external turn ends, the platform SHALL check its reported output against the org baseline's `output`
policies, then the `output` policies of the governance revision the turn ran under. It SHALL record each finding on
the turn as audit only, with the policy id, source, action and the types and counts found, never the matched text.
- A `redact` finding SHALL replace the matched text in the stored output. Evaluation SHALL judge the stored output.
  The turn SHALL show that its stored output was redacted.
- A `deny` finding SHALL flag the turn as having violated an output policy, and SHALL keep the stored output
  unchanged.

The check SHALL NOT reject the event or delay ingest. The turn's page SHALL state that output findings are audit
only, because the agent's user may already have seen the answer.

#### Scenario: A personal name in an answer is redacted in the store
- **WHEN** `support-agent`'s active revision has an `output` `pii` redaction for `person`, and a turn's reported
  output greets "Maria"
- **THEN** the stored output shows the name replaced, the turn records an audit-only finding for `person` 1, and the
  event is accepted normally

#### Scenario: A denied output is flagged, not blocked
- **WHEN** an `output` `pattern_guard` with action `deny` matches a turn's reported output
- **THEN** the turn is flagged as violating that policy, its output is stored, and the page labels the finding audit
  only

### Requirement: Turns reported under a test grant are test traffic
A turn whose events carry a valid test grant for the reporting agent SHALL be stored as test traffic, with the
governance revision it ran under. Test traffic SHALL NOT be queued for evaluation, SHALL NOT be labelled by the
improvement loop, and SHALL NOT count in the agent's quality, latency, error or governance-status statistics. Events
carrying an invalid or expired grant SHALL be stored as live traffic.

#### Scenario: A test turn is stored apart
- **WHEN** a Test console spawn reports its turn with its valid grant
- **THEN** the turn is stored as test traffic under the staged revision, no evaluation is queued, and the agent's
  live statistics are unchanged
