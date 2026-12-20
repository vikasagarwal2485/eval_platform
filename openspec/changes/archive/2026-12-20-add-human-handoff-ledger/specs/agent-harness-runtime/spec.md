## MODIFIED Requirements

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
