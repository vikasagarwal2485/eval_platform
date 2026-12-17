## ADDED Requirements

### Requirement: The reference router passes each hand-off child its own test grant
When the reference router hands a problem off under a Test console run, it SHALL give the spawned child the test
grant issued for that child, through the child's environment and never on its command line. It SHALL never forward
its own grant to a child. A child for which no grant was issued SHALL receive no grant, and its turn is then live
traffic, as before.

#### Scenario: A child presents its own grant
- **WHEN** a router spawned by the Test console hands off to its reasoning target, and a grant was issued for that
  target
- **THEN** the child's calls and its reported turn carry the child's grant, and the router's grant appears in none
  of them

#### Scenario: A router run from a terminal is unchanged
- **WHEN** the router is run from a terminal without any grant
- **THEN** its children run with no grant, exactly as before
