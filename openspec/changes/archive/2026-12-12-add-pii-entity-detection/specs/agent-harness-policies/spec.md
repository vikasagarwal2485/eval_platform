## ADDED Requirements

### Requirement: The pii policy detects personal names and postal addresses
The `pii` policy SHALL accept two more types:
- `person`: a personal name;
- `address`: a postal address, i.e. a street address or a postcode.

Each SHALL work with every `pii` action (`redact`, `deny`, `classify`) and at every hook point the policy supports.
A redacted name SHALL be replaced with `[REDACTED_PERSON]` and a redacted address with `[REDACTED_ADDRESS]`.

Detection SHALL be contextual:
- a city, region or country named on its own SHALL NOT count as an address;
- the name of a product, organisation or place SHALL NOT count as a person.

An email address, payment card or other pattern-based type already found SHALL NOT also be reported as a name or
address.

#### Scenario: A customer's name in a support request
- **WHEN** a `pii` input policy with types `[person]` sees "I am Alberto and i got charged twice in last invoice
  ABC-202611 and not refunded"
- **THEN** it detects one `person`, and in redact mode the text becomes "I am [REDACTED_PERSON] and i got charged
  twice in last invoice ABC-202611 and not refunded"

#### Scenario: A street address
- **WHEN** a `pii` policy with types `[address]` sees "please ship it to 221B Baker Street, London NW1 6XE"
- **THEN** it detects the address, and in redact mode the street and postcode are replaced with
  `[REDACTED_ADDRESS]`

#### Scenario: A city alone is not an address
- **WHEN** the same policy sees "What is the weather in London today?"
- **THEN** it detects nothing

#### Scenario: A product name is not a person
- **WHEN** a `pii` policy with types `[person]` sees "How do I reset my password in Acme Cloud Console?"
- **THEN** it detects nothing

### Requirement: Name and address detection is opt-in
The default types of a `pii` policy SHALL remain `email`, `phone`, `card`, `ip` and `national_id`. A policy SHALL
detect names or addresses only when its `types` list `person` or `address`. No existing policy SHALL change behavior
when this capability is installed.

#### Scenario: An existing policy is unchanged
- **WHEN** a `pii` output policy with default types redacts an answer that mentions a person by name
- **THEN** the name is left unchanged, exactly as before this capability existed

### Requirement: A policy that needs entity detection is rejected when it is unavailable
Saving an agent spec or an org baseline whose `pii` policy lists `person` or `address` SHALL be rejected at
validation, naming the missing component, when the platform cannot run name and address detection. Such a policy
SHALL never be accepted and then silently detect nothing.

#### Scenario: The detector is not installed
- **WHEN** an operator saves an org baseline adding `person` to `pii-confidential` on a platform without the entity
  model installed
- **THEN** the save is refused with an error naming the missing model and how to install it, and the baseline
  version is unchanged
