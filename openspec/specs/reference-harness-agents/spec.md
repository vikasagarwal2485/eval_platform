# reference-harness-agents Specification

## Purpose

Ships config-first spec equivalents of the repository's reference agents, plus examples for the remaining
profiles, and proves through an automated parity suite that a hosted spec reproduces the behaviour of the
corresponding script agent, which itself stays untouched.

## Requirements

### Requirement: Reference specs exist for the three script agents
The repository SHALL ship spec files equivalent to the reference chatbot, reasoning and classifier-router agents.
Each SHALL carry the same prompt text, call sequence, model-slot names, span kind labels and workflow name as its
script, and the router's spec SHALL resolve routes through the existing routing-mapping server registered as a
connector. No file under the repository's `agents/` directory SHALL be changed by this capability.

#### Scenario: The reasoning spec mirrors the script's pipeline
- **WHEN** the reference reasoning spec is read
- **THEN** it declares a `classify`, `plan`, `solve`, `verify` pipeline over slots `classification`,
  `reasoning`, `generation` and `reasoning`, with the script's prompt texts, the system prompt applied to plan,
  solve and verify only, thinking recorded for those three only, and workflow name `reasoning-pipeline`

#### Scenario: The router spec reuses the existing routing tool
- **WHEN** the reference router spec is run
- **THEN** its routing decisions come from the existing routing-mapping server's `resolve_route` tool reading
  the existing rules file, with no copy of that server or its rules

#### Scenario: The script agents are untouched
- **WHEN** this change is complete
- **THEN** no file under `agents/` differs from before the change, and the existing agent test suite passes
  unchanged

### Requirement: A golden parity suite proves behavioural equivalence
The test suite SHALL drive each script agent and its reference spec with the same input against the same faked
model, classifier and tool responses. For each pair it SHALL assert equality of: the `turn.start` fields; the
`turn.end` status, output, error presence, distinct models, token totals and thinking text; the ordered sequence
of spans (name, kind label, model, tool name and arguments); and the final output. Ids, timestamps and
harness-only attributes SHALL be excluded from comparison. The parity suite SHALL cover at least: a chatbot
single turn and a multi-turn session; a reasoning run with and without a system prompt and skills; a reasoning run
with a reference answer; a reasoning run whose call fails; and router short-circuit, chatbot hand-off, reasoning
hand-off, text-recovered tool call, corrective retry, heuristic complexity, unmatched route and missing-target
cases.

#### Scenario: A parity divergence fails the build
- **WHEN** a change to the harness alters the order or kind label of a reasoning spec's model calls
- **THEN** the parity test for the reasoning agent fails, naming the first diverging span

#### Scenario: Documented deviations are explicit
- **WHEN** a hosted spec intentionally differs from its script (the chatbot's call goes through the gateway rather
  than directly to the local model server, so its recorded model is the gateway-reported concrete model)
- **THEN** the parity suite asserts the deviation explicitly, rather than excluding the field silently, and asserts
  that evaluator eligibility for the turn is the same for both

### Requirement: Examples cover the remaining profiles
The repository SHALL ship example specs for a `classification` agent (a label set enforced by an output-schema
policy), a `generation` agent (single-shot, with PII redaction on its output) and a `qa` agent (a pipeline that
retrieves through a connector and then answers from the retrieved context). It SHALL also ship a minimal reference
knowledge-base MCP connector that searches a folder of documents by keyword, so the Q&A example runs end to end
without any external service.

#### Scenario: The Q&A example answers from retrieved context
- **WHEN** the Q&A example is invoked with a question that a document in the reference knowledge base answers
- **THEN** the turn shows a retrieval tool span returning that document's passage, followed by one model-call span
  whose prompt contains the passage

#### Scenario: The classification example rejects an out-of-set label
- **WHEN** the classification example's model answers with a label outside its set on both the first attempt and
  the corrective retry
- **THEN** the turn ends with status `denied`, naming the output-schema policy
