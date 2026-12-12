# Proposal: a shared task catalog for hosted routers

## Why

`agents/routing_mcp/routes.yaml` puts three unrelated things under one `task` key:
- a safety guard (`spam`);
- a news-topic classifier head (`ag_news`);
- a synthesised difficulty (`complexity`).

Because the router always adds `complexity` and the `complexity` rules come first, the topic rules can never match.
No rule says what the user is asking for, and the topic is used as a stand-in for difficulty. Routing logic is also
tied to one classifier's raw head names and labels, so a router using a different classifier (for example an Azure
OpenAI model) would need its own rules and would drift.

Hosted routers need one place that defines what a request can be, independent of which classifier produces the
signals. That lets routes stay consistent across routers while the local classifier is improved over time.

## What Changes

- **A task catalog** (`harness/catalog/tasks.yaml`, kind `TaskCatalog`), seeded into a versioned, audited platform
  resource like the org baseline. It separates four dimensions:
  - **Guards** run before routing and short-circuit (`spam`).
  - **Intent** says what is asked: `chat`, `qa`, `reasoning`, `generation`, `classification`. Intent picks the
    hand-off agent kind.
  - **Domain** is the intent-specific subject, such as `sports` or `world` for `qa`, and `arithmetic` or `algebra`
    for `reasoning`. It is recorded and reported; it does not pick an agent.
  - **Difficulty** is a 0-1 score with named bands. It picks the model tier in the target agent, as before, and never
    the agent.

  The catalog also lists a few explicit overrides, for example `qa` + `complex` goes to `reasoning`.
- **Classifier-agnostic signals.** A catalog router's classifier slot may be either kind of model:
  - **A custom-kind classifier** (the local `@classifier_model/classifier_model`). Its heads and labels are
    translated to catalog dimensions through the catalog's `signals` map, for example `ag_news` `Sports` becomes
    domain `sports`. Each map entry has a minimum confidence.
  - **A chat model** (for example `@azure-openai/gpt-4o-mini`). One forced, structured call returns every dimension,
    with a schema and instructions generated from the catalog.

  Any dimension the classifier did not provide, or provided below its confidence floor, is filled by the routing
  call, whose tool schema is also generated from the catalog. Both kinds of classifier end in the same normalised
  signal, so **the route resolution is identical whichever classifier a router uses.**
- **Catalog rules for the router driver.** `driver.rules: {catalog: tasks}` resolves guards, intent, overrides and
  the hand-off kind in-process from the catalog, a third option next to inline rules and connector rules. The
  catalog decides which kind of agent a request needs. Each router binds kinds to its own agents, through its
  hand-off targets and an optional `kind_map` (for example `qa: chatbot` until a general Q&A agent exists). It passes
  the difficulty (and intent and domain) on the hand-off. Every run records each dimension's value, source and
  confidence, and the catalog version used.
- **Improving the local classifier.**
  - A router may declare a `shadow_classifier` slot. It runs alongside, never affects routing, and its signals are
    recorded for comparison.
  - An agreement report compares the shadow with the classifier per dimension.
  - A labelled-dataset export (JSONL of text plus catalog labels from the higher-quality classifier) can train new
    heads in the `llms` repository, for example an `intent` head.
  - When the local classifier later gains a head the catalog maps, it is used automatically, with no router change.
- **Reference routers.**
  - `default-router-agent` moves to catalog rules with the local classifier, through a new revision; the reference
    YAML is updated.
  - A validated example, `default-router-llm.yaml`, shows the same catalog with an Azure OpenAI classifier and the
    local classifier as its shadow.
- **UI.**
  - A Catalog view on the Harness page: the current version and history, edit with validation, and an impact report.
  - Each run's routing span shows its signals.
  - An agreement and export panel on the router agent's Tiering tab.

`agents/routing_mcp/routes.yaml`, the script router and its hosted twin (`classifier-router-agent-hosted`, on
connector rules) are **not changed**. Their parity holds.

## Capabilities

### New Capabilities

- `agent-harness-task-catalog`: the `TaskCatalog` document: its schema, validation, versioning, audit, seeding and
  the impact report on routers.
- `agent-harness-catalog-routing`: catalog rules in the router driver. This covers classifier-agnostic signal
  production (custom-kind map, chat-model structured call, routing-call completion, confidence floors), resolution,
  the hand-off signal, recording, the shadow classifier, the agreement report and the dataset export.
- `reference-catalog-routers`: `default-router-agent` on the catalog, and the LLM-classifier example.

### Modified Capabilities

None in `openspec/specs/`. The router driver, tiering and reference-agent capabilities this builds on are still in
the unarchived `add-config-first-agent-harness` and `add-tiered-model-routing` changes, so their behaviour is
extended through the new capabilities above.

## Impact

- **Depends on** `add-config-first-agent-harness` and `add-tiered-model-routing`, both to be archived first.
- **Backend:**
  - New `app/harness/catalog/`: the model, loader and store, signal normalisation and resolution.
  - `spec.py`: `CatalogRules`, `shadow_classifier`, and a chat-model classifier slot allowed in catalog mode.
  - `validate.py`, `drivers/router.py`, `context.py`, `runtime.py` and `seed.py`.
  - Migration 0022: catalog versions, and per-run signals in the ledger.
  - API under `/api/harness/catalog` and `/api/harness/agents/{id}/routing/*`.
- **Frontend:** the Harness page's Catalog view, signal chips on runs, and the agreement and export panel.
- **Docs:** `harness/README.md` gains a "Task catalog" section.
- **No change** under `agents/`. Existing reference specs other than `default-router.yaml` are unchanged, and so is
  the parity suite.
