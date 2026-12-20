# agent-harness-runtime Specification

## Purpose

Runs hosted agents on the platform from their active spec revision: the invocation API, the built-in drivers,
gateway-only model access, hand-offs between hosted agents, and telemetry identical in shape to what externally
run agents already report, so evaluation and monitoring treat hosted and external agents the same.

## Requirements

### Requirement: A hosted agent can be invoked through the platform
The system SHALL let a caller invoke a hosted agent with an input, an optional session id, and an optional
expected answer (reference). The invocation SHALL run the agent's active revision and SHALL return the final
output, the turn id, the session id, the run id and a status of `ok`, `error`, `denied`, `budget_exceeded` or
`timeout`. When no session id is given, the system SHALL create a new one. The system SHALL reject an invocation
with a distinct, clear status when the agent is paused, has no active revision, is not hosted, or when the gateway
is not configured.

#### Scenario: A successful invocation
- **WHEN** a caller invokes an active hosted chatbot agent with an input
- **THEN** the response carries the agent's answer, `status: ok`, and the ids of the turn, session and run

#### Scenario: A paused agent is not invoked
- **WHEN** a caller invokes a paused hosted agent
- **THEN** the request is rejected with a status indicating the agent is paused, and no model is called

#### Scenario: An external agent cannot be invoked
- **WHEN** a caller invokes an agent whose runtime is `external`
- **THEN** the request is rejected, explaining that only hosted agents run on the platform

#### Scenario: A reference answer is carried into evaluation
- **WHEN** a caller invokes a hosted agent with a reference answer
- **THEN** the recorded turn carries that reference, so the platform's reference-based correctness check runs
  exactly as it does for an external agent that sends one

### Requirement: Every model call is made through the gateway with a platform-held credential
The runtime SHALL make every model call through the shared LLM gateway, addressed to the hosted agent's own
task-scoped model group (or its staged candidate group, when invoking a staged revision), authenticated with a
virtual key the platform minted and scoped to that agent's groups. When a slot declares a fallback, the call
SHALL name that slot's fallback group as its only permitted fallback. The runtime SHALL record the concrete model
that actually answered. It SHALL NOT call any provider directly or use any credential held by the spec.

#### Scenario: A call uses the agent's own group
- **WHEN** a hosted agent named `support-bot` makes a call for its `default` slot
- **THEN** the request is addressed to that agent's own `default` group, never another agent's group or a
  provider endpoint

#### Scenario: The concrete model is recorded
- **WHEN** the gateway answers a call with a concrete deployment model
- **THEN** that concrete model, not the group alias, is recorded as the model the call used

#### Scenario: An unreachable primary uses only the declared fallback
- **WHEN** a slot's primary group is unreachable and the slot declares a fallback
- **THEN** the call may be answered by the fallback group and by no other group

#### Scenario: A gateway failure fails the turn visibly
- **WHEN** the gateway rejects or cannot complete a call and no fallback succeeds
- **THEN** the turn ends with status `error` naming the failure, and no direct provider call is attempted

### Requirement: The single_shot driver answers with one model call
A `single_shot` run SHALL make exactly one model call (plus at most one corrective retry when the output policy
requests it). The system prompt SHALL be the agent's skills' instructions, in declared order, followed by its
system prompt, joined by blank lines. With history enabled, the messages SHALL be the system prompt, then the
user and assistant messages of the session's prior successful turns (up to the configured maximum, oldest
dropped first), then the new input. Without history, the messages SHALL be only the system prompt and the input.

#### Scenario: History carries prior successful exchanges only
- **WHEN** a chatbot session has two successful turns and one failed turn, and a third input arrives
- **THEN** the model receives the two successful exchanges in order and not the failed one

#### Scenario: History is bounded
- **WHEN** a session has more prior turns than the configured maximum
- **THEN** only the most recent turns up to that maximum are sent

### Requirement: The pipeline driver runs ordered steps within one turn
A `pipeline` run SHALL execute its steps in declared order within one turn. Each `llm` step SHALL render its
prompt from the input and earlier step outputs, SHALL include the composed system prompt only when the step says
so, and SHALL be recorded as one model-call span carrying the step's kind label (and its thinking text only when
the step records thinking). Each `tool` step SHALL call its connector's tool with its rendered arguments and SHALL
be recorded as one tool span. The turn's output SHALL be the declared output step's output. A failing step SHALL
end the turn with status `error`, and no later step SHALL run.

#### Scenario: Steps see earlier outputs
- **WHEN** a pipeline's `solve` step template references the `plan` step's output
- **THEN** the `solve` prompt contains the text the `plan` step produced in the same turn

#### Scenario: A failed step stops the pipeline
- **WHEN** the second of four steps fails
- **THEN** steps three and four do not run, and the turn ends with status `error` naming the failed step

### Requirement: The router driver classifies, routes through a forced tool call, and acts
A `router` run SHALL: call the classifier endpoint resolved from its classifier slot and record a `classify` tool
span; make one routing model call bound to a `resolve_route` tool that has a required `complexity` argument, with
the spec's routing instructions always present and any agent system prompt appended as additional instructions;
recover a tool call the model wrote as text; and, when no tool call is found, retry with a corrective message up to
the declared maximum attempts, then end the turn in an error. It SHALL add the complexity judgement to the
classification, using a deterministic heuristic when the model omitted or garbled it and recording which source
was used. It SHALL resolve the routing decision through the declared rules or connector tool, record one
`routing` model-call span whose output is the decision, and then: short-circuit (record a `short_circuit` tool
span and output the rule's response); hand off (see the hand-off requirement); or, for an unmatched result, end
the turn in an error without guessing.

#### Scenario: Spam is short-circuited without a further model call
- **WHEN** the classifier reports `spam` above the short-circuit rule's minimum confidence
- **THEN** the turn outputs the rule's canned response, and no model call follows the routing call

#### Scenario: A text-written tool call is recovered
- **WHEN** the routing model writes the `resolve_route` call as text instead of a structured tool call
- **THEN** the call is recovered and routing proceeds without a retry

#### Scenario: A model that never calls the tool fails the turn
- **WHEN** the routing model answers in plain text on every allowed attempt
- **THEN** the turn ends with status `error` explaining that the routing tool was not called

#### Scenario: Missing complexity falls back to the heuristic
- **WHEN** the routing model calls `resolve_route` without a valid `complexity`
- **THEN** the heuristic supplies it, and the classification records its source as the heuristic

#### Scenario: An unmatched classification is an error, never a guess
- **WHEN** no routing rule matches the classification
- **THEN** the turn ends with status `error` and no hand-off or short-circuit happens

### Requirement: A hand-off runs the target hosted agent as its own governed turn
When a router hands off, the system SHALL invoke the hosted agent among the router's hand-off targets whose kind
equals the decision's target kind (`reasoning` when the decision names none), using that agent's own active
revision, identity, model groups, policies and budgets, in a new session, with the router's input. The target's
turn SHALL be recorded under the target agent, never under the router. The router SHALL record a
`handoff_to_<target agent name>` tool span (for example `handoff_to_help-center-qa-hosted`, the agent's registered
name, never its kind) (GenAI `execute_tool` agent-transfer convention) that lasts for the whole hand-off,
names the target's registered name in `gen_ai.transfer.target.name` (mode `return_to_caller`) while
`gen_ai.agent.name` stays the router, has the hand-off signal (kind, intent, domain, band, difficulty) as arguments
and the target's output as result. The target's turn SHALL be traced inside that span, in the router's trace. If the
target fails, the router's turn SHALL also fail, with the span recording the error. The router's run SHALL link to the target's run. Hand-off chains SHALL stop with an error
once they exceed the maximum hand-off depth.

#### Scenario: The target records its own turn
- **WHEN** a hosted router hands a problem to its hosted reasoning target
- **THEN** a turn is recorded under the reasoning agent with its own model-call spans, and the router's turn
  contains one hand-off tool span whose result is the reasoning agent's answer

#### Scenario: The router's trace shows the target's work
- **WHEN** a hosted router hands a request to `help-center-qa-hosted`, which calls its `kb-search` connector
- **THEN** the router's trace has an `execute_tool handoff_to_help-center-qa-hosted` span with `gen_ai.agent.name` the router and
  `gen_ai.transfer.target.name` `help-center-qa-hosted`, and inside it the target's `invoke_agent
  help-center-qa-hosted` span (not marked `gen_ai.agent.invocation.root`) with its `execute_tool kb-search.search` and
  `chat <model>` spans

#### Scenario: A paused target fails the hand-off visibly
- **WHEN** the hand-off target is paused
- **THEN** the router's turn ends with status `error` naming the paused target, and nothing is silently rerouted

#### Scenario: Hand-off depth is bounded
- **WHEN** a hand-off chain would exceed the maximum hand-off depth
- **THEN** the hand-off is refused and the turn ends with status `budget_exceeded`

### Requirement: Hosted turns are recorded through the same contract as external turns
The runtime SHALL record each hosted turn through the platform's existing ingestion path, with the same
`turn.start` fields (input, reference, system prompt) and `turn.end` fields (status, output, error, distinct
models used, token totals, cost, combined thinking text, trace id) an SDK-instrumented agent sends. When tracing
is configured, it SHALL emit the same span tree, following the OpenTelemetry GenAI semantic conventions:
- a root span `invoke_agent <agent>` (`invoke_workflow <agent>` for drivers that declare a workflow) with
  `gen_ai.operation.name`, `gen_ai.agent.name`, `gen_ai.conversation.id` (the session id), the turn id,
  `gen_ai.agent.invocation.root` on a turn that is not nested, and the agent's id and description when known;
- one `chat <model>` child span per model call, with `gen_ai.provider.name` taken from the gateway's provider
  prefix of the concrete model (`ollama_chat/` -> `ollama`, `azure/` -> `azure.ai.openai`, `openai/`, `anthropic/`),
  omitted when the model carries no known prefix;
- one `execute_tool <tool>` child span (kind INTERNAL) per tool call, with `gen_ai.agent.name` the calling agent and
  `gen_ai.tool.type` `function` (a local function such as the router's rule lookup) or `extension` (a connector tool,
  named `<connector>.<tool>` with `control.connector`; a classifier service; a hand-off); a failed call carries
  `error.type`.

It MAY add harness-specific attributes (revision, spec hash, run id), but SHALL NOT rename or remove any attribute
the SDK sets. Live evaluation's sampling, quiet period, self-judging exclusion and
backlog rules SHALL apply to hosted turns unchanged.

#### Scenario: A hosted turn is evaluated like an external one
- **WHEN** a hosted agent's turn ends successfully and the agent has an eligible evaluator configured
- **THEN** the turn is sampled, queued and evaluated exactly as an external agent's turn would be

#### Scenario: The agent's own model never judges its turn
- **WHEN** a hosted turn's calls were answered by a model also listed as an evaluator
- **THEN** that evaluator is ineligible for the turn, decided by the concrete models the turn actually used, where a
  gateway-reported local model (for example `ollama_chat/qwen3:8b`) is the same model as its registry reference
  (`qwen3:8b`)

#### Scenario: Telemetry being off never blocks a turn
- **WHEN** tracing is not configured or the collector is unreachable
- **THEN** the turn still completes and is still recorded and evaluated, just without a span tree

### Requirement: Hosted invocations are bounded in concurrency and time
The system SHALL allow at most one in-flight turn per session (rejecting a concurrent invocation of the same
session with a distinct status), SHALL enforce a per-agent maximum number of concurrent invocations, and SHALL end
a turn with status `timeout` when it exceeds its wall-clock budget, recording it as an error and cancelling any
in-flight model or tool call.

#### Scenario: A concurrent invocation of the same session is rejected
- **WHEN** a second invocation arrives for a session whose previous turn is still running
- **THEN** it is rejected with a status indicating the session is busy, and the running turn is unaffected

#### Scenario: A turn that runs too long times out
- **WHEN** a turn exceeds its wall-clock budget
- **THEN** it ends with status `timeout`, its turn is recorded as an error, and it is not evaluated

### Requirement: A Test console invocation can replace a revision's instructions as test traffic
A hosted agent's invocation SHALL accept an optional system prompt and an optional list of skills. When either is
given, it SHALL replace that part of the chosen revision's `instructions` for that one run. The run SHALL then be
test traffic, even on the active revision: recorded in the run ledger only, never ingested as a live turn or
evaluated. The trace SHALL mark that the instructions were overridden. An unknown skill name SHALL reject the
invocation before any model is called. Live traffic SHALL NOT carry an override.

#### Scenario: Trying another prompt on the active revision
- **WHEN** an operator invokes a hosted chatbot's active revision with the system prompt "You are a pirate." and
  the skill `terse`
- **THEN** the model receives the skill's instructions followed by that prompt, the run is recorded as test traffic
  in the run ledger, and no live turn is created

#### Scenario: An unknown skill rejects the invocation
- **WHEN** the invocation names a skill that is not registered
- **THEN** it is rejected as `unknown_skill` and no model is called
