# external-agent-test-runs Specification

## Purpose

Keeps a ledger of every Test console run of an external agent. Each run is recorded with its input, instructions,
revision and process outcome, and linked to the turns it produced, including a router's hand-off children. The
ledger can be reviewed on the agent's Runs tab, like a hosted agent's run ledger.

## Requirements

### Requirement: Every Test console run of an external agent is recorded
The system SHALL record each Test console run of an external agent as an external test run. The record SHALL hold:
- the actor;
- the revision requested (`live` or `staged`) and the governance revision number it resolved to;
- the input, system prompt and skills;
- the process status (`running`, `ok`, `error`, `timeout`, `spawn_failed` or `abandoned`) and return code;
- the process stderr, truncated to a bounded length;
- the start and end times.

The record SHALL exist, with status `running`, before the agent's script is started. It SHALL be completed when the
script returns or fails. A request rejected before spawning (not eligible, no staged revision, unknown skill, agent
busy) SHALL NOT create a record. Records SHALL be deleted with their agent.

#### Scenario: A staged run is recorded with its instructions
- **WHEN** an operator runs "I am Maria" in the Test console against staged revision 2, with the system prompt
  "Be brief." and the skill `terse`
- **THEN** an external test run exists with the operator as actor, requested revision `staged`, governance
  revision 2, that input, prompt and skill, and status `ok` once the script exits 0

#### Scenario: A failed spawn keeps its reason
- **WHEN** the script of a Test console run exits with code 1 and writes an error to stderr
- **THEN** the run is recorded with status `error`, return code 1 and the stderr text

#### Scenario: A run interrupted by a restart is closed
- **WHEN** the backend restarts while a run is `running`, and the run is older than the agent's spawn timeout
- **THEN** the run is marked `abandoned` with an end time, and is never left `running`

### Requirement: A live-revision run without overrides is live traffic
A Test console run of an external agent's live revision with no system prompt and no skills SHALL be recorded as
live traffic, like a hosted agent's Live console turn. Its turns, and its hand-off children's, SHALL:
- appear in the agents' live feeds and live conversation lists;
- be evaluated and counted in live statistics;
- still belong to the run.

A run of the staged revision, or any run with a system prompt or skills, SHALL be test traffic. The run SHALL record
which traffic it was. A grant for a live run SHALL never select a staged revision.

#### Scenario: A live run shows in the Live feed
- **WHEN** an operator runs support-agent's live revision from the Test console with no system prompt or skills
- **THEN** the run is recorded as `live` traffic, and its turn is shown on the agent's Live tab, queued for
  evaluation and listed in the run

#### Scenario: Trying a prompt on the live revision stays a test
- **WHEN** the same run is made with the system prompt "Be brief."
- **THEN** the run and its turn are test traffic, and nothing is evaluated

### Requirement: A run's turns are the turns reported under its grants
Every test grant SHALL belong to exactly one external test run. A turn reported under a valid grant SHALL record
that grant. The turns of a run SHALL be exactly the turns recorded under its grants, whatever their start time. A
turn reported without a grant, or under an invalid one, SHALL belong to no run.

#### Scenario: A live turn reported during a run is not part of it
- **WHEN** a Test console run is in progress and the same agent reports a live turn from a terminal-run instance
- **THEN** the run lists only its own test turn, and the live turn belongs to no run

### Requirement: A router's run covers its hand-off children
For a Test console run of an external router, the system SHALL issue one test grant per hand-off target its flavor
can use. Each grant SHALL be bound to that target agent and its active revision, SHALL carry the run's traffic, and
SHALL belong to the same run. Each grant SHALL expire with the router's spawn and be revoked when it returns. A child
turn reported under such a grant SHALL have the run's traffic: under a test run it is never evaluated, labelled or
counted in live statistics. It SHALL be part of the router's run as a hand-off turn naming the child agent.

#### Scenario: A routed hand-off stays in the test
- **WHEN** a test-traffic Test console run of `classifier-router-agent` hands the problem off to `discovery-agent`
- **THEN** the run lists the router's turn and a hand-off turn of `discovery-agent`; that turn is test traffic, no
  evaluation is queued for it, and its decisions record the grant as valid

#### Scenario: A child's grant does not open the child's staged revision
- **WHEN** the hand-off target has a staged governance revision during a router's Test console run
- **THEN** the child's calls are decided under its active revision

### Requirement: Test runs can be listed and opened
The system SHALL list an agent's external test runs, newest first and paginated. Each run SHALL include its status,
requested and resolved revision, actor, start and end, number of turns, and a summary over its turns:
- model calls, tool calls and tokens;
- control-plane decision counts by outcome (`allow`, `redact`, `deny`, and the rest).

Opening one run SHALL return its full record and, per turn:
- the agent;
- whether it is the agent's own turn or a hand-off;
- status, answer and output findings;
- every control-plane decision, with the revision and the grant result;
- the trace id.

Running a test SHALL return the new run's id. Asking for another agent's run SHALL be not found.

#### Scenario: The list summarises a redacting run
- **WHEN** a run made 3 model calls that were each redacted and 2 allowed tool calls, using 1,200 tokens
- **THEN** its list entry shows 3 model calls, 2 tool calls, 1,200 tokens, `redact` 3 and `allow` 2

#### Scenario: Another agent's run is not found
- **WHEN** a client requests run R of agent A under agent B's path
- **THEN** the response is not found

### Requirement: External agents have a Runs tab
An external agent's page SHALL have a Runs tab that lists its test runs with the summary above. Opening a run SHALL
show:
- the run's input, system prompt and skills;
- the process outcome, with stderr when present;
- for each turn: the answer, the audit-only output findings, its decisions and its trace.

A link of the form `?tab=runs&run=<id>` SHALL open that run directly. Each Test console result SHALL link to its
run.

#### Scenario: Reviewing a staged test after leaving the page
- **WHEN** an operator runs a staged test, navigates away, and later opens the agent's Runs tab
- **THEN** the run is listed with revision `staged · 2`, and opening it shows the turn's `redact` decisions and its
  trace

#### Scenario: Opening a run from a link
- **WHEN** the operator follows `/agents/18?tab=runs&run=<id>`
- **THEN** the Runs tab is selected and that run is open
