# Spec Delta

## ADDED Requirements

### Requirement: A spawned agent receives its credentials through the environment
When the playground spawns an agent, every credential it passes (the agent's ingest token, its gateway credential,
and any hand-off target's credentials) SHALL be passed through the child process's environment and SHALL NOT appear
in its command-line arguments. The spawned agent's model calls SHALL go through the gateway under the control plane,
like any other run of that agent.

#### Scenario: No credential on the spawn's command line
- **WHEN** the playground spawns a router agent with chatbot and reasoning hand-off targets
- **THEN** the spawned process's arguments contain no token or gateway credential, and the router's and its
  children's calls are recorded as control-plane decisions
