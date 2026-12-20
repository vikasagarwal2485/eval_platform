# Agent Platform

Compare **accuracy, reasoning and speed** of the models installed in your local [Ollama](https://ollama.com), *and*
of models hosted by OpenAI or Anthropic. Pick several models in a web UI, send them classification, reasoning and
text-generation prompts (your own or a reusable suite), and get a leaderboard, charts, side-by-side outputs and
exportable results.

It also evaluates **deployed AI agents' live traffic**: an agent running anywhere streams every LLM interaction in
over a small SDK, and each turn is scored by a model that never produced it. See
[Live agent evaluation](#live-agent-evaluation) below.

**Data sharing:** local (Ollama) evaluations never leave your machine. If you register an enterprise provider,
prompts and model outputs used with its models - including other models' answers when it judges them, and an
agent's live conversations when it evaluates them - are sent to that provider. See
[Enterprise model providers](#enterprise-model-providers) below.

```
                                     +-->  Ollama (localhost:11434)
Browser (React)  <--REST + SSE-->  FastAPI  --HTTP-->  OpenAI API
                                     |          `-->  Anthropic API
                                     |
                                  SQLite (runs, results, scores, agents, turns, evaluations)
                                     ^
                                     |  ingest (HTTP)
                          agent SDK  |
                         (your own agent process, anywhere)
```

## Prerequisites

| Need | Check |
|---|---|
| [Ollama](https://ollama.com) running, for local models | `ollama list` (and `curl localhost:11434/api/version`) |
| At least one model, ideally two or more | `ollama pull qwen3:8b`, `ollama pull gemma3:4b`, ... |
| *or* an OpenAI / Anthropic API key, for enterprise models | see [Enterprise model providers](#enterprise-model-providers) |
| Python 3.11+ | `python3 --version` |
| Node 18+ and npm | `node --version` |

A single model works (you get absolute scores); comparison views need two or more. Ollama and an enterprise provider
are both optional individually - use Ollama alone, a provider alone (Ollama can be unreachable), or both together.

## Quick start

```bash
make setup      # backend venv + dependencies, frontend dependencies
make run        # builds the UI and serves everything at http://127.0.0.1:8000
```

Open <http://127.0.0.1:8000>. For development with hot reload use `make dev` (UI on :5173, API on :8000).

## Using it

1. **Run setup** - tick the models to compare, grouped as *Local (Ollama)* and one group per registered provider (an
   enterprise model with no key available is shown disabled, naming the missing variable) - then choose what to send:
   - a **test suite**. Three are built in: *Starter suite* (6 classification, 12 reasoning and 3 generation cases), and
     *Starter suite - low complexity* / *Starter suite - high complexity*, which cover classification, reasoning,
     question answering (reasoning cases tagged `qa`) and generation with short or multi-step requests; or
   - an **ad-hoc prompt**: type text, pick a category, optionally give the expected answer. You can save it into a suite.
2. Choose how generated text is **judged** if you have generation cases (see *Cross-model judging* and *Limitations*):
   no judge, a single judge model (any available local or enterprise model), or cross-model judging. If the run uses an
   enterprise model as contestant or judge, a notice lists which provider(s) will receive data before you can start.
   Adjust settings if you like, and start.
3. **Live run** shows progress, the model currently answering (streamed) and each result as it lands. You can cancel;
   finished results are kept.
4. **Results** shows the leaderboard (sortable; adjust category weights and the composite re-ranks instantly; cloud
   models carry a badge naming their provider), charts (with a note whenever local and cloud speeds are compared),
   classification confusion matrices and, under **Cases**, every model's output side by side with scores, the judge's
   reasons, reasoning traces, timings and, for enterprise models, the model version that answered and any run setting
   it did not honour. Export CSV/JSON, re-score with another judge, or re-run.
5. **History** lists past runs; select two to see what changed (e.g. before/after a new quantization).
6. **Providers** - register OpenAI or Anthropic and their models; see below.
7. **Agents** - register a deployed agent, watch its live traffic get evaluated by a different model; see
   [Live agent evaluation](#live-agent-evaluation) below.

## Enterprise model providers

Register OpenAI, Anthropic, or Azure OpenAI on the **Providers** page so their models can be evaluated next to your
local ones, or used as a judge (including a neutral hosted judge for two local models that would otherwise have to
judge each other).

- **The application never handles the key itself.** You register a provider with the *name of the environment
  variable* that holds its API key (e.g. `OPENAI_API_KEY`) - there is no field anywhere that accepts a key value. The
  variable is read only at the moment a call is made; it is never written to the database, an API response, an export,
  a log, or an error message.
- **Export the variable before starting the application, and restart after changing it.** A running process cannot
  see a variable exported after it started, so the UI explains this and names the missing variable when a key is not
  found:
  ```bash
  export OPENAI_API_KEY=sk-...
  export ANTHROPIC_API_KEY=sk-ant-...
  make run
  ```
- **Registering a provider requires acknowledging data sharing**: prompts and model outputs used in evaluations -
  including other models' answers when this provider judges them - are sent to it. Run setup shows the same notice,
  naming every provider that will receive data, before a run using one can start.
- Add a provider's models by typing an id or fetching its list (a failed fetch never blocks typing an id by hand); flag
  a model as a **reasoning model** if it supports one, and enable/disable models without losing history.
- **Test connection** performs one lightweight authenticated request and reports *working*, *key not set*,
  *authentication failed*, *rate limited*, or *unreachable* - never the key itself.
- Enterprise models are referenced as `@provider/model` (e.g. `@openai-main/gpt-4o`) everywhere - Run setup, results,
  exports - so they can never be confused with an Ollama model name.
- **Failure isolation:** an authentication failure or an outage after retries stops only that provider's remaining
  requests in the run (recorded as errors); other providers and local models continue, and the run still completes.
  An unreachable *Ollama*, by contrast, still fails the whole run, as it did before enterprise providers existed.
- Removing a provider or a model does not touch past runs; they keep their own results and display the model as
  removed.

### Azure OpenAI

Azure OpenAI is registered as its own provider kind (`azure-openai`), not as a custom base URL under `openai` -
despite sharing OpenAI's chat-completions wire format, it needs a different auth header, URL shape, and a mandatory
API version on every call, so pointing `openai` at an Azure endpoint will not work.

- **Base URL and API version are required, not optional.** Set the base URL to your Azure resource endpoint and the
  API version to whatever your resource expects (e.g. `2024-12-01-preview`); there is no shared default for either,
  since every Azure resource and API version differs. Editing a provider afterwards cannot clear them.
- **A registered "model" is your Azure deployment name**, not a model id - the screen labels the field accordingly.
  Requests address that deployment directly (`.../openai/deployments/<deployment>/chat/completions`), and the key
  travels in an `api-key` header rather than `Authorization: Bearer`.
- **Deployments can't be auto-discovered.** Listing them needs Azure Resource Manager and an Azure AD credential -
  a different scheme entirely from the API key this app uses - so there is no "fetch models" action for this kind;
  add each deployment name directly.
- **Test connection needs a deployment to test against**, since Azure has no provider-wide endpoint to ping; add a
  deployment first, or the result explains that one is needed.
- **Reasoning effort**: a model flagged as a reasoning model can also be given a reasoning-effort level (e.g. `low`),
  sent on every request to it - the same setting works for official OpenAI reasoning models too.

## Live agent evaluation

Benchmark runs answer "which model is better on my test cases?". Live agent evaluation answers a different
question: "is the agent I already deployed behaving well on real traffic, right now?" An agent runs **outside**
this platform - anywhere - and streams every interaction in; a model that is never the agent's own scores each
turn. See `openspec/changes/archive/2026-09-27-add-live-agent-evaluation/` for the full design.

### Connect an agent

1. On the **Agents** page, register one (**Register an external agent**): give it a name, a kind (`chatbot`,
   `reasoning` or `router`), the model it declares it uses and its data governance (see *Shared control plane*).
   You get an **ingest token, shown once** - copy it now; only its hash is ever stored. The agent also needs its
   gateway virtual key: minted when it is made playground-eligible, or by hand (see `gateway/README.md`).
2. Configure its **evaluators** on the Settings tab: one or more models (local or, once acknowledged, enterprise)
   that are not the agent's own model - saving an evaluator equal to the declared model is rejected up front.
3. Run the agent anywhere, pointed at this platform's URL and the token, using the small SDK in `agents/`
   (`make agents-setup` creates its own venv - see `agents/README.md`):
   ```bash
   EVAL_AGENT_TOKEN=<TOKEN> EVAL_GATEWAY_KEY=<VIRTUAL_KEY> \
     agents/.venv/bin/python -m agents.chatbot --platform-url http://localhost:8000 --gateway-url http://localhost:4000
   ```
   Two reference agents ship in `agents/` - a REPL **chatbot** (one LLM call per turn) and a multi-step
   **reasoning agent** (plan/solve/verify, three calls per turn, with a `--suite` mode that replays a suite's
   reasoning cases and sends each one's expected answer along). See `agents/README.md` for a full walk-through,
   including running the two on different models so neither ever judges itself.
4. Watch it on the agent's page: a **Live** feed of turns as they arrive and get scored, **Conversations** with
   full drill-down, and **Quality** (score over time, latency, evaluator strictness, a needs-attention list).

### Playground: spawn an agent from the browser

Running an agent by hand (step 3 above) is still exactly how it works today - the Playground is an
alternative to that, not a replacement for it (`add-agent-playground`). It is enabled under the agent's
**Settings** and used from its **Test console** tab, which replaced the old Playground tab: a Test console run is
test traffic (listed under Conversations' *Traffic: Test console*, never evaluated).

1. Set `EVAL_SECRET_KEY` before starting the backend (see *Configuration* below) - this is a
   one-time, deliberate exception to "every credential this platform holds is hash-only": a
   playground-eligible agent's ingest token and gateway virtual key are stored encrypted, not
   hashed, specifically because spawning a subprocess needs a *usable* secret, not just a hash of
   one.
2. On an agent's **Settings** tab, in the **Playground** section, pick the catalog flavor (`chatbot`,
   `reasoning`, or `router` - see `agents/catalog.yaml`) that matches its own script. This captures
   a fresh ingest token and mints a gateway virtual key scoped to this agent's own model groups,
   both automatically - nothing to copy-paste.
3. Write a system prompt (optional - overrides the chatbot's hardcoded default; for the router it is
   appended to the built-in routing instructions, never replacing them), pick zero or more
   skills to prepend to it, type an input and run it from the **Test console**, against the agent's live or
   staged governance revision. The platform launches that agent's *real*
   script (`agents/chatbot.py`/`reasoning_agent.py`/`classifier_router_agent.py`) as a one-shot
   subprocess from `agents/.venv` (run `make agents-setup` first if you haven't) - never a
   reimplementation - and the Test console shows the resulting turn, its control-plane decisions and its trace.
4. A `router`-flavor agent additionally needs at least one **hand-off agent** set (at registration,
   or later on its Settings tab) - any other separate, independently registered agent, of any kind,
   it may hand problems off to (a target's own registered kind is purely descriptive; nothing about
   spawning it depends on it). The platform places no limit on how many a router can declare, even
   though today's reference router script only ever uses the first; whichever one it uses must
   itself be playground-eligible before the router can be spawned.

### The event contract and the SDK

Agents never call this platform's REST API directly for ingest - they use `agents/eval_agent_sdk`
(`AgentClient`, `httpx` only). It queues three event types (`turn.start`, `span`, `turn.end`) in memory and sends
them from a background thread, so **a platform outage, a slow evaluator, or a network hiccup never slows or
breaks the agent**: under sustained backpressure the oldest queued events are dropped, counted, and the agent
keeps running. Ingest itself (`POST /api/ingest/v1/events`) is idempotent (safe to retry a whole batch) and
tolerant of out-of-order events (a `turn.end` may arrive before its `turn.start`).

### An evaluator never scores a turn it helped produce

This is the whole point, so it is enforced at evaluation time, not just at registration: the platform looks at
which models actually appear in a turn's own LLM calls (not the agent's *declared* model, which is only a hint)
and only ever asks a *different* model to score it. If every configured evaluator also produced the turn, or the
agent didn't report which model it used, the turn is marked **not evaluated** with the reason - it is never
scored by one of its own models as a fallback. An evaluator that is temporarily unavailable (disabled, or a
hosted one whose key isn't set) is skipped with its own reason; the rest of the panel still runs. When more than
one evaluator judges a turn, the turn's score is the mean of the successful ones, exactly like benchmark-run
cross-model judging (same rubric mechanics, same "never self-judged" guarantee - see *Cross-model judging* above).

### Judging goes through the gateway

Every live judge call goes through the shared LLM gateway, the same path agents use, and never directly to Ollama
or a provider (`route-live-evaluation-through-gateway`).

- **Groups and key.** Each evaluator model gets its own gateway group (`eval__<model>-<hash>`, created on first use and
  routed exactly like an agent's group for the same model). The platform holds one key, `platform-evaluator`: it can
  reach only those groups, is stored encrypted with `EVAL_SECRET_KEY`, and is never shown. Rotate it with
  `POST /api/control/v1/admin/rotate-evaluator-key` (audited).
- **Classification.** The worker sends a turn only to evaluators its data classification allows (see *Shared
  control plane*), so the gateway's control guard does not decide these calls again. Each call names the turn it
  judges (`x-eval-turn-id`, `x-eval-session-id`) and is recorded in the decision ledger as `runtime: evaluation`,
  with the evaluator model and the turn's classification, never its text. These rows don't change the agent's own
  governance status.
- **No direct fallback.** Without `EVAL_GATEWAY_URL`, `EVAL_GATEWAY_ADMIN_KEY` and `EVAL_SECRET_KEY`, evaluations are
  skipped with `gateway_not_configured`. While the gateway is down, they wait and are judged once it answers. A call
  the gateway refuses becomes that evaluator's error judgement, with the reason.
- **Metrics.** A judgement's `judge_metrics` hold the latency measured by the platform, the prompt and completion
  tokens, and the model that answered (`via: gateway`); Ollama's own load and eval timings aren't available
  through the gateway.
- **Scope.** Benchmark runs, benchmark judging and the tier sweep still call models directly. Only listing local
  models and unloading one between evaluators talk to Ollama directly, and they send no turn data.

### Data sharing and operational notes

- Choosing a registered **enterprise model** as an evaluator sends that agent's live conversations to its
  provider on every evaluation; the Settings tab requires the same data-sharing acknowledgment as a benchmark run
  before it becomes selectable, scoped to that agent.
- **Evaluation is paced to protect the agent.** A turn is only evaluated after a configurable quiet period since
  it ended, one evaluator call runs at a time, and evaluation **pauses entirely while a benchmark run is
  measuring models** and resumes once it finishes - so live judging never distorts either the agent's own
  latency or a benchmark run's numbers on a shared local Ollama. If you run an agent and benchmark runs on the
  same small machine, expect judging to queue up behind whichever ran first; the backlog is shown and, past a
  cap, the oldest excess is skipped rather than growing without bound.
- Turns can be **re-evaluated** (one turn, or a bulk selection by score threshold or time window) without asking
  the agent to run again; every attempt stays readable, so you can compare a cheap local evaluator against a
  stronger one on the same real traffic.
- A turn's agent-reported latency and token counts are **not comparable** to a benchmark run's own measurements -
  they come from the agent's side, not this platform's.

## Hosted agents (agent harness)

Besides observing agents you run yourself, the platform can **run agents for you from a declarative spec**. A
hosted agent is one `harness/v1` YAML document covering its profile (chatbot, reasoning, router, classification, Q&A
or generation), model slots, instructions and skills, driver, connectors (MCP tools), policies, budgets and
governance. The platform validates it, keeps it as immutable revisions (draft, staged, active, retired), and lets you
test a staged revision on its own models, promote it (optionally behind an evaluation gate) and roll it back in one
step. Every model call goes through the gateway with a key the platform holds, and every tool call through a
registered connector, with guardrails and budgets enforced. Hosted turns are evaluated and monitored exactly like
external ones.

```bash
make harness-seed   # registers the hosted reference agents (equivalents of agents/*.py) and two connectors
```

Hosted agents appear under **Agents** with a `hosted` badge, and their pages gain Harness, Test console and Runs
tabs. The Harness tab compares any two revisions line by line; the Test console can try another system prompt or
skills on the active or staged revision, which runs as test traffic (Runs only, never evaluated). Connectors, the org baseline policy and the audit log live under **Harness**. See
[`harness/README.md`](harness/README.md) for the spec reference, policies, connectors, the governance lifecycle and
the documented parity differences from the script agents.

## Shared control plane

One set of rules governs every agent, hosted or external, whichever team built it. The platform team runs the
**control plane**; the hosted-agent team and the specialist teams that build external agents all live under it.

| Control | Hosted agents | External agents |
|---|---|---|
| Data classification (agent level, caller label, `classify_as` policies) | in the hosted runtime, per request | at the gateway, per model call |
| Allowed providers per classification, policy fallbacks | same rules, same code (`app/control/`) | same rules, same code, applied by the gateway's control guard |
| Org `pii` / `pattern_guard` policies, per-turn budgets | yes | yes (on outgoing messages; budgets per turn id) |
| The agent's own policies and budgets | its agent spec | its **governance spec** (see below) |
| Versioned, staged, tested changes | spec revisions, Test console | governance revisions, Test console |
| Shared task catalog routing | `rules: catalog` routers | `POST /api/control/v1/route` (the reference router's default) |
| Registered connectors | declared in the spec | `POST /api/control/v1/connectors/{name}/tools/{tool}`, allowed by the governance spec |
| Decision ledger, audit | yes (each turn's run) | yes - each turn's page, and the **Runs** tab for Test console runs |

- **Every external agent's model call goes through the gateway**, whose control guard (`gateway/control_guard.py`)
  asks the platform for a decision first: allow, substitute the agent's local policy fallback, redact, or refuse.
  It fails closed when the platform does not answer.
- **Enforcement mode.** `enforce` (the default, and the org minimum `min_external_enforcement` ships as `enforce`)
  applies decisions; `monitor` only records what would have happened.
- **Bypasses show up.** Each turn reports how many model calls it made (`llm_calls`); a turn whose calls the
  control plane never decided - a direct provider call - is marked `ungoverned`, and so is its agent on the Agents
  list. Lock provider endpoints down to the gateway as well (see `gateway/README.md`, "Deployment").
- **Reference agents** call models only through the gateway; their credentials come from the environment.

### An external agent's governance spec

An external agent's governance - data classification, enforcement mode, policy fallbacks, allowed connectors, its
own **policies** and per-turn **budgets** - is a versioned spec, like a hosted agent's
(openspec change `add-external-agent-policy-specs`). Registration creates revision 1 from the form; afterwards it
changes only on the agent's **Harness** tab (or `POST /api/harness/agents/{id}/revisions`): save a draft,
stage it, try it in the **Test console**, promote it, roll back if needed. No evaluation gate is required. Agent
settings no longer edit governance: a settings update with those fields gets `409 governance_in_spec`.

```yaml
apiVersion: harness/v1
kind: ExternalAgentSpec               # was ExternalGovernanceSpec; a document with the old kind is still read
data_classification: internal
enforcement_mode: enforce
policy_fallbacks: {default: gemma4:e4b}
connectors: [kb-search]
budgets: {max_llm_calls: 6}            # each bounded by the org baseline's cap
policies:                              # same types and fields as a hosted spec's; run after the org's
- {id: request-pii, type: pii, hooks: [pre_model, pre_tool], action: redact, config: {types: [email, person]}}
- {id: output-pii, type: pii, hooks: [output], action: redact}   # audit only
```

| Hook | Where the platform checks it | Effect |
|---|---|---|
| `input` | each model call through the gateway; each catalog route | enforced |
| `pre_model` | each model call through the gateway | enforced |
| `pre_tool`, `post_tool` | each connector tool call | enforced |
| `output` | the final answer, when the turn is reported | **audit only**: redacts the stored copy and flags the turn, but cannot stop the user from seeing it |
| `post_model` | - | rejected: the control plane never sees a model's reply before the agent |

- **Redactions are visible on traces, never their text.** The gateway returns `x-eval-policy-redactions`
  (`pre_model:request-pii:agent:email=1,person=1`), which the SDK records as `harness.policy.redactions` on the
  call's span; tool and route spans get the same attribute.
- **What the model actually received is on the gateway's span.** With `EVAL_OTEL_ENDPOINT` set on the gateway, each
  model call gets a `chat <group>` span from service `llm-gateway` in the agent's own trace (the SDK sends
  `traceparent`). It carries the decision, the redaction counts, the revision and `gen_ai.input.messages`: the
  messages exactly as forwarded to the provider, after redaction. The agent's own chat span links to it
  (`harness.gateway.span_id`). The agent cannot record this itself: it only has the text it sent.
- **The Test console** spawns the agent's real script (its Playground must be enabled under Settings), with an
  optional system prompt and skills, against the live or staged revision, under a short-lived **test grant** the platform issues for that run (`EVAL_TEST_GRANT`, sent by the SDK
  as `x-eval-test-grant`). Only a valid grant makes the control plane decide under the staged revision - an agent
  cannot pick its staged spec by itself. A run of the **live** revision with no system prompt or skills is an ordinary
  live turn (Live feed, evaluated), as on a hosted agent's console. A **staged** run, or any run with a system prompt or
  skills, is test traffic: never evaluated or counted in live statistics, listed on Conversations under *Traffic: Test
  console*.
- **The Runs tab** keeps every Test console run (`add-external-test-run-ledger`): who ran it, the revision requested
  and the one it ran under, the input, system prompt and skills (stored as typed), the process outcome and stderr,
  and its turns with their decisions, output findings and trace. Each row sums the run's model and tool calls,
  tokens and decisions by outcome; `?tab=runs&run=<id>` opens one run. A router's run issues one grant per hand-off
  target too, so its children's turns have the run's traffic and are listed in the run as hand-offs. A run
  left `running` by a backend restart is closed as `abandoned` at startup. Runs are deleted with their agent.
- **Deactivate / Activate** (Agent settings) switches any agent, external or hosted, off and on. An inactive agent
  runs nothing: its model, tool and route calls are refused with `agent_paused` (whatever its enforcement mode), its
  events are rejected, its Test console and Playground spawns are refused, and a hosted agent is not invoked or handed
  off to. Turns already running finish. (The API calls this `pause` / `resume`; the status is `paused`.)
- **Each turn's page** has an *External run* section, like a hosted turn's run: the traffic and revision it ran under,
  its Test console run if any, its model and tool calls, tokens and cost, and every control-plane decision with its
  policies (a refusal with its code and reason) - `GET /api/agents/{id}/turns/{turn_id}/control`. The agents list
  keeps each agent's governance status badge.
- **Bypass is still only detected**: calls that skip the gateway or the connectors are not governed; their turns
  are marked `partial` / `ungoverned`.

### Handing a conversation to a person

When an agent escalates to a person - a ticket queue, an email inbox, a phone callback - the conversation leaves the
agent's trace. The platform keeps that step on the record (openspec change `add-human-handoff-ledger`): every hand-off
is a control-plane decision (`kind: handoff`) with a hand-off record that says which personal data went to which
destination and on what basis, carries the session and trace ids into the ticket, and collects what the destination
reported afterwards.

**Destinations** are declared once, in the org baseline (Harness → Org baseline):

```yaml
human_handoff:
  withhold: [card, national_id]          # never released to any destination, whatever a spec says
  destinations:
  - id: billing-support
    channel: ticket                      # ticket | email | phone | chat
    max_classification: confidential     # a conversation classified above this is refused
    unredacted: [person, email]          # the most this destination may ever receive in clear
    delivery: helpdesk.create_ticket     # a registered connector's tool (hosted agents), or `agent`
    description: Billing team queue - duplicate charges, refunds, invoices and plan changes.
    customer_reply: I've passed this to our billing team; someone will follow up by email within one business day.
```

An agent may hand off only to destinations its own spec lists, and releases only what it asks for - in a hosted
agent spec or an external agent's governance spec:

```yaml
escalation:
  destinations: [billing-support]
  release: [email]          # released only if the destination allows it too; everything else is redacted
  tool: true                # hosted: offer the model a `handoff_to_human` tool
```

A type is released only when the destination allows it **and** the spec releases it **and** the org does not
withhold it; every other type found is redacted and recorded as withheld, with who withheld it (`org`,
`destination` or `agent`). A refusal (`unknown_destination`, `destination_not_allowed`,
`classification_above_destination`, `pii_detection_failed`, `agent_paused`) is recorded too, and the customer gets
the spec's `fallback_reply`. Monitor mode records what enforce would have done and lets it through.

- **Who escalates.** The agent that answers decides whether a person is needed - a QA, chatbot or reasoning agent -
  never the router in front of it. A router only coordinates: it always hands a request to one of its targets, and
  an `escalation` block on a router (hosted, or an external agent of kind `router`) is rejected with
  `escalation_on_router`. When a router hands a request on, it passes the customer's own words and the conversation
  so far to the target in memory, so the target's hand-off can release what the destination accepts; the target's
  model and stored turn still see only the redacted text.
- **Hosted agents**: the model of a single-shot agent or a pipeline `llm` step calls `handoff_to_human`. The platform
  delivers it through the destination's connector, keeps the ticket reference, and records an
  `execute_tool handoff.human` span. The reference connector is `helpdesk` (`harness/connectors/helpdesk`, seeded by
  `make harness-seed`), which stores tickets `HD-<n>` in `data/helpdesk.db`. Hand-offs are delivered for test
  traffic too; the payload carries `traffic` so a destination can ignore test tickets.
- **External agents** ask the platform to decide, deliver the hand-off themselves, and report the reference back:

  ```python
  from eval_agent_sdk import ControlDenied

  with client.turn(session_id, input=text) as t:
      try:
          out = t.handoff("billing-support", "duplicate charge dispute", conversation_text,
                          summary="Charged twice for invoice INV-88")
      except ControlDenied as exc:          # refused: nothing to deliver
          reply = FALLBACK
      else:                                  # out["text"]: the conversation with withheld types redacted
          ticket = my_helpdesk.create(out["text"], handoff_id=out["handoff_id"],
                                      session_id=t.session_id, trace_id=t.trace_id)
          t.handoff_reference(out["handoff_id"], ticket.id)
  ```

  That is `POST /api/control/v1/handoff` (ingest token) and `POST /api/control/v1/handoffs/{id}/reference`. The
  reference router is a coordinator and never escalates itself.

**Outcome events.** A destination reports what happened with its own token (Org baseline → Human hand-off
destinations → Issue / Rotate token; shown once, stored as a hash, audited):

```bash
curl -X POST "$PLATFORM/api/control/v1/handoffs/$HANDOFF_ID/events" -H "Authorization: Bearer $DEST_TOKEN" \
  -H 'Content-Type: application/json' -d '{"type": "picked_up", "external_ref": "HD-3"}'
# or, for the reference helpdesk: python scripts/helpdesk_events.py --token $DEST_TOKEN --ticket HD-3
```

Types: `delivered`, `picked_up`, `info_requested`, `reassigned`, `resolved`, `closed`, and `shared_onward`, which
needs a `recipient_category` (`internal_team`, `processor`, `third_party`, `authority`) and may list the personal-data
`types` shared. A note is capped at 500 characters and stored with personal data redacted. Events are append-only and
never carry conversation content; a token reports only its own destination's hand-offs.

**The person's reply.** Replies are asynchronous: the escalating turn told the customer someone will follow up, and
the person answers whenever they do, with a `replied` event carrying a `message` (at most 4,000 characters) and,
for a hosted agent's hand-off, the `run_id` the hand-off payload carried (the run that raised it):

```bash
curl -X POST "$PLATFORM/api/control/v1/handoffs/$HANDOFF_ID/events" -H "Authorization: Bearer $DEST_TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"type": "replied", "run_id": "'"$RUN_ID"'", "message": "We have refunded the duplicate charge."}'
# or: python scripts/helpdesk_events.py --token $DEST_TOKEN --ticket HD-3 --reply "We have refunded ..."
#     (the reference helpdesk stores the run id on the ticket and sends it back with every event)
```

A reply without the run id is refused (422), and one naming another run is refused with `run_mismatch` (409); any
other event may send the run id too, and it must match. The platform adds the message to the conversation of the
**agent that raised the hand-off** - its session, after the escalated turn - as a turn written by a person, stores
it with that agent's `output` policies applied, and records a `handoff_reply` decision. A router that routed the
request gets no copy: its next turn reads the reply through the run chain, so the customer's next message, routed
again, runs with the reply in its history: a single-shot agent with
history on sees it as a message, and a pipeline sees it where an `llm` step's prompt says `{history}` - the
conversation so far, one line per message, the reply marked `[Reply from billing-support]` (allowed in `llm`
prompts only, never in tool arguments):

```yaml
- id: answer
  type: llm
  model: generation
  prompt: "Help-center context:\n{steps.retrieve.output}\n\nConversation so far:\n{history}\n\n\
    Customer's new message: {input}\n\nA line starting [Reply from is a colleague who checked this \
    customer's account; it overrides the general context - if it answers the question, use their figures."
```

Put the conversation after the retrieved context and say that a reply outranks it: a small model otherwise tends to
repeat the knowledge base's general answer over what the person told this customer.

A reply is never evaluated and never counted as an agent turn; a reply to a refused hand-off is rejected with 409.
An external agent reads the replies to relay them through its own channel:

```python
status = client.handoff_status(handoff_id)   # GET /api/control/v1/handoffs/{id}, its own hand-offs only
for reply in status["replies"]:
    send_to_customer(reply["message"])
```

**On the platform**, a turn's page has a *Human hand-off* section (destination, decision, delivery, reference, each
type released or withheld and why, the outcome events), and the hand-off is judged separately from the answer by a
`handoff_v1` prompt - was escalating right, and does the summary let a person act without asking the customer again
(not applicable when refused) - on a redacted view only, with the same evaluator rules. The Quality tab adds the
hand-off rate, median pick-up, resolved and info-requested shares, the share replied to and the median time to the
first reply, and hand-offs with no outcome after 7 days. A reply shows in the conversation and Live feed labelled
*person*, with the destination that wrote it.

## How scoring works

| Category | How it is scored |
|---|---|
| **Classification** | The prompt lists the allowed labels. The answer is normalized and matched to a label; correct = 1, wrong = 0. Unparseable answers (no valid label) count as wrong but are tallied separately. Accuracy, per-label precision/recall/F1 and a confusion matrix are reported. |
| **Reasoning** | The prompt asks for a final line `Final answer: ...`. That answer is extracted (with documented fallbacks) and compared as text, or as a number within a tolerance. Correctness uses the *final answer only*, never the reasoning trace. |
| **Generation** | A **judge** scores each answer 1-5 per rubric criterion (with a one-line reason), normalized to 0-1 (`(mean-1)/4`). The judge is one model you pick (local or enterprise, evaluated or not), or - with cross-model judging - the other evaluated models, local and enterprise alike. Deterministic checks (max/min words, required/forbidden keywords) are reported alongside as pass/fail. |
| **Composite** | Weighted mean of the category scores (equal weights by default; adjustable in the UI). Categories with no scored cases are left out and the remaining weights are renormalized. Unscored cases are excluded from means; failed requests count as 0. |

The instruction suffix added to classification and reasoning prompts is versioned (`v1`) and visible in the case
drill-down, so you can always see exactly what the model was sent.

Thinking models (e.g. `qwen3`, `gemma4`) return a reasoning trace; it is stored separately, collapsed in the UI, and
included in latency and token figures (it is real time you wait for).

### Cross-model judging

Models tend to favour their own writing, so a judge that is also one of the evaluated models is flagged
*self-judged*. With only two local models you cannot avoid that with a single judge. **Cross-model judging** removes it
by construction: each answer is judged only by the *other* selected models, never by its author.

| Models selected | Who judges what |
|---|---|
| 2 | A's answers are judged by B, and B's answers by A |
| 3 or more | each answer is judged by all the other models; the score is their mean |

- Choose **Cross-model judging** in *Run setup* (it needs at least two models) or when **re-scoring** a finished run. No
  separate judge model is needed. If you pick a single judge that is also a contestant, the warning offers a one-click
  switch.
- It also applies to the optional *reasoning-quality* judging.
- It works across **any mix of local and enterprise models**: an enterprise model judges the local ones and is judged
  by them in turn, exactly like local-only cross-model judging. Run setup states which provider(s) will receive other
  models' answers this way.
- Each judge's own score, criterion scores and reasons are kept: see the case drill-down, the *Judge strictness* table
  (each judge's average score) and the `judges` column of the CSV export. If one judge fails, the others still count; if all
  fail, the answer is shown as an error and left out of the category mean.
- **Cost:** up to *(models - 1)* judgements per answer, run judge by judge after all generation (so speed figures are
  unaffected), unloading each judge before the next. The setup screen shows an estimate.
- **Fairness caveat:** different models grade different answers, and judges differ in strictness (a harsh judge lowers the
  score of whoever it judges). Treat cross-judged scores as informative, not perfectly like-for-like: check the judge
  strictness table, and use **Re-score** with a single neutral judge to compare. Earlier scoring attempts always stay
  available.

## How performance is measured

Per request: total latency, **time to first token** (measured client-side; Ollama does not report it), time to the first
*answer* token (after thinking), model load time, prompt/output token counts, tokens per second
(`eval_count / eval_duration`) and the model's memory footprint from `/api/ps`.

- Requests run **one at a time, grouped by model**, and each model is **warmed up** first, so load time is not mixed into
  speed numbers. Load time is reported separately; requests that still include a load are flagged *cold* and excluded
  from speed statistics unless you tick "Include cold-start requests".
- Speed is summarized as median, p95, min and max over warm requests. Use **Repeats** to reduce noise.
- Defaults are reproducible: temperature 0, fixed seed, explicit context size and output limit; all are recorded with
  the model digest, quantization and Ollama version.
- Speed is shown next to output token counts: a verbose model can be slower overall while generating faster.

**Enterprise models are measured differently, and the UI says so wherever local and cloud models are compared:**

- Latency and time to first token are measured by the client and **include network transfer and the provider's own
  queueing** - they are not directly comparable to a local model's numbers. Token counts come from the provider's own
  usage report.
- There is no load phase: enterprise models get **no warm-up request** (every request is billable), are **never
  flagged cold**, and report **no memory footprint** (shown as not applicable, not zero).
- **Reproducibility varies by provider.** A run's temperature and seed are applied where the provider accepts them;
  where they are not (e.g. Anthropic accepts no seed; some models reject a temperature setting), the request omits
  the setting and the result records that it was not applied - visible per result in the case drill-down. Even an
  accepted seed is typically *best-effort*, not a strict guarantee, unlike Ollama's deterministic sampling at
  temperature 0.

## Limitations (please read)

- **LLM judges are biased and noisy.** Small local models are imperfect judges and favour their own writing. If a single
  judge is also an evaluated model, its scores are labelled *self-judged*; **cross-model judging** avoids that, at the price
  of judges with different strictness (see above). Prefer a different (ideally larger) judge when you have one, and use
  **Re-score** to compare judges. Without a judge, generation cases are shown as *unscored* (not as 0).
- **The starter suite is small.** With a handful of cases per category, differences of one case swing a score by many
  points. The UI shows how many cases stand behind every score. Add your own cases or import a bigger suite.
- **Results are specific to your machine** (chip, memory pressure, thermals, Ollama version). Compare runs made on the
  same machine under similar load.
- **Answer extraction is heuristic.** Models that ignore the "Final answer:" or single-label instruction may be scored
  `unparseable`; those are counted, visible, and never silently dropped.
- Models are evaluated **sequentially**, so large suites with thinking models can take a while.
- **Enterprise providers cost money and are rate-limited.** Every request to a registered provider is billable; Run
  setup shows an estimated request count, split by destination, before you start. Rate limits and transient failures
  are retried with backoff; a sustained outage or an authentication failure stops only that provider's remaining
  requests in the run (see *Enterprise model providers*), not the whole run.
- **A key exported after the application started is invisible to it.** Restart after changing a provider's key.
- Only OpenAI and Anthropic are supported (or an OpenAI-compatible endpoint via a custom base URL); there is no
  authentication on the web UI itself, so keep it bound to localhost or otherwise restrict access - this matters more
  once enterprise provider keys are in play.

## Suite file format

Suites import/export as JSON or YAML:

```yaml
name: My suite
description: optional
cases:
  - category: classification          # classification | reasoning | generation
    prompt: "Sentiment of: I love it"
    labels: [positive, negative]      # >= 2 allowed labels
    expected: positive                # optional; must be one of the labels
  - category: reasoning
    prompt: "What is 15% of 240?"
    comparison: numeric               # or text
    tolerance: 0                      # absolute, numeric only
    expected: "36"
  - category: generation
    prompt: "Write a two-sentence product blurb for a water bottle."
    constraints: {max_words: 60, required_keywords: [cold]}
    rubric:
      - {name: Relevance, description: Describes the product}
      - {name: Fluency, description: Natural, grammatical}
```

## Configuration

Four separate processes read their own environment: the **platform backend** (`make run`), the **LLM
gateway** (`gateway/`), the **observability stack** (`observability/`) and each **agent process**. A variable
only reaches the process started from the shell where it was exported, and only if it was exported
*before* that process started. Restart a process after changing its variables.

### Platform backend (`make run` / `make dev`)

All read once at startup by `backend/app/config.py`, except `EVAL_GATEWAY_ADMIN_KEY`, which is read from the
environment on every gateway call.

| Variable | Default | Needed for | Purpose |
|---|---|---|---|
| `HOST` | `127.0.0.1` | `make run` | Interface uvicorn binds to |
| `PORT` | `8000` | `make run` | Port serving the API and the built UI |
| `OLLAMA_BASE_URL` | `http://localhost:11434` | Benchmarks | Where Ollama listens |
| `EVAL_DB_PATH` | `data/eval_platform.db` | Always | SQLite file (created and migrated on start) |
| `EVAL_FRONTEND_DIST` | `frontend/dist` | `make run` | Built SPA directory served by FastAPI |
| `EVAL_REQUEST_TIMEOUT_S` | `300` | Benchmarks | Per-request timeout (can be overridden per run) |
| `EVAL_MAX_RETRIES` | `2` | Benchmarks | Retries for a dropped Ollama connection before a run is marked failed |
| `EVAL_RETRY_BACKOFF_S` | `1.0` | Benchmarks | Backoff between those Ollama retries |
| `EVAL_PROVIDER_MAX_RETRIES` | `4` | Enterprise models | Retries for a rate-limited or failing enterprise-provider request |
| `EVAL_PROVIDER_BACKOFF_S` | `1.0` | Enterprise models | Starting provider-retry backoff; doubles each attempt, capped at 30 s (or the provider's `Retry-After`) |
| `EVAL_SECRET_KEY` | unset (Playground off) | **Playground** | Any non-empty passphrase; encrypts each playground-eligible agent's stored ingest token and gateway key |
| `EVAL_PLATFORM_SELF_URL` | `http://127.0.0.1:8000` | **Playground** | This backend's address, passed as `--platform-url` to every spawned agent |
| `EVAL_GATEWAY_URL` | unset (gateway sync off) | **Gateway**, every Playground spawn | LiteLLM gateway address (e.g. `http://localhost:4000`); syncs model groups, mints virtual keys, passed as `--gateway-url` |
| `EVAL_GATEWAY_ADMIN_KEY` | unset (sync skipped) | **Gateway**, every Playground spawn | `proxy_admin` gateway key for `/model/new` and `/key/generate` (see `gateway/README.md`); never the master key |
| `EVAL_CONTROL_TOKEN` | unset (decisions refused) | **Control plane** | Shared secret the gateway's control guard presents to `/api/control/v1/decide`; the same value as the gateway's `EVAL_CONTROL_TOKEN` |
| `EVAL_CONTROL_UNMANAGED_KEYS` | `deny` | Control plane | What happens to a call made with a gateway key that identifies no agent: `deny`, or `monitor` (allowed and recorded) while migrating keys |
| `EVAL_GATEWAY_SYNC_TIMEOUT_S` | `5.0` | Gateway | Timeout for each backend-to-gateway admin call |
| `EVAL_OTEL_ENDPOINT` | unset (tracing off) | **OTel traces** | OTLP gRPC collector (e.g. `http://localhost:4317`) for the backend's spans; also passed as `--otel-endpoint` to spawned agents |
| `EVAL_TEMPO_BASE_URL` | unset (trace view off) | **OTel traces** | Tempo query API (e.g. `http://localhost:3200`) behind the UI's trace-tree view |
| `OPENAI_API_KEY` / `ANTHROPIC_API_KEY` / `AZURE_OPENAI_API_KEY` / … | unset | Enterprise models | Provider keys, named by each provider's *Key env* on the Providers page (any name works) |

**Provider API keys are not configured in a fixed variable.** Register a provider on the Providers page by the *name* of the
environment variable that holds its key (commonly `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, or `AZURE_OPENAI_API_KEY`),
then export that variable yourself in the environment you start the application from - see *Enterprise model
providers* above. An `azure-openai` provider additionally needs its Base URL and API version, set on the Providers
page itself (not as environment variables).

### LLM gateway process (`gateway/`, `litellm --config config.yaml --port 4000`)

| Variable | Example | Purpose |
|---|---|---|
| `LITELLM_MASTER_KEY` | `sk-<operator secret>` | Gateway master key; used only to mint the backend's `proxy_admin` key, never given to the backend or agents |
| `DATABASE_URL` | `postgresql://postgres:litellm@localhost:5540/litellm` | Postgres for virtual keys, spend tracking and dynamic model groups (required for virtual keys) |
| `STORE_MODEL_IN_DB` | `True` | Lets the backend create and update model groups at runtime (`/model/new`) |
| `OPENAI_API_KEY` / `ANTHROPIC_API_KEY` / `AZURE_OPENAI_API_KEY` / … | provider key | The same provider keys the backend uses; the gateway resolves `os.environ/<VAR>` from **its own** environment |
| `EVAL_CONTROL_URL` | `http://127.0.0.1:8000` | The platform backend the control guard asks for each external call's decision |
| `EVAL_CONTROL_TOKEN` | the backend's value | Shared secret for `/api/control/v1/decide` and `/usage` |
| `EVAL_CONTROL_TIMEOUT_S` | `2` | How long the guard waits for a decision before failing closed |
| `EVAL_CONTROL_FAIL_MODE` | `closed` | `open` lets calls through when the platform is down - local development only |
| `EVAL_OTEL_ENDPOINT` | `http://localhost:4317` | OTLP gRPC collector for the gateway's own span of each external agent call, in the agent's trace: the decision, redaction counts and `gen_ai.input.messages` as forwarded (after redaction). Unset: no gateway spans |
| `EVAL_GATEWAY_CAPTURE_MESSAGES` | `true` | `false` keeps the gateway span but leaves the messages out |

### Observability stack (`observability/`, `docker compose up -d`)

| Variable | Default | Purpose |
|---|---|---|
| `GRAFANA_ADMIN_PASSWORD` | `admin` | Grafana admin password (UI on :3000) |

No other variables are needed. The stack exposes the OTLP collector on `:4317` (gRPC) / `:4318` (HTTP) and Tempo's query API on `:3200`.

### Agent processes (CLI or Playground-spawned)

| Variable | Default | Purpose |
|---|---|---|
| `EVAL_OTEL_ENDPOINT` | unset (no spans) | Fallback for each reference agent's `--otel-endpoint` flag; a Playground spawn passes the backend's value explicitly |
| `EVAL_AGENT_TOKEN` | unset | The agent's ingest token (instead of `--token`); a Playground spawn and a router's hand-off set it |
| `EVAL_GATEWAY_KEY` | unset | The agent's gateway virtual key (instead of `--gateway-key`) |
| `EVAL_GATEWAY_URL` | `http://localhost:4000` | The gateway (instead of `--gateway-url`) |
| `EVAL_REASONING_AGENT_TOKEN` / `EVAL_REASONING_AGENT_GATEWAY_KEY` | unset | A router's reasoning hand-off target's credentials |
| `EVAL_CHATBOT_AGENT_TOKEN` / `EVAL_CHATBOT_AGENT_GATEWAY_KEY` | unset | A router's chatbot hand-off target's credentials |

Credentials go through the environment so they never appear on a command line. Agents take everything else as CLI
flags (see *Running an agent from the CLI* below). A Playground spawn runs
`agents/.venv/bin/python`, so run `make agents-setup` once first.

### Example: `make run` with Playground, gateway and traces

```bash
# 1. observability stack (optional - only for traces)
(cd observability && docker compose up -d)

# 2. gateway, in its own shell (see gateway/README.md for Postgres and `prisma generate`)
cd gateway
export LITELLM_MASTER_KEY="sk-master-change-me"
export DATABASE_URL="postgresql://postgres:litellm@localhost:5540/litellm"
export STORE_MODEL_IN_DB=True
export EVAL_CONTROL_URL="http://127.0.0.1:8000"     # the control guard asks the platform for each decision
export EVAL_CONTROL_TOKEN="any-long-random-shared-secret"
.venv/bin/litellm --config config.yaml --port 4000

# 3. platform backend + UI, in another shell from the repo root
make agents-setup                                   # once: the venv Playground spawns use
export EVAL_SECRET_KEY="any-long-random-passphrase" # turns the Playground on
export EVAL_PLATFORM_SELF_URL="http://127.0.0.1:8000"
export EVAL_GATEWAY_URL="http://localhost:4000"
export EVAL_GATEWAY_ADMIN_KEY="<proxy_admin key minted from LITELLM_MASTER_KEY - see gateway/README.md>"
export EVAL_OTEL_ENDPOINT="http://localhost:4317"
export EVAL_TEMPO_BASE_URL="http://localhost:3200"
export OLLAMA_BASE_URL="http://localhost:11434"
export EVAL_CONTROL_TOKEN="any-long-random-shared-secret" # the same value as the gateway's
make run                                            # http://127.0.0.1:8000

# 4. once, after upgrading to the shared control plane: give every existing gateway key its agent's identity
curl -s -X POST http://127.0.0.1:8000/api/control/v1/admin/key-metadata
```

Without `EVAL_GATEWAY_URL` and `EVAL_GATEWAY_ADMIN_KEY`, no agent can be spawned: every flavor, the chatbot
included, answers through the gateway with a minted virtual key. The platform makes a router's classification and
routing calls, by the shared task catalog; the classifier is the address registered as the router's
`classification` custom model (default `http://127.0.0.1:8765`).

## Running an agent from the CLI

The Playground builds exactly these command lines (`backend/app/core/playground_spawn.py`), passing the
credentials through the environment; you can run them yourself from `agents/` with
`agents/.venv/bin/python -m <module> ...`. Every agent needs `--platform-url`, its own ingest token
(`$EVAL_AGENT_TOKEN` or `--token`, shown once at registration) and its gateway virtual key (`$EVAL_GATEWAY_KEY` or
`--gateway-key`): it is minted automatically when the agent is made playground-eligible, or by hand with
`/key/generate` (see `gateway/README.md`). Every model call goes through the gateway, where the control
plane decides it.

### `chatbot` (`python -m chatbot`) - one governed call per turn, through the gateway

| Flag | Required | Default | Purpose |
|---|---|---|---|
| `--platform-url` | yes | - | Eval platform base URL |
| `--token` | yes (or `$EVAL_AGENT_TOKEN`) | `$EVAL_AGENT_TOKEN` | This agent's ingest token; also discovers its own `default` model group |
| `--gateway-url` | no | `$EVAL_GATEWAY_URL` or `http://localhost:4000` | Gateway base URL |
| `--gateway-key` | yes (or `$EVAL_GATEWAY_KEY`) | `$EVAL_GATEWAY_KEY` | This agent's gateway virtual key |
| `--data-classification` | no | unset | The classification a router handed this request off with (it can only raise the level) |
| `--route-id` | no | unset | The control-plane route behind a hand-off |
| `--system-prompt` | no | built-in prompt | Replaces the default system prompt |
| `--skill NAME` | no | none | Fetches a platform skill and prepends it to the system prompt; repeatable, applied in order |
| `--task TEXT` | no | interactive REPL | Answers this one message and exits |
| `--otel-endpoint` | no | `$EVAL_OTEL_ENDPOINT` | OTLP gRPC endpoint for spans |

```bash
EVAL_AGENT_TOKEN=<TOKEN> EVAL_GATEWAY_KEY=<VIRTUAL_KEY> agents/.venv/bin/python -m chatbot \
  --platform-url http://127.0.0.1:8000 --gateway-url http://localhost:4000 --task "What is the capital of Finland?"
```

### `reasoning` (`python -m reasoning_agent`) - classify/plan/solve/verify through the gateway

| Flag | Required | Default | Purpose |
|---|---|---|---|
| `--platform-url` | yes | - | Eval platform base URL |
| `--token` | yes (or `$EVAL_AGENT_TOKEN`) | `$EVAL_AGENT_TOKEN` | This agent's ingest token; also used to discover its own model groups |
| `--problem TEXT` / `--task TEXT` / `--suite FILE` | one of them | - | One problem (`--task` is an alias), or replay a suite's reasoning cases |
| `--gateway-url` | no | `$EVAL_GATEWAY_URL` or `http://localhost:4000` | Gateway base URL |
| `--gateway-key` | yes (or `$EVAL_GATEWAY_KEY`) | `$EVAL_GATEWAY_KEY` | This agent's gateway virtual key |
| `--data-classification` / `--route-id` | no | unset | What a router handed this problem off with |
| `--reasoning-model-group` | no | discovered | Overrides the plan/verify gateway group |
| `--generation-model-group` | no | discovered | Overrides the solve gateway group |
| `--classification-model-group` | no | discovered | Overrides the classify gateway group |
| `--reasoning-fallback-group` | no | unset | Fallback group for plan/verify |
| `--generation-fallback-group` | no | unset | Fallback group for solve |
| `--classification-fallback-group` | no | unset | Fallback group for classify |
| `--system-prompt` | no | unset | System message for the plan/solve/verify calls |
| `--skill NAME` | no | none | Fetches a platform skill and prepends it to the system prompt; repeatable |
| `--otel-endpoint` | no | `$EVAL_OTEL_ENDPOINT` | OTLP gRPC endpoint for spans |

```bash
EVAL_AGENT_TOKEN=<TOKEN> EVAL_GATEWAY_KEY=<VIRTUAL_KEY> agents/.venv/bin/python -m reasoning_agent \
  --platform-url http://127.0.0.1:8000 --gateway-url http://localhost:4000 \
  --task "Evaluate the integral of 3x^2 from 0 to 2"
```

### `router` (`python -m classifier_router_agent`) - route by the shared task catalog, then short-circuit or hand off

| Flag | Required | Default | Purpose |
|---|---|---|---|
| `--platform-url` | yes | - | Eval platform base URL |
| `--token` | yes (or `$EVAL_AGENT_TOKEN`) | `$EVAL_AGENT_TOKEN` | This router's ingest token; the platform routes the request for it by the shared task catalog |
| `--problem TEXT` / `--task TEXT` | one of them | - | The problem to route and answer (`--task` is an alias) |
| `--gateway-url` | no | `$EVAL_GATEWAY_URL` or `http://localhost:4000` | The gateway its hand-off targets answer through (the router makes no model call itself, so it has no gateway key) |
| `--reasoning-agent-token` | for reasoning hand-offs | `$EVAL_REASONING_AGENT_TOKEN` | Ingest token of the reasoning agent it hands off to |
| `--reasoning-agent-gateway-key` | for reasoning hand-offs | `$EVAL_REASONING_AGENT_GATEWAY_KEY` | Gateway virtual key of that reasoning agent |
| `--chatbot-agent-token` | for chatbot hand-offs | `$EVAL_CHATBOT_AGENT_TOKEN` | Ingest token of the chatbot agent it hands off to |
| `--chatbot-agent-gateway-key` | for chatbot hand-offs | `$EVAL_CHATBOT_AGENT_GATEWAY_KEY` | Gateway virtual key of that chatbot agent |
| `--system-prompt` | no | unset | Recorded on the turn; the catalog route's prompts are generated from the catalog |
| `--skill NAME` | no | none | Fetches a platform skill and adds it to the recorded system prompt; repeatable |
| `--otel-endpoint` | no | `$EVAL_OTEL_ENDPOINT` | OTLP gRPC endpoint for spans; also forwarded to the hand-off subprocess |

```bash
EVAL_AGENT_TOKEN=<ROUTER_TOKEN> \
EVAL_REASONING_AGENT_TOKEN=<REASONING_TOKEN> EVAL_REASONING_AGENT_GATEWAY_KEY=<REASONING_VIRTUAL_KEY> \
EVAL_CHATBOT_AGENT_TOKEN=<CHATBOT_TOKEN> EVAL_CHATBOT_AGENT_GATEWAY_KEY=<CHATBOT_VIRTUAL_KEY> \
  agents/.venv/bin/python -m classifier_router_agent --platform-url http://127.0.0.1:8000 \
  --gateway-url http://localhost:4000 --task "What is the capital of Finland?"
```

A hand-off kind's credentials may be left out if no route can choose that kind. If a turn does route to a kind
whose credentials are missing, it ends in a visible error instead of misrouting. The router passes the request's
data classification and the route id to the child, so the child is classified at least as strictly. A Playground
spawn fills the credentials in from the router's configured hand-off agents, which must themselves be
playground-eligible.

**Provider API keys are not configured here.** Register a provider on the Providers page by the *name* of the
environment variable that holds its key (commonly `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, or `AZURE_OPENAI_API_KEY`),
then export that variable yourself in the environment you start the application from - see *Enterprise model
providers* above. An `azure-openai` provider additionally needs its Base URL and API version, set on the Providers
page itself (not as environment variables).

## Development

```bash
make dev        # hot reload
make test       # pytest (backend) + vitest (frontend)
make lint       # ruff, eslint, tsc, prettier
make format
```

`backend/app`: `ollama/` (the only code that talks to Ollama), `providers/` (the enterprise backend abstraction,
model references, secrets/redaction, the OpenAI and Anthropic adapters, and the router that picks a backend per
model), `traces/` (the agent ingest event contract), `core/` (the benchmark-run worker, scorers, metrics,
summaries, and the agent side: `eligibility.py`/`eval_resolution.py` for the never-self-judged invariant,
`eval_context.py` for rubrics and conversation context, `eval_worker.py` for the evaluation queue, and
`agent_summary.py`/`agent_export.py`), `api/` (FastAPI routes, including `ingest.py` and `agents.py`),
`models.py` + `alembic/` (SQLite schema and migrations).
`frontend/src`: `pages/`, `components/` (incl. hand-rolled SVG `charts/` and the `agents/` subcomponents), `api/`
(typed client, query hooks, SSE hooks for both runs and agents).
`agents/` (repository root, alongside `backend/` and `frontend/`): `eval_agent_sdk/`, the client agents use to
stream into the platform, plus the two reference agents (`chatbot.py`, `reasoning_agent.py`) - see
`agents/README.md`.
Design notes and specs live under `openspec/`: finished proposals are archived in `openspec/changes/archive/`
(including `2026-09-27-add-enterprise-model-providers/` and `2026-09-27-add-live-agent-evaluation/`), and the
synced capability specs are in `openspec/specs/`.

The backend tests need no Ollama and no real provider key: they use in-process fakes and, for the end-to-end tests,
fake HTTP servers that speak the real wire protocols - Ollama (`backend/tests/fake_ollama_server.py`, replaying a
recorded stream from `backend/tests/fixtures`) and OpenAI/Anthropic/Azure OpenAI (`backend/tests/fake_providers.py`).
An opt-in live smoke test against the *real* OpenAI, Anthropic and Azure OpenAI APIs
(`backend/tests/test_live_smoke_enterprise.py`) is skipped unless you export a real `OPENAI_API_KEY` /
`ANTHROPIC_API_KEY`, or all four of `AZURE_OPENAI_API_KEY` / `AZURE_OPENAI_ENDPOINT` / `AZURE_OPENAI_API_VERSION` /
`AZURE_OPENAI_DEPLOYMENT`, yourself; it never runs in CI. The agent
SDK and reference agents are tested the same way, from `backend/tests/` (`test_agent_sdk.py`,
`test_reference_agents.py`, `test_agent_e2e.py`), against fake Ollama/provider servers - importing the
separate `agents/` package directly rather than installing it, since it is meant to run inside a deployed agent's
own process, not inside this backend.

## Troubleshooting

- **"Ollama unreachable"** - start it (`ollama serve`) or set `OLLAMA_BASE_URL`. Local models are disabled meanwhile;
  enterprise models keep working.
- **A model is missing from the list** - press *Refresh* on Run setup after `ollama pull`.
- **Reasoning answers marked `unparseable` / truncated** - raise *Max output tokens* (thinking models can spend thousands
  of tokens before answering).
- **A provider shows "key not set"**, or a model is greyed out naming a missing variable - export that variable in the
  shell you start the application from, then **restart** the application. Exporting it in a different terminal, or
  after the process already started, has no effect on the running process.
- **"Authentication failed" when testing a provider or starting a run** - check the *value* of the variable named on
  the provider (typos, an expired key, extra whitespace); the platform never displays the key to compare it directly.
  If the error quotes OpenAI's own message (mentioning `platform.openai.com`) but you're using an **Azure** resource,
  the provider was registered with kind `openai` instead of `azure-openai`: that kind always calls the official
  OpenAI endpoint, regardless of Base URL, so an Azure key sent there is correctly rejected as not one of OpenAI's own.
- **Azure OpenAI "Test connection" says "no deployment to test"** - register at least one deployment name first;
  Azure has no provider-wide endpoint to check, so the test runs against a specific deployment.
- **Fetching a provider's model list fails** - the error is shown (rate limited, unreachable, or an invalid key), and
  you can still add a model by typing its id directly; nothing blocks that fallback.
- **`npm install` fails with `EACCES` on `~/.npm/_cacache`** - an old npm bug left root-owned files in your npm cache.
  Fix it with `sudo chown -R "$(id -u):$(id -g)" ~/.npm`, or install with a private cache:
  `npm install --cache /tmp/npm-cache` (or `npm_config_cache=/tmp/npm-cache make setup`).
- **An agent's turn stays "not evaluated"** - open it for the reason: `no_eligible_evaluator` means every
  configured evaluator also produced (part of) that turn; `agent_model_unknown` means the agent didn't report
  which model an LLM call used. Neither ever falls back to grading with the agent's own model.
- **An agent's turns aren't getting scored at all** - check whether a benchmark run is queued or running:
  evaluation pauses entirely while one is measuring models, and resumes once it finishes.
- **An agent shows "offline"** even though it's running - it hasn't sent an event recently (`last_seen_at`); check
  the ingest token and that the agent process can reach this platform's URL.
- **`401` from `/api/ingest/v1/events`** - the ingest token is wrong, was rotated, or the agent is paused (`403`
  names that explicitly). Rotating a token immediately invalidates the previous one.
