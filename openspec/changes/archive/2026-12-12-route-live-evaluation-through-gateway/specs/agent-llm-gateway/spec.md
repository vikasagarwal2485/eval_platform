## ADDED Requirements

### Requirement: The gateway serves the platform's evaluator with its own groups and key
The platform SHALL keep one gateway model group per evaluator model in use, named for the model, created on first use
and routed exactly as an agent's group for the same model reference. It SHALL hold one evaluator key:
- scoped to the evaluator groups only;
- marked as the platform's evaluation traffic;
- stored encrypted and never returned by any API;
- rotatable by an operator.

The control guard SHALL NOT decide evaluation-key calls again, because the platform applied the classification check
before choosing the evaluator. It SHALL still reject the evaluator key on any group outside its scope.

#### Scenario: The evaluator key is scoped
- **WHEN** a request with the evaluator key names an agent's model group instead of an evaluator group
- **THEN** the gateway rejects it

#### Scenario: Rotating the evaluator key
- **WHEN** an operator rotates the evaluator key
- **THEN** a new key is minted and stored, the old key stops working, and the next judge call uses the new key
