# Design: a shared task catalog for hosted routers

## Context

See proposal.md for motivation. The relevant current state, from the two unarchived harness changes:

- **The router driver** (`drivers/router.py`):
  - It classifies through a custom-kind slot (`ctx.classify`, POST `/classify`).
  - It makes one forced routing call (`resolve_route` tool schema, defined by the driver) that adds `complexity`
    and, with `emit_difficulty`, `difficulty`.
  - It resolves through inline rules (`resolve_inline`) or the `routing-rules` MCP connector, then short-circuits or
    hands off by `target_kind`.
  - Validation requires the classifier slot to be custom-kind.
- **The local classifier** (`llms/classifier_model`) has two heads: `spam` (ham/spam) and `ag_news` (World, Sports,
  Business, Sci/Tech). It has no intent head and no maths or code labels.
- **Hand-offs** pass `{difficulty, source}` (`RunContext.route_signal`). The target picks its own tier from it.
- **Versioned platform documents** already have a pattern: the org baseline. It has append-only rows, a content
  hash, seeding from a repo file, an audit trail and a compliance report.
- **Run ledger.** `harness_run` holds spans, tier choices and difficulty.

## Goals / Non-Goals

**Goals:**
- One catalog defines guards, intents, domains, difficulty bands and kind overrides for every catalog router.
- Route resolution is a pure function of (catalog version, normalised signal, the router's `kind_map` and targets).
  The classifier only affects the signal.
- A custom-kind classifier and a chat-model classifier are interchangeable in the classifier slot.
- Every signal records its source and confidence, so a local classifier can be measured and improved.

**Non-Goals:**
- **Changing anything under `agents/`.** That includes `routes.yaml`, the script router and the hosted
  connector-rules router.
- **Training classifier heads.** The platform exports data; training happens in the `llms` repository.
- **Pinning a router revision to a catalog version.** The catalog floats; see D3.
- **Catalog-driven routing for the script agent.**
- **Per-tenant catalogs.** Named catalogs are supported, but only `tasks` is shipped.

## Decisions

### D1: The catalog document

```yaml
apiVersion: harness/v1
kind: TaskCatalog
name: tasks
description: What a request to a hosted router can be.

guards:                                   # evaluated first, in order; first triggered one short-circuits
  - id: spam
    description: Unsolicited advertising, scams or phishing.
    action: short_circuit
    response: This message looks like spam and was not forwarded to any agent.

intents:
  chat:
    description: Greetings, small talk, thanks, opinions and conversational follow-ups.
    examples: ["hi there", "thanks, that helped", "what do you think about that?"]
    target_kind: chatbot
  qa:
    description: A factual question answered from general knowledge or documents.
    examples: ["What is the capital of Finland?", "Who won the 2022 World Cup?"]
    target_kind: qa
    domains: [world, sports, business, sci-tech, product]
  reasoning:
    description: A problem needing several steps - maths, logic, code or planning.
    examples: ["What is 17 * 23?", "Solve 2x + 3 = 11", "Plan a 3-city trip under $2000"]
    target_kind: reasoning
    domains: [arithmetic, algebra, geometry, probability, logic, code, planning]
  generation:
    description: Write, rewrite, summarise or translate text.
    examples: ["Summarise this article", "Draft release notes for v2"]
    target_kind: generation
    domains: [summarise, draft, rewrite, translate]
  classification:
    description: Assign a label from a given set to a given text.
    examples: ["Is this ticket about billing or a bug?"]
    target_kind: classification

default: {action: error}                 # unknown intent: never guess

difficulty:
  bands:
    - {id: simple,   from: 0.0,  to: 0.35}
    - {id: moderate, from: 0.35, to: 0.75}
    - {id: complex,  from: 0.75, to: 1.0}

overrides:
  - {intent: qa, band: complex, target_kind: reasoning}   # a multi-hop "why/compare" question needs the pipeline

signals:                                  # how a custom-kind classifier's heads map onto the catalog
  - head: spam
    guard: spam
    when: spam                            # the label that triggers the guard
    min_confidence: 0.8
  - head: ag_news
    domain: {World: world, Sports: sports, Business: business, Sci/Tech: sci-tech}
    min_confidence: 0.6
  # A future `intent` head in the local classifier would be mapped like this, and used with no router change:
  # - head: intent
  #   intent: {chat: chat, qa: qa, reasoning: reasoning, generation: generation, classification: classification}
  #   min_confidence: 0.7
```

- **Bands are half-open** (`[from, to)`, the last one closed). This matches the tier thresholds, and they are named so
  overrides and reports read naturally.
- **Guards carry a description,** because a chat-model classifier needs it. A custom classifier reaches a guard only
  through a `signals` entry.
- **A domain belongs to an intent.** A domain from the classifier is kept only if the final intent declares it.
  `ag_news` `Sports` means `sports` for `qa`, but nothing for `reasoning`. A discarded domain is recorded with the
  reason `not_a_domain_of_intent`.

*Alternatives considered:*
- *Intents as a free-form list of rules, like `routes.yaml`.* Rejected: it reintroduces mixed dimensions.
- *Difficulty as a dimension of target choice.* Rejected: difficulty picks tiers. The only exception is an explicit
  override.

### D2: Storage: versioned rows, like the org baseline

- **Table:** `harness_task_catalog` (name, version, document, hash, updated_by, updated_at). It is append-only, and
  the highest version per name is in force.
- **Seeding:** `ensure_catalog_seeded` loads `harness/catalog/tasks.yaml` as version 1 of `tasks` when no row exists
  (at app start, like the baseline).
- **Saving:** a `PUT` with an unchanged hash is a no-op. A changed one creates the next version and the audit event
  `catalog.update`.
- **Impact report:** the same validation as a router spec's, D7, run against the new document for every hosted agent
  whose active revision uses catalog rules. A non-empty report refuses the save unless `accept_impact: true` is
  passed.

*Alternative considered: read the YAML file at runtime.* Rejected: no versions, audit or impact check, and every
backend replica would need the file.

### D3: Routers follow the latest catalog version

- **Floating, not pinned.** The user requirement is "routes logic is consistent" across routers, so a catalog edit
  applies to all of them on their next turn.
- **Reproducibility comes from the run record.** Every run records the catalog version and hash (D9), which keeps
  routing reproducible after the fact.
- **Breakage is prevented at save time** by the impact report (D2).

*Alternative considered: pin a version in each router revision.* Rejected for now: catalog edits would need N router
revisions to take effect, and routers would drift apart, which is exactly the problem being solved. Adding a pin
later stays an option (a `catalog: {name, version}` form).

### D4: Spec changes for the router driver

- **New rules form:** `CatalogRules {catalog: str}` joins the `rules` union.
- **New driver fields,** omitted from the normalised form while at their defaults, so existing hashes don't change:
  - `kind_map: dict[str, str]`: catalog kind to the router's kind, or `error`.
  - `shadow_classifier: str | None`: a model slot.
- **`routing` becomes optional in catalog mode.** The routing contract and tool are generated from the catalog
  (D6). A given `routing.system_prompt` is appended as additional instructions. `max_attempts` and `retry_prompt`
  keep their meaning, with platform defaults.
- **Validation in catalog mode:**
  - The classifier slot may be custom-kind *or* a chat model; the custom-kind requirement now applies only to
    inline and connector rules.
  - The shadow slot may be either kind, must be declared, and counts as used.
  - The kind coverage check: D7.
- **`emit_difficulty` is implied** in catalog mode, since difficulty is always part of the signal.

### D5: The normalised signal

```json
{"guards":     {"spam": {"triggered": false, "confidence": 0.97, "source": "classifier"}},
 "intent":     {"value": "qa", "confidence": null, "source": "routing_llm"},
 "domain":     {"value": "sports", "confidence": 0.91, "source": "classifier"},
 "difficulty": {"value": 0.2, "band": "simple", "source": "routing_llm"},
 "discarded":  [{"dimension": "domain", "value": "business", "reason": "below_min_confidence", "confidence": 0.4}],
 "classifier": "@classifier_model/classifier_model", "catalog": {"name": "tasks", "version": 1, "hash": "..."}}
```

It is produced in three steps, each filling only what is still missing:

1. **Classifier.** The classifier slot fills what it can.
   - **Custom-kind:** POST `/classify`, then translate the heads through `signals`. A head the catalog doesn't map
     is ignored and its labels recorded as `unmapped`. A result below `min_confidence` is discarded (recorded).
   - **Chat model:** one forced call to a `classify_request` tool whose JSON schema has the catalog's enums:
     - `intent`: the intent ids;
     - `domain`: all domains plus `none`;
     - `difficulty`: a number in [0, 1];
     - `guards`: one boolean per guard;
     - an optional `confidence` per field.

     The instructions list each intent's description and examples, each guard's description and the difficulty
     scale. Values outside the enums are rejected (the field counts as missing). The call is recorded as an LLM span,
     kind `classify`.
2. **Routing call.** It runs only if intent, domain (when the intent declares domains) or difficulty is still
   missing. It uses a forced `route_request` tool whose schema has only the missing fields, with the same enums. This
   replaces the `resolve_route` call in catalog mode.
3. **Heuristic.** If difficulty is still missing, the existing `heuristic_difficulty` fills it, with source
   `heuristic`.

The local classifier has no intent head, so step 2 always runs for it, at the cost of one routing call per turn, as
today. A chat-model classifier usually makes step 2 unnecessary, so it uses one model call per turn instead of two.

*Alternative considered: always make both calls and merge them.* Rejected: it costs more and creates two opinions
for one dimension.

### D6: Prompts and schemas are generated from the catalog

- **Generated, not hand-written.** `catalog/prompts.py` builds the classifier and routing instructions and both tool
  schemas from the catalog, deterministically. The same catalog version always produces byte-identical prompts, and
  the prompt hash is recorded.
- **Catalog edits reach every model.** Adding an intent or a domain changes what every chat-model classifier and
  routing call is offered, with no router change.
- **Output is constrained.** Enums limit what a model can return. Free text in the request cannot invent an intent
  or a route.

### D7: Resolution, and binding kinds to agents

```
signal --> guards (catalog order) --triggered--> short_circuit(response)
       --> intent ---unknown--> default (error)
              |
              v
       intent.target_kind --override (intent, band)?--> catalog_kind
              |
              v
       router.kind_map[catalog_kind] (if present) --> routed_kind ('error' => default)
              |
              v
       router's unique hosted target of routed_kind --> hand-off(difficulty, intent, domain)
```

- **Coverage validation** (router spec and catalog save): for every kind the catalog can produce (each intent's
  `target_kind` plus each override's), after `kind_map`, the router must have exactly one hosted target of that kind,
  or the mapping must be `error`.
- **The decision is recorded as** `{action, guard, intent, domain, band, catalog_kind, routed_kind, target_agent}`.
- **The hand-off passes** `{difficulty, source, intent, domain}`. The child keeps using difficulty for tiers (no
  change there) and records intent and domain in its ledger row.

### D8: The shadow classifier

- **When it runs:** concurrently with step 1 (`asyncio.gather`), on the same input, after `input` policies.
- **What it records:** only its own step-1 signal, with no completion by a routing call, so it measures the
  classifier alone.
- **Failures** are caught and recorded (`shadow.error`) and never change the turn's status.
- **Budgets:** its calls count toward the router's budgets. A budget-exceeding shadow is skipped (recorded), never
  the main classification.

### D9: Recording

- **Ledger:** new column `harness_run.routing_signal` (JSON): `{signal, shadow, decision, catalog, prompt_hash}`.
- **Children:** a hand-off child records the intent and domain it was routed with in two new columns,
  `harness_run.route_intent` and `harness_run.route_domain`, next to its existing `difficulty`.
- **Span attributes** on the `routing` span (additive):
  - `harness.route.intent`, `harness.route.domain` and `harness.route.band`;
  - `harness.route.catalog_version` and `harness.route.kind`;
  - `harness.route.sources`, a compact JSON string.
- **Ingest:** events are unchanged.

### D10: Agreement report and dataset export

- **Agreement** (`GET /api/harness/agents/{id}/routing/agreement?window=7d`):
  - **Input:** live runs of the router whose `routing_signal.shadow` is present.
  - **Per dimension:** intent, domain, difficulty band and each guard. It reports the number compared (both present),
    the number not covered (the shadow never produced it), agreement %, and a confusion table (classifier label ×
    shadow label).
- **Export** (`GET .../routing/export?window=&source=classifier|any`), JSONL, one line per live routed run:
  - **Excluded:** runs whose guard was triggered, and runs whose input was withheld by a policy.
  - **Fields:** `{text, intent, domain, band, difficulty, sources, confidences, catalog_version, run_id}`.
  - **The `source` filter** drops labels from other sources; a line with no remaining labels is dropped.
  - **Text** is the recorded input, so redactions apply.

### D11: API

- **Catalog:**
  - `GET /api/harness/catalog/{name}` returns the current version. `GET .../versions` lists the history.
  - `POST /api/harness/catalog/{name}/validate` returns `{ok, errors, impact}`.
  - `PUT /api/harness/catalog/{name}` with `{catalog, accept_impact?}` saves.
- **Routing:** `GET /api/harness/agents/{id}/routing/agreement` and `GET /api/harness/agents/{id}/routing/export`.

### D12: Data model (migration 0022, additive)

- **New table:** `harness_task_catalog` (id, name, version, document JSON, hash, updated_by, updated_at), unique on
  (name, version).
- **New `harness_run` columns:** `routing_signal` (JSON), `route_intent` and `route_domain` (string).

### D13: Reference specs, seed and the existing registration

- **`harness/reference/default-router.yaml`:**
  - `rules: {catalog: tasks}`, classifier `@classifier_model/classifier_model`, routing model `qwen3:8b`;
  - hand-off targets `chatbot-tiered` and `reasoning-tiered`;
  - `kind_map: {qa: chatbot, generation: chatbot, classification: chatbot}`;
  - no `connectors`.
- **`harness/reference/default-router-llm.yaml`:** the same, with Azure OpenAI `@azure-openai/o3-mini` for both
  classification and routing, and `shadow_classifier` pointing at the local classifier. It is validated by tests and
  not seeded. The operator registered it as `default-router-azure`.
- **`default-router.yaml`'s routing model is `gemma4:e4b`** (the operator's model plan), which handles the forced
  completion call. It was verified live.
- **The seed** registers the catalog (through `ensure_catalog_seeded`) and leaves existing agents untouched.
- **The existing `default-router-agent`** in the operator's database moves through a new revision with the updated
  reference spec, promoted like any revision (task 9.3).

### D14: As-built notes (found during implementation)

1. **The shadow runs after the route is decided, not alongside step 1 (D8).**
   - Run concurrently, a chat-model shadow could use up a model-call budget the main classification or routing call
     needed.
   - Run after the decision (and before the hand-off), it can only ever be skipped, recorded as
     `skipped: budget: ...`. The main path is never starved.
   - The cost is one classifier's latency on shadowed routers only.
2. **The decision is recorded on its own `route` tool span** (args: the final signal; result: the decision; the
   `harness.route.*` attributes). A chat-model classifier often makes no routing call, so the decision needs a span
   of its own. The classifier is recorded as `classify`, a tool span for a custom-kind model or an LLM span for a
   chat model; the routing call as an LLM span of kind `routing`; the shadow as `shadow_classify`.
3. **A catalog router collects one hand-off target per kind from all its hosted targets.** `handoff_kinds` is not
   used in catalog mode. A catalog router also counts as a difficulty source for tier sweeps, since difficulty is
   always part of its signal; its `difficulty_only` invocation stops after resolution.
4. **The export's text is the live turn's recorded input,** so the `input` policies' redactions apply. The run ledger
   itself keeps the raw input.
5. **Report windows are `1h`, `24h`, `7d`, `30d`, `90d` and `all`.** The quality summary's own window list has no
   `30d`, so the report parses its own.
6. **`make harness-seed` seeds catalog `tasks` explicitly before registering agents,** and only when no version
   exists.
7. **No routing call for a guarded request (found live).** When the classifier has already triggered a guard, the
   turn short-circuits without completing the signal. The first live spam request had spent a routing call only to
   be short-circuited.
8. **The domain is completed together with the intent (found live).**
   - The local `ag_news` head labelled "Solve 2x + 3 = 11" `sci-tech`. That domain was discarded only after the
     routing call chose `reasoning`, so the run ended up with no domain.
   - Now, while the intent is unknown, the routing call is also asked for a domain.
   - The classifier's domain is kept when it fits the final intent, otherwise the routing call's is used. The
     classifier's is recorded as `not_a_domain_of_intent`.

### D15: Producers instead of sources, and a declared difficulty estimation order (found in live traces)

Live traces showed `harness.route.sources={"intent": "routing_llm", "domain": "classifier", "difficulty":
"routing_llm"}`. That is accurate but misleading in four ways:
- **`routing_llm` names the router's role, not what produced the value.** In catalog mode the code resolves the
  route; that model call only estimates blanks.
- **`classifier` hides whether a trained head or an LLM answered,** so the export's "classifier labels only" filter
  cannot separate the local model from Azure.
- **Difficulty had no real producer.** It was an uncalibrated LLM guess, or a keyword heuristic, yet it alone picks
  the tier. Live, it said 0.0 for a factual question, which went to the `low` tier and got a wrong answer.
- **The attribute was a JSON string** that Tempo cannot filter.

**Decision 1: producers.** Each value records a producer instead of a source:
- `method`, one of:
  - `classifier_head`: a trained head;
  - `llm_classification`: a chat-model classifier's answer;
  - `llm_estimate`: a model estimating something nothing measured;
  - `heuristic`;
  - `default`;
- `model`: the model reference, when a model produced it;
- `step`: `classify`, `complete` or `fallback`;
- `head` and `label`, for a classifier head;
- `tool`, for a chat model.

A chat-model classifier's difficulty is an `llm_estimate` (step `classify`); its intent, domain and guards are
`llm_classification`. The completion call (formerly "routing call") produces `llm_estimate` (step `complete`).

**Decision 2: a declared difficulty estimation order.** The catalog's `difficulty.estimate` (default
`[llm, heuristic]`) is tried in order, with `difficulty.llm_min_confidence` gating LLM estimates.
- **Candidates and rejections are all recorded.** Every candidate is recorded, rejected ones with their reason:
  `no_confidence`, `below_min_confidence` or `not_in_order`.
- **Signal maps gain a difficulty target.** A head's label maps to a score (label to score), so a future local
  `difficulty` head slots in first.
- **Generated schemas ask for confidence.** Both the classify and complete tool schemas ask for a `confidence` per
  field; it is required whenever a minimum is declared.
- **The shipped catalog** uses `[classifier, llm, heuristic]` with `llm_min_confidence: 0.6`.

**Decision 3: flat trace attributes.** The route span carries `harness.route.<dim>.method` and
`harness.route.<dim>.model` for intent, domain and difficulty, plus `harness.route.difficulty.band`.
`harness.route.sources` is removed.

**Decision 4: reports and export.**
- **Export:** filters by `method` and optionally `model`, and each line carries `producers`.
- **Agreement report:** names the methods compared.

**Compatibility.**
- The two new catalog fields are omitted from the stored form while at their defaults, so earlier catalog versions
  keep their hash and behave as before.
- Migration 0023 converts the few existing `routing_signal` rows' `source` labels to producers:
  - `classifier` with a custom-kind classifier becomes `classifier_head`;
  - `classifier` with a chat-model classifier becomes `llm_classification`, or `llm_estimate` for difficulty;
  - `routing_llm` becomes `llm_estimate`, step `complete`;
  - `heuristic` stays `heuristic`.
- The live catalog moves to the new order through a new, audited catalog version.

**Out of scope.** The tiering change's non-catalog `emit_difficulty` router keeps its own
`harness.difficulty_source` labels (`routing_llm` or `heuristic`), which its spec defines.

## Risks / Trade-offs

- **A floating catalog changes routing without a router revision.**
  - **Mitigation:** catalog versions are audited, a save that would strand a router is refused unless the impact is
    accepted, and every run records the catalog version and hash.
- **The local classifier never supplies intent.**
  - **Mitigation:** the routing call fills it, as today. A future `intent` head takes over through one catalog
    `signals` entry, and the agreement report shows when it is good enough.
- **A chat-model classifier sends every request to a cloud provider.**
  - **Mitigation:** provider acknowledgments apply to the classifier and shadow slots like any model, along with the
    org baseline's providers per data classification and the per-turn budgets.
- **The `ag_news` head was trained on news headlines.** Its domain labels on chat questions are weak.
  - **Mitigation:** `min_confidence` per map, domains are kept only for intents that declare them, and the agreement
    report shows how often the head matches the stronger classifier.
- **Prompt injection in user text.**
  - **Mitigation:** classifier and routing outputs are constrained to the catalog's enums, so text can at worst pick
    a wrong valid intent, never invent a route. Guards still run first.
- **The shadow doubles classifier cost.**
  - **Mitigation:** it is optional and per router, counted in budgets, and meant to run while the local classifier
    is being evaluated.
- **A domain without an intent-specific vocabulary in the local classifier** (for example maths topics).
  - **Mitigation:** the routing call or a chat-model classifier supplies it. The export provides training data for a
    future head.

## Migration Plan

1. Archive `add-config-first-agent-harness` and `add-tiered-model-routing`.
2. Ship migration 0022 and the code. Existing routers are unaffected, since they still use inline or connector rules.
3. App start seeds catalog `tasks` v1.
4. Create and promote a revision moving `default-router-agent` onto catalog rules.

**Rollback:** roll `default-router-agent` back to its connector-rules revision. Then downgrade 0022.

## Open Questions

- The default `min_confidence` values (0.8 for spam, 0.6 for `ag_news`) are starting points to tune with the
  agreement report. They change no specs or tasks.
