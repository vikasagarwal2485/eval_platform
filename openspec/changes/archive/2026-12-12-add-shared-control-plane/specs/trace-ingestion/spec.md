# Spec Delta

## ADDED Requirements

### Requirement: Each turn records whether its model calls were governed
When a turn ends, the platform SHALL compare the number of model calls the turn reports with the control-plane
decisions recorded for that agent and turn, and record the turn's governance:

| Governance | When |
|---|---|
| `none` | no model calls |
| `governed` | every reported call was decided |
| `partial` | some were not |
| `ungoverned` | calls were reported but none was decided |

A turn event that does not report its call count SHALL be treated as having calls when it names any model. Ingest
SHALL accept the turn either way; governance is recorded, never a reason to reject the events.

#### Scenario: A direct call shows up on the turn
- **WHEN** an external agent's turn reports one model call and the control plane has no decision for that turn
- **THEN** the turn is ingested and evaluated as usual, and is recorded as `ungoverned`

#### Scenario: A fully governed turn
- **WHEN** a turn reports three model calls and the control plane decided three calls for that turn
- **THEN** the turn is recorded as `governed`
