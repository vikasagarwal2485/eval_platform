## ADDED Requirements

### Requirement: The gateway returns the personal-data types it was told about
When the control plane's decision for an external call names personal-data types, the gateway SHALL return them in
the `x-eval-data-classification-pii-types` response header, comma-separated and sorted. The header SHALL be absent
when there are none. It SHALL never carry a detected value.

#### Scenario: A name in the request
- **WHEN** an external agent's call is classified `confidential` because a `pii` policy found a name
- **THEN** the response carries `x-eval-data-classification-pii-types: person`
