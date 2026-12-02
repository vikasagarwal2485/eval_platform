## ADDED Requirements

### Requirement: Local entity recognition is local information
Classifying a request from local information only SHALL allow name and address detection that runs inside the
platform's own process. It SHALL NOT allow a call to any model service, gateway, provider or other process over the
network. The detector SHALL be ready before the platform accepts requests, so no request waits for it to load.

#### Scenario: A name raises an internal agent's request
- **WHEN** an `internal` agent whose org baseline has a `pii` input policy with types including `person` and
  `classify_as: confidential` receives "I am Alberto and i got charged twice in last invoice ABC-202611"
- **THEN** the request is classified `confidential` with the reason naming that policy, before any model is called,
  and without any network call to classify it

#### Scenario: The same request on a confidential agent
- **WHEN** a `confidential` agent with the same baseline receives the same request
- **THEN** the request is `confidential` with two reasons: `agent` and the policy

### Requirement: A failed entity detection counts as personal data
When name or address detection fails on a request (an error or a timeout), a `pii` policy that lists `person` or
`address` SHALL treat the request as containing personal data of those types: it raises the classification, and in
`deny` mode it denies. The failure SHALL be recorded with the decision. A redacting policy that cannot detect SHALL
deny the text rather than pass it unredacted.

#### Scenario: The detector errors
- **WHEN** name detection raises an error while classifying a request for an `internal` agent with
  `pii-confidential` (types including `person`, `classify_as: confidential`)
- **THEN** the request is classified `confidential`, and the decision records that detection failed
