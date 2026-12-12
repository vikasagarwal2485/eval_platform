# agent-harness-policies Specification

## Purpose

Enforces deterministic, declarative guardrails and budgets on every hosted agent turn at fixed hook points, with an
org-wide baseline that individual agents cannot weaken, and records every non-trivial policy decision so behaviour
is auditable.

## Requirements

### Requirement: Policies run at six fixed hook points
The runtime SHALL evaluate policies at exactly these hook points: `input` (before the turn's first call),
`pre_model` (before each model call, over the outgoing messages), `post_model` (after each model call, over its
output), `pre_tool` (before each tool call, over its name and arguments), `post_tool` (after each tool call, over
its result) and `output` (over the final output, before it is recorded and returned). Each policy SHALL declare the
hook points it applies to, and SHALL be rejected at validation if it names a hook point its type does not support.

#### Scenario: An input policy runs before any model call
- **WHEN** an `input` policy denies a turn
- **THEN** no model or tool is called for that turn

#### Scenario: An output policy sees the final output
- **WHEN** an `output` policy redacts text in the final output
- **THEN** the caller receives, and the recorded turn stores, the redacted output

### Requirement: Policy decisions are allow, deny or redact, and deny overrides
Each policy evaluation SHALL produce `allow`, `deny` (with a reason) or `redact` (a transformed payload with a
reason). At each hook point the system SHALL evaluate the org baseline's policies first, then the agent's, in
declared order. Each redaction SHALL apply to the payload the next policy sees. Any `deny` SHALL stop the turn,
regardless of how many other policies allowed it. A denied turn SHALL be recorded with status `denied`, as an
error turn naming the denying policy, and SHALL NOT be evaluated.

#### Scenario: One deny outweighs any number of allows
- **WHEN** three policies allow a model output and one denies it
- **THEN** the turn ends with status `denied`, naming the denying policy

#### Scenario: Redactions compose in order
- **WHEN** two `output` policies each redact a different pattern
- **THEN** the final output has both patterns redacted

#### Scenario: A denied turn is visible but not evaluated
- **WHEN** a turn is denied
- **THEN** it appears in the agent's turn list as an error with the denying policy named, and no evaluation is
  queued for it

### Requirement: Built-in policy types
The system SHALL provide these policy types:
- `input_length`: deny an input over a maximum character count (`input` only).
- `pattern_guard`: deny or redact text matching configured regular expressions (any text hook).
- `pii`: detect email addresses, phone numbers, payment card numbers, IP addresses and national-ID-shaped numbers,
  and either redact them with a typed placeholder or deny (any text hook).
- `output_schema`: require the output to be one of a declared label set, compared case-insensitively after
  trimming and normalized to the declared spelling, or to be JSON matching a declared schema. On failure it either
  denies or makes one corrective retry before denying (`post_model` and `output`).

Each policy SHALL have an id unique within its spec or baseline, so decisions can name it.

#### Scenario: A classification label is normalized
- **WHEN** a classification agent with labels `[billing, technical, other]` outputs ` Billing\n`
- **THEN** the output is accepted and recorded as `billing`

#### Scenario: An invalid label gets one corrective retry
- **WHEN** an `output_schema` policy with retry enabled sees the output `maybe billing?`
- **THEN** the model is asked once more to answer with one of the labels, and the turn is denied if the retry also
  fails

#### Scenario: PII is redacted with a typed placeholder
- **WHEN** a `pii` policy in redact mode sees an email address in an output
- **THEN** the address is replaced with a placeholder naming its type (email), and the decision is recorded

### Requirement: Budgets bound every turn
A spec SHALL be able to declare per-turn budgets for the maximum number of model calls, maximum tool calls, maximum
total tokens, maximum cost, maximum wall-clock time and maximum hand-off depth, with platform defaults applying
when omitted. The runtime SHALL check each budget before the call that would exceed it and SHALL end the turn
with status `budget_exceeded` naming the exhausted budget. Token and cost budgets SHALL also be checked after each
call against actual usage.

#### Scenario: A model-call budget stops a run before the extra call
- **WHEN** a pipeline with five `llm` steps runs under a budget of four model calls
- **THEN** the fifth call is never made, and the turn ends with status `budget_exceeded` naming the model-call
  budget

#### Scenario: A cost budget is checked against actual usage
- **WHEN** a call's actual cost pushes the turn over its cost budget
- **THEN** no further call is made, and the turn ends with status `budget_exceeded` naming the cost budget

### Requirement: An org baseline policy constrains every hosted agent
The system SHALL maintain one versioned org baseline containing: policies applied to every hosted agent before its
own; the set of policy ids every agent must keep (required policies); budget caps; the connectors agents may use;
and, per data classification, the model providers agents may use. A spec SHALL be rejected if it exceeds a cap,
names a disallowed connector or provider, or disables a required policy. Changing the baseline SHALL be recorded
in the audit log and SHALL apply to subsequent turns of every hosted agent. The system SHALL report which active
revisions the new baseline would make invalid.

#### Scenario: An agent cannot exceed an org cap
- **WHEN** the org baseline caps model calls at 10 and a spec declares 20
- **THEN** the spec is rejected, naming the cap

#### Scenario: A restricted agent cannot use a disallowed provider
- **WHEN** the baseline allows only local providers for `restricted` data, and a `restricted` spec declares a model
  from an enterprise provider
- **THEN** the spec is rejected, naming the slot and the disallowed provider

#### Scenario: Tightening the baseline reports affected agents
- **WHEN** an operator lowers a budget cap below what some active revisions declare
- **THEN** the change is saved, those revisions are listed as out of compliance, and their turns are bounded by the
  new cap from then on

### Requirement: Every non-allow decision is recorded
The system SHALL record, on the hosted run, every `deny` and `redact` decision and every budget stop, each with
its hook point, policy id, source (org or agent), reason and timestamp, and SHALL keep per-turn counts of
evaluated policies. Recorded decisions SHALL NOT contain the redacted original text.

#### Scenario: A redaction is auditable without leaking the original
- **WHEN** a `pii` policy redacts a phone number
- **THEN** the run records a `redact` decision with the policy id, hook and type of data, and the original number
  appears nowhere in the record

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
