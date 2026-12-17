# Agent harness (config-first hosted agents)

The harness lets the platform **run agents itself from a declarative spec** instead of only observing agents you run
elsewhere. A hosted agent is configuration, not code: one `harness/v1` YAML document says which models it uses,
how it calls them, which tools it may reach, which guardrails and budgets bound it, and who owns it. The platform
validates the spec, stores it as an immutable revision, and executes it through one runtime that enforces all of
that at a single chokepoint.

Hosted turns are recorded through the same ingest path as external agents' turns, so sampling, evaluation,
monitoring, the turn drill-down and OTel tracing work the same for both.

This directory holds **data only**; the code lives in `backend/app/harness/`.

| Path | What it is |
|---|---|
| `reference/*.yaml` | Reference specs: hosted equivalents of the three script agents, plus classification, generation and Q&A examples |
| `schema/agent-spec.v1.json` | The published JSON Schema (generated: `make harness-schema`) |
| `org-baseline.yaml` | The org baseline policy, seeded into the database on first start |
| `connectors/kb_search/` | A reference knowledge-base MCP connector (keyword search over Markdown files) |

## Quick start

```bash
make harness-seed      # registers the classifier provider, the two reference connectors and every reference spec
```

The seed is idempotent. Hosted agents need `EVAL_GATEWAY_URL`, `EVAL_GATEWAY_ADMIN_KEY` and `EVAL_SECRET_KEY`.
Without them, registration still works, but invocations return `503 gateway_not_configured` or `no_scoped_key`.
Then invoke an agent from its page's **Test console**, or through the API:

```bash
curl -X POST localhost:8000/api/harness/agents/<id>/invoke -H 'Content-Type: application/json' \
  -d '{"input": "What is the capital of Finland?"}'
```

You can also register your own spec by pasting or uploading it under **Agents → Register a hosted agent from a
spec**, or with `POST /api/harness/agents {"spec": "<yaml>"}`.

## The spec

```yaml
apiVersion: harness/v1        # required; any other version is rejected
kind: AgentSpec
name: support-bot             # the agent's registered name (fixed for its lifetime)
profile: chatbot              # chatbot | reasoning | router | classification | qa | generation (= the agent's kind)
models:                       # task-scoped model slots, same shapes as a registered agent's declared models
  default: qwen3:8b           #   or {model: ..., params: {...}, fallback: ...}
instructions:
  system_prompt: You are a helpful assistant.
  skills: [tone]              # registered skills, prepended in order (exactly like the scripts' --skill)
driver: {type: single_shot, model: default}
connectors: []                # [{name, tools: [...]}] - the tools this spec may call
policies: []                  # see "Policies"
budgets: {max_llm_calls: 1, timeout_s: 120}
output: {}                    # {labels: [...]} or {json_schema: {...}}, used by output_schema policies
governance:
  owner: support-team
  data_classification: internal   # public | internal | confidential | restricted
  eval_gate: {suite: Starter suite, categories: [reasoning], min_pass_rate: 0.8}   # optional
```

Unknown fields are rejected with their path, so a typo such as `polices` can never silently switch a policy off.
Validation reports **every** problem at once. It runs in three layers: structure (the Pydantic models, which are
also the JSON Schema's source), cross-field rules (profile/driver agreement, every slot used and declared,
template variables, unique ids, supported policy hooks), and platform state (skills, connectors and tools,
providers per data classification, org caps and required policies, gate suites, hand-off targets).

Validate offline with any JSON Schema validator against `schema/agent-spec.v1.json`, or with
`POST /api/harness/validate`. The content hash is computed over the normalised document, so formatting, key order
and YAML versus JSON never change it.

### Profiles and drivers

| Profile | Driver | Notes |
|---|---|---|
| `chatbot` | `single_shot` | History is on by default (`driver.history: {enabled, max_turns}`) and is built from the session's prior **successful** turns |
| `classification` | `single_shot` | Requires `output.labels`; pair it with an `output_schema` policy |
| `generation` | `single_shot` | |
| `reasoning` | `pipeline` | Ordered `llm` and `tool` steps |
| `qa` | `pipeline` | Must retrieve through a declared connector (at least one `tool` step) |
| `router` | `router` | classify → one forced routing call for what the classifier cannot say → the task catalog's short-circuit, hand-off or error |

**Pipeline steps.** An `llm` step has a `model` slot, a `prompt` template, `system_prompt` (whether the composed
system prompt is sent), `record_thinking` and a `kind` span label. A `tool` step has a `connector`, a `tool` and
`arguments`, whose string values are templates. Templates may reference only `{input}` and
`{steps.<earlier-id>.output}`; write `{{` and `}}` for literal braces. Nothing else is accepted, including
`{input.__class__}`. The turn's output is the output of the step named by `driver.output`, or of the last step.

**Router.** Every router routes by the shared task catalog (*Task catalog*, below). It needs:

- `classifier`: a slot naming the classifier - a **custom-kind** provider's model, or a chat model;
- `routing_model`: the slot for the routing call;
- `rules: {catalog: tasks}`: the catalog it routes by;
- `handoff_targets`: its **hosted** hand-off agents, and `kind_map` for the catalog kinds it has no agent of its own
  for (for example `{qa: chatbot}`);
- optionally `routing`: `system_prompt` (appended to the generated routing contract as "Additional instructions"),
  `retry_prompt` and `max_attempts`.

Classic rules routing - inline rules, or a `resolve_route` connector, with `handoff_kinds` and `emit_difficulty` -
was removed: such a spec no longer validates, and a revision written that way can no longer be promoted or rolled
back to (`422 revision_invalid`).

A hand-off runs the target as its own governed turn, under its own identity, policies and budgets and in a new
session. The router records a `handoff_to_<kind>_agent` span naming the target in `gen_ai.transfer.target.name`; the
target's turn is traced inside that span, and the two runs are linked in the run ledger.

## Policies

Policies run at six hooks: `input`, `pre_model` (outgoing messages), `post_model`, `pre_tool` (arguments),
`post_tool` (result) and `output`. The org baseline's policies run first, then the agent's, in order. Each
redaction feeds the next policy, and **any deny stops the turn**. A denied turn is recorded as an error that names
the policy, and it is never evaluated.

| Type | Hooks | Does |
|---|---|---|
| `input_length` | `input` | Denies input over `config.max_chars` |
| `pattern_guard` | any | Denies or redacts text matching `config.patterns` |
| `pii` | any | Detects email addresses, phone numbers, Luhn-valid card numbers, IP addresses and national-ID-shaped numbers, plus personal names and postal addresses when listed (`person`, `address`, see below); redacts each with a typed placeholder (`[REDACTED_EMAIL]`, `[REDACTED_PERSON]`), denies, or only classifies |
| `output_schema` | `post_model`, `output` | Requires one of the declared labels (trimmed, case-insensitive, normalised to the declared spelling) or JSON matching a schema; `on_fail: deny`, or `retry_once`, which makes one corrective call before denying |

Every deny, redaction and budget stop is recorded on the run with its hook, policy, source and reason. The
original text is never stored.

**Names and addresses (`person`, `address`).** A `pii` policy finds personal names and postal addresses only when its
`config.types` list them; the default types are the five pattern-based ones, so existing policies are unchanged.

```yaml
- id: pii-confidential
  type: pii
  hooks: [input]
  action: classify
  classify_as: confidential
  config: {types: [email, phone, card, ip, national_id, person, address]}
```

- **How.** An English named-entity model (spaCy `en_core_web_sm`) runs inside the backend, with no network call,
  plus rules. A **name** is the model's person entity minus product, organisation and ID names ("Acme Cloud
  Console", "ORD-40011"), plus self-introductions the model misses in lower-case chat ("i'm alberto", "my name is
  ...", "Mr ...", a sign-off). An **address** is a street address (house number, street name and suffix, then any
  unit, locality and postcode), or a postcode: UK and Canadian forms on their own, and a US ZIP or Indian PIN only
  next to a place name or a word like "zip" or "pin code". A city or country on its own is never an address, and an
  invoice number like `ABC-202611` is neither.
- **Safe failure.** The model loads when the backend starts. A spec or baseline that lists `person` or `address` is
  refused (`pii_detector_unavailable`) when the model is not installed. When detection fails on a text (an error, or
  a text over `EVAL_PII_NER_MAX_CHARS`), the policy treats the text as personal data: `classify` raises the level,
  and `deny` and `redact` both deny (`pii_detection_failed`).
- **Quality and speed.** The labeled corpus `backend/tests/harness/fixtures/pii_entities.yaml` has 158 cases, 63 of
  which must not match. On the 30 held-out cases: names precision 1.00 and recall 0.92; addresses precision 1.00 and
  recall 1.00; no must-not-match case matched. The bars are recall and precision of at least 0.90 for names, and
  recall 0.90 and precision 0.95 for addresses. Latency on a 1 000-character message is p50 10.9 ms and p95 11.3 ms
  (development machine, CPU).
- **Limits.** English only. Uncommon names written without a cue can be missed, which is why the agent's own level
  stays the floor. Tool results are scanned too, so a knowledge-base passage that names a person raises its turn.

| Setting | Default | Purpose |
|---|---|---|
| `EVAL_PII_NER_MODEL` | `en_core_web_sm` | The spaCy pipeline used; `off` disables detection, so `person` and `address` fail validation |
| `EVAL_PII_NER_MAX_CHARS` | `100000` | Longer texts are not scanned and count as personal data |
| `EVAL_PII_PERSON_IGNORE` | - | More comma-separated words that mark an entity as a product, not a person |

**Budgets** are `max_llm_calls`, `max_tool_calls`, `max_total_tokens`, `max_cost_usd`, `timeout_s`,
`max_handoff_depth` and `max_concurrent_turns` (per agent). Each is checked *before* the call that would exceed
it, and tokens and cost are also checked after each call against actual usage. A turn that hits a budget ends as
`budget_exceeded`; one that runs past `timeout_s` ends as `timeout`. The effective limit is
`min(spec or platform default, org cap)`. A global cap on concurrent hosted turns comes from
`EVAL_HARNESS_MAX_CONCURRENCY` (default 8).

**The org baseline** (Harness → Org baseline, or `GET/PUT /api/harness/org-policy`) holds:

- org-wide policies;
- required policy ids;
- budget caps;
- allowed connectors;
- allowed providers per data classification (`local`, `custom`, provider names or `*`);
- whether gates are required on promotion and rollback.

The shipped baseline is permissive. Each change creates a new version, is audited, and applies from the next turn.
The compliance report lists the revisions a tighter baseline would reject, and any orphaned candidate gateway groups.

## Connectors

Connectors are platform-registered MCP servers (Harness → Connectors). There are two transports:

- `mcp_stdio`: a command, its arguments, a working directory relative to the repository root, and an interpreter
  (`agents_venv` or `backend`). The process gets a scrubbed environment containing `PATH` plus its credential
  references.
- `mcp_http`: a URL.

Credentials are **only** `${ENV_VAR}` references to the platform's own environment. Literal values are rejected,
and resolved values never appear in spans, run records or API responses.

The runtime makes every tool call itself. A call goes through only when:

- the spec lists the tool;
- the connector allowlists it;
- the connector is enabled;
- the org baseline allows the connector.

`pre_tool` and `post_tool` policies, the tool-call budget and the connector's timeout all apply. A crash or a
timeout fails only that call.

The reference connector, registered by `make harness-seed`, is:

- `kb-search`: `connectors/kb_search` (`search(query, top_k)`). Point `KB_CORPUS_DIR` at your own folder of
  Markdown files to search it instead.

## Governance lifecycle

```
draft --stage--> staged --promote [gate]--> active --(next promotion)--> retired --rollback--> active
```

- **Revisions** are immutable and numbered. Saving an unchanged spec (same hash) creates nothing. The profile and
  name never change.
- **Stage.** The platform syncs candidate gateway groups (`<slug>__candidate__<slot>`) for every slot whose model
  differs from the active revision's, and re-mints the agent's scoped key to include them. Test-mode invocations
  (`"mode": "test"`, or the console's *Test* switch) run the staged revision on those models. They are recorded only
  as test runs, never as live turns, metrics or evaluations.
- **Promote.** The new revision becomes active and the previous one is retired. The agent's declared models and
  hand-off targets follow the active revision, so the existing gateway sync, key minting, self-judging checks and
  `whoami` keep working. If the spec defines `eval_gate`, or the org requires gates, promotion first replays the
  suite's cases in test mode. It scores them with the platform's deterministic reference scoring and promotes only
  if the pass rate meets the minimum. Cases without an expected answer are unscored, and a gate with no scored case
  fails. Gates wait while a benchmark run is measuring.
- **Rollback** reactivates a previously active revision in one step, with no gate unless the org requires one.
- **Data-sharing acknowledgments.** Staging, promoting or rolling back to a revision requires the same
  acknowledgment as registration for every hosted provider its models use (slot model, fallback or tier).
  Otherwise the action is rejected with `422 ack_required` before anything changes. You can pass the acknowledgment
  with the request as `{"provider_acks": ["<provider>"]}`; the Harness tab offers *Acknowledge and …*. It is
  recorded on the agent and audited. Drafts need none, because a draft sends nothing.
- **Pause** is the kill switch: invocations and hand-offs to a paused agent are rejected. **Delete** is blocked while
  a hosted router hands off to the agent. Otherwise it removes the agent's revisions, runs and gateway groups.
- **Runs.** Every invocation, including hand-off children, test runs and gate runs, is one row in the run ledger,
  with its revision, spec hash, usage, policy decisions, spans and parent/child links (agent page → Runs). A live
  turn's drill-down links to its run.
- **Audit.** Every control-plane change is appended to an audit log: revisions, gates, connectors, the org baseline
  and hosted-agent lifecycle. The actor comes from the `X-Actor` header, or `unknown`. The API offers no way to
  edit or delete the log.

## Tiered model routing

A model slot can declare `low` / `medium` / `high` tiers instead of one model. The tier is chosen **per call, at
runtime, by the agent that owns the models**, from the difficulty of the request:

```
default-router-agent --(route + difficulty 0.62)--> chatbot-tiered:  0.35 <= 0.62 < 0.75 -> medium
                                                --> reasoning-tiered: each tiered slot maps 0.62 with its own thresholds
```

### Declaring tiers

```yaml
apiVersion: harness/v1
kind: AgentSpec
name: tiered-support-bot
profile: chatbot
models:
  default:
    tiers:
      low: qwen2.5:0.5b
      medium: qwen3:8b
      high: { model: '@azure-openai/gpt-5', fallback: qwen3:8b }
    default: medium            # used when the run has no difficulty
    thresholds: [0.35, 0.75]   # low < 0.35 <= medium < 0.75 <= high
driver:
  type: single_shot
  model: default
tiering:
  objective:
    quality_floor: 0.8            # target evaluation score (what learning aims for)
    max_cost_per_turn_usd: 0.02   # hard per-turn ceiling (enforced at runtime)
```

- A plain model reference still means one fixed model. Untiered specs, including the six existing reference specs,
  validate, hash and run exactly as before.
- **Thresholds.** There is one threshold between each adjacent pair of tiers, non-decreasing, in (0, 1]. A threshold
  of `1` keeps the tier above it declared but unreachable by difficulty.
- **Gateway groups.** Each tier has its own gateway group, `<slug>__<slot>__<tier>` (staged:
  `<slug>__candidate__<slot>__<tier>`). The agent's `declared_models` lists every tier as `<slot>__<tier>`, so
  provider acknowledgments, the org baseline's providers per data classification, and evaluator eligibility all apply
  to every tier. Slot names may not contain `__`.

### Where the difficulty comes from

1. **A router.** Every router rates the request's difficulty from the catalog's `difficulty.estimate` order (a
   classifier head, the routing call's estimate, then a deterministic heuristic). The score travels with the
   hand-off. The router never chooses the target's models.
2. **The agent's estimator.** When the agent is invoked directly, `tiering.estimator: {model: <untiered slot>}`
   makes one cheap rating call before the driver runs.
3. **Neither.** Each slot uses its `default` tier.

### The per-turn cost ceiling

Before each tiered call, the runtime estimates that call's cost on the selected tier. With 20 or more recorded calls
of that tier, it prices the model the gateway actually reported at their p90 completion tokens. Otherwise it uses
the reference's model name at `expected_completion_tokens`. The runtime steps down a tier while the estimate exceeds
what is left of the ceiling, and records the step-down (`cost_ceiling`). If even the lowest tier does not fit, the
turn ends `budget_exceeded`. The effective ceiling is the lowest of `tiering.objective.max_cost_per_turn_usd`, the
org baseline's `budget_caps.max_cost_per_turn_usd` and the run's `max_cost_usd`. A cloud tier with no known price is
never stepped down before the call, and the existing post-call cost budget still applies.

Every tiered call records its slot, selected tier, used tier, difficulty, source and any step-down reason on its span
(`harness.tier.*`) and in the run ledger. The Runs tab shows them as chips, and the Quality tab can filter by tier.

### Learning the thresholds: sweep, analyse, apply

Nothing adapts live. Thresholds change only through a reviewed revision:

1. **Sweep** (Tiering tab, or `POST /api/harness/agents/{id}/tiering/sweeps`). The sweep replays a test suite once
   per tier of the active or staged revision, forcing that tier, as `sweep` traffic (never live turns).
   - **Scoring.** Each answer is scored deterministically when the case has an expected answer. Otherwise the
     agent's own evaluators score it with its live rubric.
   - **Difficulty.** Each case's difficulty comes from a `difficulty:<0-1>` tag on the case, a difficulty-emitting
     router that hands off to the agent (its routing call only), or the agent's estimator.
   - **Cost.** You must confirm a budget that covers the shown estimate. The sweep stops if real spend reaches it.
2. **Analyse.** For each tiered slot and each of five difficulty bands, the analysis picks the cheapest tier whose
   sweep score meets the floor within the ceiling.
   - **When no tier fits both, the ceiling wins.** The analysis picks the best tier within it and reports a
     **floor-unmet finding**, for example: "0.80 needs `high` at $0.03 per turn; the best within $0.02 is 0.68".
   - **Live turns never change a recommendation.** Live evaluated turns are shown alongside. They flag a
     **live-divergence** finding when the recommended tier scores below the floor in practice.
   - **Tiers never go down as difficulty goes up.** The analysis turns the band choices into thresholds and a
     default tier, adjusting them so that holds.
3. **Apply.** The analysis creates a **draft revision** that differs only in thresholds and defaults. Review it,
   then stage, gate and promote it like any other revision.

### The reference pattern

`make harness-seed` also registers `chatbot-tiered`, `reasoning-tiered` and `default-router-agent`
(`reference/*-tiered.yaml`, `reference/default-router.yaml`). All their models are local:

| Agent | Slot | Models |
|---|---|---|
| `chatbot-tiered` | `default` | `low` qwen2.5:0.5b, `medium` qwen3:8b, `high` gemma4:e4b (thresholds 0.35, 0.75) |
| `reasoning-tiered` | `reasoning` (plan, verify) | `low` qwen2.5:0.5b, `medium` qwen3:8b, `high` gemma4:e4b (thresholds 0.3, 0.7) |
| | `generation` (solve), `classification` | qwen3:8b; qwen2.5:0.5b |
| `default-router-agent` | `routing`, `classification` | gemma4:e4b; the local `@classifier_model/classifier_model` |

`reference/default-router-llm.yaml` is the same router with Azure OpenAI `o3-mini` for both classification and
routing, and the local classifier as its shadow. It is not seeded. To use a cloud model anywhere:
1. Register the provider (for example Azure OpenAI as `azure-openai`, with its endpoint and key variable).
2. Start the gateway with that key variable in its environment.
3. Create a revision naming the model and acknowledge data sharing when asked.

## Task catalog

`catalog/tasks.yaml` is the shared definition of what a request to a hosted router can be. Every router on catalog
rules routes by it, so routing stays consistent whichever classifier a router uses. It keeps four questions apart:

| Dimension | Says | Decides |
|---|---|---|
| **guards** (`spam`) | is it allowed? | short-circuit, before any routing |
| **intent** (`chat`, `qa`, `support`, `reasoning`, `generation`, `classification`) | what is being asked | the *kind* of agent |
| **domain** (`sports`, `algebra`, ...; per intent) | about what | nothing; recorded and reported |
| **difficulty** (0-1; bands `simple` / `moderate` / `complex`) | how hard | the target's model *tier* |

`qa` is a general-knowledge question and goes to the `chatbot` kind. `support` (the user's account, billing, orders or
the product) goes to the documents-backed `qa` kind, such as `help-center-qa-hosted`. The two were split in catalog v5,
matching the llms routing taxonomy v2.

The catalog also holds `overrides` (for example `qa` + `complex` goes to `reasoning`) and `signals`, which map a
custom-kind classifier's heads and labels onto these dimensions. A signal reads one `head` (a key of the classifier's
results) and is either a guard (`guard` plus the `label` that triggers it) or a label -> value map for `intent`,
`domain` or `difficulty`. Stored catalogs that still say `when` for a guard's label load unchanged.

### A catalog router

```yaml
driver:
  type: router
  classifier: classification            # @classifier_model/classifier_model, or a chat model like @azure-openai/o3-mini
  routing_model: routing
  rules: {catalog: tasks}
  handoff_targets: [reasoning-tiered, chatbot-tiered]
  kind_map: {qa: chatbot, generation: chatbot, classification: chatbot}
  shadow_classifier: local_classifier   # optional: measured on every turn, never used
```

1. **Classify.**
   - A **custom-kind** classifier is called, and its results are translated through the catalog's `signals` map.
     A result below its `min_confidence` is discarded.
   - A **chat-model** classifier makes one forced `classify_request` call. Its instructions and allowed values are
     generated from the catalog, so it can only answer with declared ids.
2. **Complete.** Whatever intent, domain or difficulty is still missing (no signal, or below its `min_confidence`)
   comes from one forced `route_request` call on the router's routing model slot, limited to the missing fields. While the intent is
   unknown it is also asked for a domain. A classifier's domain is kept only when it belongs to the final intent.
3. **Difficulty.** Difficulty comes from the catalog's `difficulty.estimate` order, below.
4. **Resolve.** Guards are checked first. Then the intent gives a kind, an override may change it by difficulty band,
   and `kind_map` translates it. The catalog default is `error`. The router hands off with the difficulty, intent and
   domain.

The classify span says whether the classifier settled the turn:
- `harness.classify.outcome`: `decided`, `needs_routing` (the routing call fills in the rest) or `guarded`;
- `harness.classify.unresolved`: each field left to the routing call as `field:reason`. The reason is
  `below_min_confidence`, `no_signal`, `unmapped` (the head's label has no catalog value), `intent_unresolved` (a
  domain asked again because the intent is unknown) or a rejected difficulty candidate's reason. Example:
  `["difficulty:below_min_confidence"]`.

**Kinds and agents.** The catalog decides which *kind* of agent a request needs, and each router binds kinds to its
own agents. Validation requires every kind the catalog can route to to have exactly one hosted hand-off target, or a
`kind_map` entry (to another kind, or to `error`).

**Recording.** Every routed run records, for each dimension, its value, confidence and **producer** (how it was
obtained, never the router's role):

| Method | Meaning |
|---|---|
| `classifier_head` | a trained head's label through a signal map (with the head and raw label) |
| `llm_classification` | a chat-model classifier's answer, limited to catalog values |
| `llm_estimate` | a chat model asked to estimate something nothing measured (the completion call, or a classifier's difficulty) |
| `heuristic` | the platform's deterministic rules |
| `default` | nothing produced a value |

Each producer also names its model and step (`classify`, `complete` or `fallback`). Rejected candidates are kept with
their reason. The route span carries flat, filterable attributes: `harness.route.<intent|domain|difficulty>.method` and
`.model`, and `harness.route.band`. The Runs tab shows all of this, along with the decision and the catalog version
and hash.

### Where difficulty comes from

Difficulty picks the target's model tier, so where it comes from is a catalog decision:

```yaml
difficulty:
  estimate: [classifier, llm, heuristic]   # tried in order; the first acceptable value wins
  llm_min_confidence: 0.6                   # an LLM estimate counts only if the model states at least this confidence
```

- **`classifier`** is a head mapped to scores in `signals`. The shipped catalog maps the local classifier's
  `difficulty` head: `{head: difficulty, difficulty: {simple: 0.15, moderate: 0.55, complex: 0.85}, min_confidence:
  0.7}`.
- **`llm`** is the classifier's or the completion call's estimate. The generated schemas ask for a confidence, and it
  is required when a minimum is set. An estimate with no confidence, or a low one, is rejected (`no_confidence` or
  `below_min_confidence`) and the next method is used.
- **`heuristic`** is the length and keyword rules.

Leave `llm` out of the order and no model is ever asked for difficulty. A catalog without these fields behaves as
`[llm, heuristic]` with no minimum.

### Editing the catalog

Harness page → **Task catalog**, or `PUT /api/harness/catalog/tasks`.
- **Versioning.** Each save is a new, audited version and applies to every catalog router's next turn.
- **Impact check.** A save that would leave a router unable to hand off a kind is refused with an impact report,
  unless you accept the impact.
- **Seeding.** The file here is only the seed for version 1. `make harness-seed` never overwrites a catalog edited on
  the platform.

### Improving the local classifier

1. Run a router with a strong classifier and the local classifier as its `shadow_classifier`.
   `reference/default-router-llm.yaml` does exactly this with Azure OpenAI.
2. The router's **Tiering** tab shows **classifier agreement** per dimension, with the disagreements. A dimension the
   local classifier does not produce shows as *not covered*. The section appears only while the router's active
   revision runs a `shadow_classifier`; a router without one is checked by the improvement loop instead.
3. **Export the labelled dataset** (JSONL: text, `intent`, `domain`, band, each with its producer and confidence).
   - Filter by method and model, for example `method=llm_classification&model=@azure-openai/o3-mini`, so the
     labels come only from the strong classifier and not from estimates.
   - Guarded inputs and inputs a policy withheld are excluded.
   - The text is the recorded, redacted input.
4. Retrain the heads in the `llms` repository (its routing taxonomy, `tasks/routing/taxonomy.yaml`, uses the
   catalog's ids) and map them in the catalog's `signals`. Pick each `min_confidence` from the llms evaluation's
   coverage and accuracy table. Every catalog router uses the new heads from its next turn, with no router change.

### The classifier improvement loop

The steps above, run continuously and with a person in charge: a router that routes with the local classifier
gets an independent label on every turn from one of its own evaluators (`gemma4:e4b` on
`classifier-router-agent-hosted`), and the platform turns disagreement into reviewed data. The labeller is asked
after the turn, by a background worker, so routing, the answer's latency and the router's budgets are unchanged, and
the router's spec needs nothing extra. Open it on the router's **Improvement** tab. Each turn's page shows the
routing check next to the answer's score.

1. **Qualify the labeller.** Run the llms routing evaluation for the evaluator's model and upload its JSON report
   (`POST /api/harness/improvement/labeller-reports`, body `{"report": ...}`):

   ```bash
   cd ../llms && .myenv/bin/python -m classifier_model.route_eval --gold datasets/routing/gold.csv \
     --backend "llm:http://localhost:11434#gemma4:e4b"
   ```

   The platform recomputes the gates from the measured values - intent macro-F1 0.85, label 0.80, difficulty exact
   0.70, within one level 0.95 - for the taxonomy the router's classifier serves.
2. **Enable the loop** (`PUT /api/harness/agents/{id}/improvement`, optionally with `"labeller": "<evaluator>"`).
   The labeller is one of the router's evaluators: the one named, or else the first with a passing report. Enabling
   is refused, naming each reason, without a custom-kind classifier, without an evaluator, with a labeller that is
   not one of the router's evaluators, or without a passing labeller report. Settings: report schedule (7 days), audit
   rate (0.02), and the strictest data classification it may use (`confidential`).
3. **Labelling and comparison.** A background worker takes each new finished live routed turn once (at most 50 a
   tick) and asks the labeller to classify its recorded input. The call goes through the gateway on the evaluator's
   group with the platform evaluator key, like a judge call, and only for turns whose classification the org
   baseline allows on the labeller's provider. The answer must follow the catalog's labeller schema (a JSON-schema
   `response_format`, which Ollama enforces); an invalid one is asked again once. The label is stored with the run,
   then compared per intent, domain and difficulty band with the classifier's own answer (kept even below its
   `min_confidence`):
   - agreed, classifier unsure: a training row with that value;
   - disagreed: a review item;
   - agreed, classifier confident: nothing, except a deterministic audit sample.

   Guarded, denied and withheld turns, turns above the classification limit, and answers still invalid after the
   retry are skipped. A gateway outage stops the pass at that turn and resumes it on a later tick, so no turn is lost.
   A turn still running holds the pass until it finishes. The classifier's own prediction never becomes a label on
   its own.

   **Which model does what.** The labeller must not be the model that writes the classifier's teacher data. If it
   were, it would share the classifier's learned mistakes and agree with them, so they would never reach review. The
   platform already keeps an evaluator out of the router's own models.

   | Role | Model | Why |
   |---|---|---|
   | Teacher (llms `--teacher`/`--checker`) | qwen3:8b, thinking off | cheap bulk generation |
   | Routing model (`router.yaml`) | qwen3:8b, thinking off | on the answer path for deferred turns: about 2.5 s a call, where gemma4:e4b takes about 9 s; its answers are never labels |
   | Evaluator and labeller | the router's evaluator (gemma4:e4b on the hosted router) | independent of the teacher; asked after the turn |
   | Gold | people | never model-labelled |
4. **Review.** Confident disagreements come first. A reviewer accepts the classifier, accepts the labeller, picks
   another catalog value or discards, and sends the turn to training data or to the router's fresh gold set - never
   both.
5. **Health report**, on schedule and on demand: how much each head decided on its own, agreement split by confident
   and deferred turns, accuracy against reviewed labels by confidence band, the queue, and findings
   (`low_agreement`, `recall_drop`, `calibration_gap`, `uncovered`) that name taxonomy cells, with a suggested
   `--extra-batches` command for the llms build. A scheduled report covers the time since the previous scheduled
   one; *Report now* covers the last schedule's length (7 days by default) up to now and does not move the
   schedule. Every report is kept, and the panel can open any of them.
6. **Export and retrain.** The export gives a training CSV and a gold CSV in the llms columns. Build with it:
   `prepare_routing.py ... --platform-rows platform-train.csv`, then train the heads. The platform's gold stays here,
   as the release test set.
7. **Release.** Serve the retrained heads on their own port (`python -m classifier_model.server --port 8766
   --artifacts artifacts-candidate`), register that endpoint as a custom-kind provider, then register it as a
   candidate with its training cut-off (`POST /api/harness/agents/{id}/releases`). Evaluating it classifies fresh
   gold and the rows labelled after the cut-off with both the candidate and the current classifier:
   - it **passes** when no head's fresh-gold accuracy is more than 0.01 below the current one's (and, with an attached
     llms report, no head's frozen-gold macro-F1 is more than 0.02 below);
   - a head with fewer than 30 rows is *insufficient*, and a release none of whose gates could be judged cannot be
     promoted.
8. **Promote or roll back** - always a person's decision. Promotion points the production classifier provider at the
   candidate and saves a catalog version with the recommended `min_confidence` values (editable before confirming),
   in one audited step, after listing every router that uses that classifier. Rollback restores the previous
   endpoint and thresholds in one step.

Nothing changes routing automatically, and the taxonomy never changes automatically: an `uncovered` finding is a
proposal for a person.

#### The Improvement tab: what each section is for, and what you do

The tab's three working sections form one cycle. **Classifier health** finds where the classifier is weak. The
**Review queue** turns the disputed turns into labels a person checked. **Classifier releases** safely puts a
classifier retrained on them into production.

```
live turns --> labeller checks each one --> agreements: nothing to do (a training row if the classifier was unsure)
                                        --> disagreements --> Review queue --> training data / fresh gold
Classifier health (weekly): where is it weak?  -->  retrain in llms  -->  Classifier releases: test, promote, roll back
```

The example below follows one problem through all three: the router keeps sending billing questions to the chat
agent.

##### Classifier health: where is the classifier weak?

A report, every schedule period (7 days by default) or on demand with **Report now**, that sums up the period and
names weak spots precisely enough to build targeted training data. Every report is kept; pick an earlier one from
the **Report** list.

Example: *120 routed runs; the classifier decided intent on its own in 85%*, with these findings:

| Finding | Meaning |
|---|---|
| `low_agreement`: intent, 12 of 30 in support/product | the classifier and the labeller often disagree on support questions |
| `recall_drop`: support 0.90 → 0.60 | against reviewed labels, the classifier recognises support requests less often than at the previous report |
| `calibration_gap`: confidence 0.9-1.0, accuracy 0.17 | the classifier says it is over 90% sure but is mostly wrong there, so that confidence cannot be trusted |
| `uncovered`: intent `billing` × 6 | the labeller found requests no catalog intent fits - possibly a new intent |

It ends with a suggested build option, such as `--extra-batches product=2`.

**What you do:**
1. Read the findings and decide whether they are worth acting on. A low agreement over a handful of turns may be
   noise.
2. To retrain, click **Export training and gold data** in the Review queue section and download the training CSV.
3. Retrain in the llms repository with that CSV and the suggested `--extra-batches` option.
4. For an `uncovered` finding, decide whether the catalog needs a new intent. The platform never changes the catalog
   on its own.

##### Review queue: settle the disputed turns

The labeller is a second opinion, not the truth. When it disagrees with the classifier, a person decides who is
right, and only that decision becomes a label the platform trusts.

Example: for *"I was charged twice, how do I get my money back?"* the classifier said intent `chat` at 0.97
(confident) and the labeller said `support`. The disagreement is queued; confident disagreements come first, since
they are the likeliest misroutes. The queue also holds a small **audit** sample of agreements (2% by default),
because two models can be wrong together.

**What you do:** read the input, then for each item:
1. **Decide the value:** **Classifier right**, **Labeller right**, choose another catalog value and **Set**, or
   **Discard** an input that is junk. Here: **Labeller right** (`support`).
2. **Choose where it goes:**
   - `train`, the usual choice: it teaches the next classifier;
   - `gold`, for a clear, representative example you want in the test set every future classifier is measured on.

   A turn never goes to both.

A few minutes a few times a week is enough. Agreements need nothing from you: one where the classifier was unsure
becomes a training row on its own. An empty queue means every labelled turn agreed with the classifier and none was
sampled for audit.

##### Classifier releases: put a retrained classifier into production safely

A retrained classifier can fix support questions and quietly break another intent. A release must show it is at
least as good before it serves live traffic, and it can be undone.

Example: you retrain with last month's reviewed rows plus extra support batches, and serve the candidate on its own
port (`python -m classifier_model.server --port 8766 --artifacts artifacts-candidate`).

**What you do:**
1. **Register** the candidate: its endpoint as a custom-kind provider (**Candidate provider**), and its **Training
   cut-off**, so that only rows it never trained on are used to test it. The cut-off is entered in your browser's
   time zone (the field names it, e.g. `Asia/Kolkata`) and stored in UTC; through the API, give an ISO time with its
   offset (`2026-12-15T21:00:00+05:30`). Use the moment you exported the training CSV.
2. **Attach frozen-gold reports** (optional) under the release's *Frozen-gold reports*: the llms `route_eval` JSON
   for the candidate and for the current classifier, both on the llms hand-checked `gold.csv` (which the build keeps
   out of training):

   ```bash
   cd ../llms
   .myenv/bin/python -m classifier_model.route_eval --backend classifier --artifacts artifacts-candidate --out reports/routing/candidate
   .myenv/bin/python -m classifier_model.route_eval --backend classifier --artifacts artifacts --out reports/routing/current
   ```

   The current classifier's report can be left out once a promoted release holds one.
3. **Evaluate**, choosing what decides it (**Evaluate on**):
   - **Fresh gold** - the turns you sent to gold in the review queue, classified by both the candidate and the
     current classifier. Passes when no dimension's accuracy is more than 0.01 below the current one's; a dimension
     with fewer than 30 rows is *insufficient*.
   - **Frozen gold** - the attached reports: passes when neither intent nor label macro-F1 is more than 0.02 below
     the current classifier's. Offered once the candidate's report is attached. Useful before fresh gold has 30
     rows per dimension.
   - **Both** (the default once a report is attached) - every gate above.

   Either way the rows labelled after the cut-off are classified too, for the recommended thresholds, and the
   candidate is never served live. A release none of whose chosen gates could be judged cannot be promoted.
4. **Promote...** a passed release. You see every router that will switch, and the `min_confidence` values measured
   for the candidate, which you can edit. **Confirm promotion** moves the classifier endpoint and saves those
   thresholds as a new catalog version in one audited step, because thresholds only make sense for the model they
   were measured on.
5. Watch the next health report: in the example, support recall should recover.
6. **Roll back** if anything is off. One step restores the previous classifier and its thresholds.

Nothing is promoted automatically.

##### Your part, in short

| When | Where | You |
|---|---|---|
| Weekly | Classifier health | read the findings; decide whether to retrain, and about catalog changes for `uncovered` |
| A few times a week | Review queue | settle disagreements and audit items, sending each to `train` or `gold` |
| When retraining | llms repository | build with the exported training CSV and the suggested batches |
| After retraining | Classifier releases | register, evaluate, promote with reviewed thresholds - or roll back |

Everything else runs on its own: labelling each turn, sorting agreements from disagreements, recording training
rows for unsure agreements, and the scheduled report.

### Running suites through a router in batches

A hosted router's **Suite batches** tab replays test suites through it, so the router, its live evaluation and the
improvement loop get traffic without anyone typing it. Pick one or more suites - each one is a batch - and the batches
run one after another in the order you picked them; inside a batch the cases are sent one at a time, so a local model
never has two requests at once, and a batch waits while a benchmark measurement runs.

- **Live** mode sends each case to the active revision as an ordinary turn: it appears under *Live*, the agent's
  evaluators score it with the case's expected answer as the reference, and - with the loop on - its routing decision
  is checked like any other turn. **Test** mode runs the staged revision and keeps the runs in the ledger only.
- With *Add the answer-format instruction* (on by default) the prompt carries the same suffix a model evaluation run
  adds ("Respond with exactly one of these labels...", "end with `Final answer: `..."), so classification and
  reasoning answers are also scored exactly; the router sees that suffix too. Generation cases are left to the live
  evaluation.
- One batch run per agent at a time. **Cancel** stops it before its next case; a run cut off by a server restart is
  shown as *interrupted*.

The three built-in suites suit this: *Starter suite*, and *Starter suite - low complexity* / *- high complexity*,
which cover classification, reasoning, question answering and generation and tag every case `difficulty:0.2` or
`difficulty:0.8` - running both shows whether the router sends easy and hard requests to different tiers.
QA cases are reasoning cases with a short exact answer, tagged `qa`.

API: `POST /api/harness/agents/{id}/batches` with `{"suite_ids": [...], "mode": "live", "format_prompts": true}`,
`GET .../batches`, `GET .../batches/{batch}` (with its cases) and `POST .../batches/{batch}/cancel`.

## Data classification and allowed providers

The org baseline's `allowed_providers` decides which providers each data classification may reach. The shipped
baseline allows any provider for `public` and `internal`, but only `local` and `custom` for `confidential` and
`restricted`. It is enforced **before every model and classifier call**, for the request being served, not only when a
spec is saved.

1. **Classify the request first, locally.** The level is the strictest of:
   - the agent's `governance.data_classification`;
   - the caller's `data_classification` on invoke (it can only raise the level);
   - every input `pii` or `pattern_guard` policy (org or agent) with `classify_as` that matches the raw input;
   - the level a parent router passes on a hand-off.

   No model is called for this. The shipped baseline's `pii-confidential` policy (`action: classify`, detect only)
   makes any request containing personal data `confidential`.
2. **Check every call.** A provider the baseline does not allow for that level is never sent the request.
   - **Policy fallback.** A slot whose model declares `policy_fallback` uses that model instead (checked the same
     way).
   - **Refusal.** A slot without one refuses the call, and the turn ends `denied`.
   - **Tiers and shadows.** A tier on a disallowed provider is skipped for the nearest allowed tier. A shadow
     classifier on a disallowed provider is skipped.
   - **Gateway fallbacks.** A slot's gateway `fallback` on a disallowed provider is dropped for that call.
3. **Live evaluation** never sends a hosted turn to an evaluator its level does not allow. That judge is recorded as
   skipped with the reason `provider_not_allowed`.

```yaml
models:                        # policy_fallback: used whenever a request may not reach Azure
  classification: {model: '@azure-openai/o3-mini', policy_fallback: '@classifier_model/classifier_model'}
  routing:        {model: '@azure-openai/o3-mini', policy_fallback: gemma4:e4b}
governance:
  data_classification: internal
```

Each fallback is a model of its own: it is checked against the baseline, gets its own gateway group
(`<agent>__<slot>__policy`) and is covered by the agent's scoped key. A tiered slot may declare one too, used when
none of its tiers is allowed. Only a router's classifier may fall back to a custom-kind classifier. A router's
`shadow_classifier` may likewise be given as a model reference (`'@classifier_model/classifier_model'`) or a slot.
`governance.policy_fallbacks` (slot to slot) is deprecated: stored revisions keep working, new specs are rejected.

- **Validation.** A slot whose model is not allowed for the agent's own level is valid only with an allowed fallback
  (or, for a tiered slot, an allowed tier).
- **Recording.** Every run records its level and the reasons for it (`agent`, `caller`, `policy:<id>`, `parent`). It
  also records each `substitute`, `restrict_fallback` and `deny` decision with the provider, level and baseline
  version.
- **Traces.** The root span carries:
  - `harness.data_classification`: the level;
  - `harness.data_classification.reasons`: what set it, for example `agent,caller` or `agent,policy:pii-confidential`;
  - `harness.data_classification.caller`: the caller's `data_classification`, only when one was sent, whatever its
    effect;
  - `harness.data_classification.caller_ignored`: `true` when the caller's label was looser than the agent's own;
  - `harness.data_classification.pii_types`: the personal-data types a `pii` policy found, for example `email,person`
    (type names only, never the values).

  A substituted call carries `harness.model.substituted_from`. In Tempo, for example:
  `{ span.harness.data_classification.caller = "restricted" }`.

## One control plane for hosted and external agents

The classification, allowed-providers, policy-fallback, org-policy and budget rules above are the **shared control
plane** (`backend/app/control/`, add-shared-control-plane). The hosted runtime calls it in-process for every call;
the gateway's control guard calls it for every model call of an **external** agent (`/api/control/v1/decide`), so
an external agent and a hosted one with the same level, input, model and baseline get the same decision. Both
runtimes' decisions go to one ledger, shown on each agent's Governance tab.

- **The task catalog** is shared too: an external router asks `POST /api/control/v1/route` for a route from the
  same catalog version hosted routers use. Hosted routers always route by the catalog;
  `require_catalog_routing: true` in the org baseline marks an external router's turns `ungoverned`
  (`catalog_bypass`) when they hand off without a catalog route.
- **Connectors** registered here are callable by external agents through
  `POST /api/control/v1/connectors/{name}/tools/{tool}`, limited by each agent's connector allowlist and the
  org's `allowed_connectors`; the platform injects the credentials.
- **The org floor for external agents** is `min_external_enforcement` (`enforce`, or `monitor` to let an agent be
  observed before it is enforced).

```yaml
# org baseline additions (both omitted from the stored form at these defaults)
min_external_enforcement: enforce
require_catalog_routing: false
```

## Traces

With `EVAL_OTEL_ENDPOINT` set, hosted turns and SDK-instrumented external turns emit the same span tree, following the
[OpenTelemetry GenAI semantic conventions](https://github.com/open-telemetry/semantic-conventions-genai/blob/main/docs/registry/attributes/gen-ai.md):

| Span | When | Key attributes |
|---|---|---|
| `invoke_agent <agent>` | the turn's root (`invoke_workflow <agent>` when the driver declares a `workflow_name`) | `gen_ai.operation.name`, `gen_ai.agent.name` / `.id` / `.description`, `gen_ai.conversation.id` (the session), `gen_ai.agent.invocation.root` (top-level turns only), `harness.*` |
| `chat <model>` | each model call | `gen_ai.request.model` (the concrete model the gateway called), `gen_ai.provider.name`, `gen_ai.usage.*`, `eval.kind`, `eval.cost` |
| `execute_tool <tool>` | each tool call (kind INTERNAL) | `gen_ai.tool.name` / `.type` / `.description`, `gen_ai.tool.call.arguments` / `.result`, `gen_ai.agent.name` (the agent that called the tool) |

- **Agent vs tool.** `gen_ai.agent.*` always names the agent the span belongs to, or the caller of a tool. It never
  names a tool or a hand-off's target.
- **Tool types.** `function` is a local function, such as the router's `route` lookup or `short_circuit`. `extension`
  calls something outside the agent: a connector tool, the classifier service, a hand-off.
- **Connector tools** are named `<connector>.<tool>`, for example `execute_tool kb-search.search`, with
  `control.connector`.
- **The classifier** (`execute_tool classify`) names its model in `gen_ai.request.model` and its endpoint in
  `server.address` / `server.port`.
- **Hand-offs** follow the agent-transfer convention. `execute_tool handoff_to_<kind>_agent` keeps the router in
  `gen_ai.agent.name` and names the target in `gen_ai.transfer.target.name`, with mode `return_to_caller`. Its
  arguments are the signal the target receives, and it lasts the whole hand-off. The target's own turn (`invoke_* <target>`,
  not marked as root) is traced inside it, in the router's trace, so one trace shows the routing and the answer:

  ```
  invoke_workflow classifier-router-agent-hosted
  ├─ execute_tool classify
  ├─ chat ollama_chat/qwen3:8b            only when the classifier left something unresolved
  ├─ execute_tool route
  └─ execute_tool handoff_to_qa_agent     -> help-center-qa-hosted
     └─ invoke_workflow help-center-qa-hosted
        ├─ execute_tool kb-search.search
        └─ chat <model>
  ```
- **Providers.** `gen_ai.provider.name` comes from the gateway's provider prefix of the concrete model: `ollama_chat/`
  gives `ollama`, `azure/` gives `azure.ai.openai`, and `openai/` and `anthropic/` give themselves. It is left out
  when the model has no known prefix.
- **Failures** set the span status, `error.type` (`_OTHER` when there is no finer class) and `eval.error`, the message.
- **Older traces** keep their original names (`agent.turn`, `gen_ai.chat`, a bare tool name); stored traces are never
  rewritten.

## Parity with the script agents

`reference/chatbot.yaml` and `reasoning.yaml` reproduce `agents/chatbot.py` and `reasoning_agent.py`. The router
needs no parity case: `reference/router.yaml` and `agents/classifier_router_agent.py` both route by the platform's
shared task catalog, so there is no separate script-side routing to compare. The golden parity
suite (`backend/tests/harness/parity/`) runs each script and its spec against the same scripted responses. It
compares their `turn.start` and `turn.end` events, their ordered spans (name, kind, model, tool, arguments, result)
and every outgoing message. The intended differences are asserted explicitly:

1. **Both chatbots go through the gateway** (add-shared-control-plane) and record the gateway-reported concrete
   model, `ollama_chat/qwen3:8b` - the script no longer calls Ollama directly, so the former model-name deviation
   is gone.
2. **Suite replay** (`--suite`) becomes one `invoke` per case with a `reference`.

## Troubleshooting

| Symptom | Cause |
|---|---|
| `503 gateway_not_configured` | `EVAL_GATEWAY_URL` is unset |
| `503 no_scoped_key` | `EVAL_SECRET_KEY` is unset, or key minting failed (see the registration response's `gateway_key_mint`). Fix the gateway, then `POST /api/harness/agents/{id}/rotate-key`, which re-creates the agent's gateway groups and mints a new key |
| Turn `denied` by `org_allowed_providers` | The request's data classification does not allow that model's provider and the slot has no allowed `policy_fallback`. Add a local `policy_fallback` to the slot, or check the run's classification reasons |
| `422 ack_required` on stage, promote or rollback | The revision uses a hosted provider not acknowledged for this agent. Repeat the request with `provider_acks`, or use *Acknowledge and …* on the Harness tab |
| `422 forced_tier_live` | `force_tier` / `force_difficulty` are accepted only with `"mode": "test"` |
| `budget_exceeded: per-turn tier cost ceiling` | Even the lowest tier's estimated cost exceeds what is left of the ceiling. Raise `max_cost_per_turn_usd` or add a cheaper (local) tier |
| `422 no_difficulty_source` on a sweep | Tag cases `difficulty:<0-1>`, register a router that hands off to the agent, or declare `tiering.estimator` |
| `422 budget_not_confirmed` on a sweep | The confirmed budget is below the estimate; the response carries the estimate per tier |
| `409 no_active_revision` | The first revision is still waiting on its evaluation gate (see the Harness tab) |
| `409 session_busy`, `429 concurrency_limit` | A turn for that session is already running, or the per-agent or global concurrency cap is reached |
| A connector tool times out on its first call | `mcp_stdio` connectors start per call. Raise the connector's `timeout_s` for slow-starting servers |
| `classifier_slot` validation error | Register the classifier as a `custom`-kind provider (the seed registers `classifier_model` with its `classifier_model` model, using `EVAL_CLASSIFIER_URL`) |
