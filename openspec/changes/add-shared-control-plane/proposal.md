# Proposal

## Why

The platform enforces its rules only for hosted agents. Every hosted model, tool and classifier call goes through
`RunContext`, which classifies the request, checks the org baseline's `allowed_providers`, and applies policies,
budgets and the shared task catalog. External agents get none of this:

- **Direct model calls.** `agents/chatbot.py` calls Ollama directly (`POST {ollama_url}/api/chat`). The reasoning
  agent's `--model` bypasses the gateway.
- **No data governance.** A request holding personal data can reach any provider an external agent's code calls.
  The platform only learns of it from the turn events afterwards.
- **No shared task catalog.** The external router resolves routes from its own `routes.yaml` over MCP, not from the
  catalog hosted routers use.
- **Credentials on the command line.** The external router passes child agents' tokens and gateway keys as
  arguments.

The decision brief "Hosted vs external agents" (https://claude.ai/artifact/Ey34Y9CoBGM495Z3zkiWA5) recommends
hosted-first, with external agents as governed exceptions, under **one shared control plane**. Its top-ranked
investment is gateway-level enforcement for external agents, because without it "an external agent can send
confidential data anywhere".

The organisational model it describes is the target:
- the **platform team** provides the control plane;
- one team builds **hosted agents**;
- specialised teams build **external agents** in the frameworks they need.

All three must live under the same rules. This change builds that control plane.

## What Changes

- **A shared control-plane decision service** (`app/control/`). It decides, for one model call, tool call or route:
  - the request's data classification (agent level, caller label, `classify_as` policies, parent);
  - whether the provider is allowed, and if not, the policy fallback or a refusal;
  - org `pii` and `pattern_guard` policies on outgoing messages (deny, redact, classify);
  - per-turn budgets (LLM calls, tokens, cost).

  The hosted runtime is refactored to call this same service, so both runtimes run one implementation.
- **A gateway guard.** A LiteLLM callback in `gateway/` runs before every routed request made with an external
  agent's key. It asks the decision service and then applies the answer: allow, substitute the fallback group,
  redact the messages, or refuse with a reason. It fails closed when the service is unreachable. Hosted keys are
  marked as already enforced by the harness and are not checked twice.
- **Governance settings for external agents.** Each has a data classification and an enforcement mode:
  - `enforce`: decisions apply;
  - `monitor`: decisions are recorded as "would deny" but not applied.

  It also has inline `policy_fallback` models and a connector allowlist. Every change is audited. New registrations
  default to `enforce`, and **existing external agents migrate straight to `enforce`**: the operator confirmed that
  no external agent is running, so there is no traffic to observe first. `monitor` stays available for agents
  onboarded later. The org baseline sets a floor (`min_external_enforcement`), shipped as `enforce`.
- **A governance status per external agent**, shown in the UI and the API:
  - **governed:** every model call went through the guard;
  - **monitored:** the agent is in `monitor` mode (only if an operator sets it);
  - **ungoverned:** turns report model calls the control plane never saw (a direct provider call), or a router
    handed off without a catalog route.
- **Shared task catalog routing for external routers** through `POST /api/control/v1/route`. It uses the same
  catalog, guards, intents, `kind_map` and difficulty producers as hosted catalog routers, and returns the
  decision and the request's classification. The org baseline gains `require_catalog_routing` for router-kind
  agents of both runtimes.
- **Shared connectors for external agents** through `POST /api/control/v1/connectors/{name}/tools/{tool}`, with
  the per-agent allowlist, the org `allowed_connectors`, injected credentials and an audit record. No connector
  credential reaches the agent.
- **A control decision ledger** of every model, tool and route decision for both runtimes. It records the
  classification, reasons, provider, policies, baseline version and enforcement mode. An agent's Governance tab
  and the audit log show it.
- **Live evaluation gates external turns** by their recorded classification, as it already does for hosted turns.
- **The agent SDK gains a governed client.** `AgentClient.models()` returns an OpenAI-compatible client pointed at
  the gateway, which sends the turn and classification headers. The SDK also gains `route()` and `tool()`.
- **The reference agents use it:**
  - **BREAKING:** `chatbot.py` calls models only through the gateway; `--ollama-url` is removed.
  - **BREAKING:** the reasoning agent's direct `--model` mode is removed.
  - The router routes through the shared catalog by default; `--routing rules` keeps the parity path.
  - Child credentials move from arguments to the environment.
- **Deployment guidance:** provider credentials only in the gateway, and Ollama and classifier endpoints reachable
  only from the gateway and the platform. Reconciliation catches what the network does not.
- **After implementation, the decision brief is updated** to reflect what the control plane now enforces for
  external agents.

## Capabilities

### New Capabilities
- `agent-control-plane`: the shared decision service and its rules:
  - classification, provider checks, policy fallbacks, policies and per-turn budgets for model calls from both
    runtimes;
  - enforcement modes, the decision ledger and governance status;
  - catalog routing and connector tool calls for external agents.

### Modified Capabilities
- `agent-llm-gateway`: every routed request made with an external agent's key is checked by the control plane
  before it is sent, failing closed.
- `agent-registry`: external agents carry a data classification, an enforcement mode, policy fallbacks and a
  connector allowlist, all audited, and show a governance status.
- `trace-ingestion`: each ingested turn records how many of its model calls the control plane saw, and a turn
  reporting calls it never saw is marked ungoverned.
- `live-evaluation`: an external agent's turn is never sent to an evaluator its classification does not allow.
- `reference-agents`:
  - the reference chatbot answers only through the gateway;
  - the reference router resolves routes from the shared task catalog;
  - neither reference agent calls a provider directly.
- `agent-playground`: a spawned agent receives its credentials through the environment, never as arguments.

## Impact

- **Backend:**
  - **New module:** `app/control/`, holding the decision service, ledger and governance status.
  - **Moved:** the classification, provider-check and policy code moves from `app/harness/` into it, and
    `RunContext` calls it.
  - **New endpoints:** `/api/control/v1/{decide,route,connectors}` and governance endpoints.
  - **Changed:** registry fields, migration 0026 (control decisions, external governance settings), ingest
    reconciliation and the evaluation gate.
- **Gateway:**
  - a new `gateway/control_guard.py`, registered as a LiteLLM callback in `config.yaml`;
  - new `EVAL_CONTROL_URL` and `EVAL_CONTROL_TOKEN` settings;
  - every virtual key is minted or updated with metadata (`agent_id`, `runtime`). Existing keys get it on migration.
- **Agents:** `eval_agent_sdk` (governed client, `route`, `tool`), and `chatbot.py`, `reasoning_agent.py` and
  `classifier_router_agent.py` with their tests. **Breaking** for anyone running the reference chatbot or the
  reasoning agent's `--model` against Ollama directly.
- **Frontend:**
  - the Register an external agent form and agent settings (classification, enforcement, fallbacks, connectors);
  - the governance status badge on the Agents list;
  - a Governance tab with the decision ledger;
  - control decisions in the audit log filter.
- **Operations:**
  - one extra local HTTP hop per external model call (the guard to the decision service);
  - the gateway needs network access to the backend and a shared service token;
  - fail-closed means a backend outage stops external model calls until it recovers.
- **Dependencies:** completes after `add-config-first-agent-harness`, `add-tiered-model-routing`,
  `add-harness-task-catalog` and `add-classification-aware-model-routing`, which are archived first.
- **No change** to the hosted spec format or to hosted agents' behaviour. Hosted agents get the same decisions from
  the same code.
