# Spec Delta

## ADDED Requirements

### Requirement: Each tier of a tiered slot is synced to its own gateway group
For a hosted agent with a tiered slot, the platform SHALL sync each declared tier to its own gateway model group
named `<agent-slug>__<slot>__<tier>` (and that tier's fallback, if any, to its own fallback group), with the same
credential handling, failure reporting and never-blocks-saving behaviour as any other declared model. The agent's
scoped virtual key SHALL cover every tier group of its active revision (and of its staged revision's candidate
groups). A tier removed by a promotion or rollback SHALL have its groups deleted and dropped from the key, exactly
as a removed declared model is today. An untiered slot SHALL keep its existing group name.

#### Scenario: Three tiers, three groups, one key
- **WHEN** a hosted agent named `support-bot` is registered with a `reasoning` slot tiered `low`, `medium`, `high`
- **THEN** the gateway has groups `support-bot__reasoning__low`, `support-bot__reasoning__medium` and
  `support-bot__reasoning__high`, and the agent's scoped key is allowed all three

#### Scenario: A tier removed on promotion is cleaned up
- **WHEN** a revision without the `high` tier is promoted over one that had it
- **THEN** `support-bot__reasoning__high` is deleted from the gateway and the re-minted key no longer covers it
