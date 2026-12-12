# agent-harness-tier-learning Specification

## Purpose

Learns, from measured quality and cost, which tier each tiered slot of a hosted agent should use for each
difficulty, against a quality floor and a hard per-turn cost ceiling, and delivers the result as a reviewable
draft revision rather than changing a running agent.

## Requirements

### Requirement: A spec can declare its tiering objective
A spec with at least one tiered slot SHALL accept a tiering objective: a quality floor (a target evaluation score
in [0, 1]) and a per-turn cost ceiling in USD. Either MAY be omitted; with no floor, recommendations SHALL pick the
cheapest tier within the ceiling; with no ceiling, the cheapest tier meeting the floor. The org baseline's per-turn
cost cap, when set, SHALL bound the ceiling exactly as the baseline bounds other budgets.

#### Scenario: The org cap bounds the spec's ceiling
- **WHEN** a spec declares a ceiling of $0.05 and the org baseline caps per-turn cost at $0.02
- **THEN** the effective ceiling used by the runtime and by recommendations is $0.02

### Requirement: A tier sweep measures every tier on the same inputs
A user SHALL be able to run a tier sweep for a tiered agent's revision over a test suite: each case is replayed
in test mode once per declared tier, forcing that tier. Each output SHALL be scored deterministically exactly as
the evaluation gate scores cases when the case is deterministically scorable, and otherwise by the agent's
configured evaluators with its live rubric, exactly as a live turn is evaluated; the score's method SHALL be
recorded. A case scorable by neither SHALL be reported as unscored and excluded. Before starting, the system SHALL report the number of calls and an estimated cost per tier, and SHALL refuse a
sweep whose estimate exceeds a user-confirmed budget. A sweep SHALL record per case and tier the score, the cost,
the latency and the difficulty the router or estimator would have produced for that case. Sweep runs SHALL never
appear as live traffic, never be evaluated as live turns and never change the agent's revisions.

#### Scenario: A sweep over three tiers
- **WHEN** a user sweeps a 20-case suite for an agent with `low`, `medium` and `high` tiers
- **THEN** 60 test-mode runs are recorded, each with its forced tier, score, cost, latency and difficulty, and the
  agent's live turns and revisions are unchanged

#### Scenario: The estimate is shown and enforced
- **WHEN** a sweep's estimated cost exceeds the budget the user confirmed
- **THEN** the sweep does not start and the estimate is reported per tier

### Requirement: Live evaluated turns are reported alongside the sweep and flag divergence
The tier analysis SHALL include, for an agent's live turns that were evaluated, the observed score, cost and
latency grouped by slot, used tier and difficulty bucket, with the number of observations in each cell; cells
below a minimum observation count SHALL be marked insufficient. Recommendations SHALL be computed from sweep
measurements, which compare tiers on identical inputs; live observations SHALL NOT change a recommendation. For
each cell with sufficient live observations whose live score is below the quality floor while the sweep
recommends that cell's tier, the analysis SHALL report a live-divergence finding. Live cost observations SHALL be
used for a tier's per-turn cost when they are sufficient, and the pricing estimate otherwise.

#### Scenario: A thinly observed cell is marked insufficient
- **WHEN** a bucket has 3 live observations on `high` and the minimum is 10
- **THEN** that cell is reported as insufficient and produces no finding

#### Scenario: Live quality below the floor is flagged
- **WHEN** the sweep recommends `medium` for a bucket, and 40 live turns on `medium` in that bucket average 0.66
  against a 0.80 floor
- **THEN** the recommendation is still `medium` and a live-divergence finding reports the live average, the
  observation count and the floor

### Requirement: Recommendations meet the floor within the hard ceiling, and report misses
For each tiered slot and each difficulty bucket, the analysis SHALL recommend the cheapest tier whose measured
score meets the quality floor and whose measured per-turn cost is within the ceiling. When no tier meets both,
the analysis SHALL recommend the best-scoring tier within the ceiling and SHALL report a floor-unmet finding
naming the slot, the bucket, the best score achievable within the ceiling, and the cheapest tier that meets the
floor with its cost. The ceiling SHALL never be exceeded by a recommendation. The analysis SHALL then derive the
slot's thresholds and default tier from the bucket recommendations.

#### Scenario: The cheapest passing tier is chosen
- **WHEN** for one bucket `low` scores 0.72, `medium` 0.83 at $0, `high` 0.91 at $0.03, the floor is 0.80 and
  the ceiling $0.02
- **THEN** the recommendation for that bucket is `medium`

#### Scenario: A floor miss is reported, not hidden
- **WHEN** for the hardest bucket `medium` scores 0.68 and only `high` (0.89, $0.03) meets the 0.80 floor, with
  a $0.02 ceiling
- **THEN** that bucket is recommended `medium`, and a floor-unmet finding states that 0.80 needs `high` at $0.03
  per turn while the best within $0.02 is 0.68

### Requirement: A recommendation is applied only as a draft revision
Applying a recommendation SHALL create a new draft revision of the agent whose spec differs from the source
revision only in the recommended thresholds and default tiers, with a note referencing the analysis. It SHALL
NOT stage, promote or alter any revision, and SHALL be audited with the analysis id and its findings. The draft
then follows the existing stage, gate and promote flow. No tier policy SHALL ever change at runtime from learned
data.

#### Scenario: Applying creates a draft only
- **WHEN** a user applies a recommendation for an agent whose active revision is 4
- **THEN** draft revision 5 is created with the new thresholds, revision 4 stays active, and the audit log
  records the analysis and its floor-unmet findings

#### Scenario: Live behaviour changes only on promotion
- **WHEN** the draft from an applied recommendation has not been promoted
- **THEN** live invocations keep selecting tiers with revision 4's thresholds
