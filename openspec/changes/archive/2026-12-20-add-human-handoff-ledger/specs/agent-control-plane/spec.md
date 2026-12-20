# Spec Delta

## MODIFIED Requirements

### Requirement: Every decision is recorded and explainable
The control plane SHALL record every model, tool, route and human hand-off decision of both runtimes, and every
person's reply to a hand-off, with:
- the agent, runtime, turn and session;
- the model, provider or tool, or for a hand-off the destination and channel;
- the decision (and, in monitor mode, the would-decision);
- the classification and every reason for it;
- the policies applied, each with its source (`org` or `agent`), the baseline version and the enforcement mode;
- for a hand-off, the personal-data types released and withheld, each with its basis (destination, agent or org
  policy), and never their values;
- for a reply, the destination, the conversation and turn it joined, and the personal-data types redacted from the
  stored copy;
- for an external agent, the governance revision the decision was made under, and whether a test grant selected
  it or was rejected.

An operator SHALL be able to list an agent's decisions, filtered by kind (`model`, `tool`, `route`, `handoff`, `handoff_reply`),
decision, classification and time, and see why each was made.

#### Scenario: An operator explains a refusal
- **WHEN** an operator opens a refused call of an external agent
- **THEN** it shows the classification `confidential` from policy `pii-confidential`, the disallowed provider, the
  baseline version, the governance revision, and that no fallback was declared

#### Scenario: A decision names the revision and the grant
- **WHEN** an operator opens a decision made during a Test console run against staged revision 3
- **THEN** it shows revision 3 and that a valid test grant selected it

#### Scenario: An operator answers the audit question
- **WHEN** an operator lists an agent's `handoff` decisions for last month
- **THEN** each row shows the destination, the decision, the released and withheld personal-data types and the
  turn, so it is clear which personal data went to which destination
