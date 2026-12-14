# Spec Delta

## ADDED Requirements

### Requirement: Each routed run records the classifier's version
When a custom-kind classifier reports a version for its heads, every routed run SHALL record it with the classifier
model, on the run and on the `classify` span. A classifier that reports none SHALL be recorded without a version,
never with a guessed one.

#### Scenario: The version is on the run
- **WHEN** a router's local classifier reports version `sha256:ab12...`
- **THEN** the run's routing record and its `classify` span carry that version

### Requirement: The export and agreement report keep the classifier's own opinion
The routed-input export SHALL carry, per dimension:
- the value the router used, with its producer and confidence (as today);
- the classifier's own value and confidence, including a value below its `min_confidence`;
- the shadow's value and confidence, when a shadow ran.

The agreement report SHALL split each dimension's agreement between turns the classifier decided at or above its
`min_confidence` and turns it deferred.

#### Scenario: A deferred value is still exported
- **WHEN** the classifier said intent `qa` at 0.55 and the routing call decided `support`
- **THEN** the export line has the used intent `support`, the classifier's `qa` at 0.55 and the shadow's value
