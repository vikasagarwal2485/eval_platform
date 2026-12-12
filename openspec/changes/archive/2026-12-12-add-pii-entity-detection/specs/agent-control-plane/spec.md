## ADDED Requirements

### Requirement: A classification names the personal-data types that raised it
When a `pii` policy raises a request's classification, the decision SHALL record which personal-data types it found
(for example `person`, `address`, `email`), and SHALL NOT record the detected values. The types SHALL appear:
- in the decision ledger's classification reasons;
- on a hosted turn's root span, as `harness.data_classification.pii_types`;
- on an external agent's governed call span and root span, under the same attribute.

A request whose classification came from no `pii` policy SHALL carry no types.

#### Scenario: An external chatbot's trace names the type, not the value
- **WHEN** an external chatbot sends "I am Alberto and i got charged twice in last invoice ABC-202611" and the org's
  `pii-confidential` policy lists `person`
- **THEN** its trace has `harness.data_classification.reasons = agent,policy:pii-confidential` and
  `harness.data_classification.pii_types = person`, and no span, header or ledger row contains "Alberto"

#### Scenario: Hosted and external agree
- **WHEN** a hosted agent and an external agent with the same classification and baseline receive the same request
  containing a name and an email address
- **THEN** both decisions record the types `email,person` and the same level and reasons
