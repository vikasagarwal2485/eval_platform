# Spec Delta

## MODIFIED Requirements

### Requirement: A playground-eligible agent's gateway virtual key is minted and kept in sync
When an agent is marked playground-eligible (`agent-playground`), or is registered as a hosted
agent (`agent-harness-runtime`), the system SHALL mint a gateway virtual key scoped to exactly that
agent's own currently-synced model groups (primary and fallback, plus, for a hosted agent with a
staged revision, that revision's candidate groups), store it for later spawn or invocation use, and
re-mint it whenever those synced groups change, so the stored key never grants access to a group
the agent no longer declares, nor lacks access to one it just gained.

#### Scenario: Marking an agent eligible mints its first key
- **WHEN** an agent with already-synced model groups is marked playground-eligible
- **THEN** the system mints a gateway virtual key allow-listing exactly that agent's current
  primary and fallback groups and stores it

#### Scenario: Registering a hosted agent mints its first key
- **WHEN** a hosted agent is registered and its model groups are synced
- **THEN** the system mints a gateway virtual key allow-listing exactly that agent's primary and
  fallback groups and stores it, without the agent being playground-eligible

#### Scenario: Staging and unstaging a revision re-mints the key
- **WHEN** a hosted agent's revision is staged with candidate groups, or later unstaged, promoted or
  replaced
- **THEN** the stored key is re-minted to allow-list exactly the agent's current primary, fallback
  and candidate groups

#### Scenario: A changed declared model re-mints the key before next use
- **WHEN** a playground-eligible or hosted agent's declared models change, adding, removing or
  altering a task's gateway group
- **THEN** the system re-mints the stored virtual key to allow-list the updated set of groups,
  discarding the previous key's value

#### Scenario: A non-eligible agent never gets a key minted
- **WHEN** an agent is neither playground-eligible nor hosted
- **THEN** the system never calls the gateway's key-minting endpoint on its behalf, and an operator
  wishing to run it manually continues to mint and manage its virtual key by hand, exactly as
  before this change

#### Scenario: A minting failure is reported, not silently swallowed
- **WHEN** the gateway is unreachable or rejects a key-minting attempt for a playground-eligible or
  hosted agent
- **THEN** the triggering request (marking eligible, registering, staging, promoting, or the
  declared-model change) still succeeds, and the response reports that key minting did not succeed,
  mirroring how a model-group sync failure is already reported without blocking the request; a
  hosted agent with no valid key reports that state, and its invocations fail with a clear error
  until a key is minted

#### Scenario: Explicit rotation re-mints and discards the previous key
- **WHEN** the user explicitly requests credential rotation for a playground-eligible or hosted
  agent
- **THEN** the system mints a new virtual key scoped to its current groups and discards the
  previous key's value, the same way an ingest-token rotation invalidates the previous token
