# Proposal: classification-aware model routing

## Why

The org baseline's `allowed_providers` (which providers each data classification may be sent to) is checked only when
a spec is saved, and only for the agent's one declared classification. At runtime, nothing checks it. So:
- **A tightened baseline isn't enforced.** An agent keeps sending traffic to a provider the org has since banned,
  until someone fixes its spec.
- **A sensitive request goes wherever the agent's models are.** For example, a `default-router-azure` classifying a
  confidential request sends it to Azure OpenAI as its very first step.
- **Hand-off targets and their tiers know nothing of the request's sensitivity.**
- **Live evaluation can send the turn to a cloud judge regardless.**

Which providers a request may reach has to be decided first, from local information only. A router should then fall
back to local models automatically rather than leak the request or fail.

## What Changes

- **Every hosted request gets a data classification, decided before any model call, from local information only.**
  It is the strictest of:
  - the agent's own `governance.data_classification`;
  - the classification the caller declares on invoke (it can raise the level, never lower it);
  - what local policies detect: a `pii` or `pattern_guard` policy (the agent's or the org baseline's) may declare
    `classify_as`, and a match on the input raises the request to that classification.

  Levels are ordered `public` < `internal` < `confidential` < `restricted`.
- **Runtime enforcement on every call.** Before each model call (and each custom-kind classifier call), the runtime
  checks the slot's provider against the org baseline's `allowed_providers` for the request's classification. A
  tightened baseline applies from the next call.
- **Policy fallbacks.** A slot's model declares the local model to use instead, for example
  `routing: {model: '@azure-openai/o3-mini', policy_fallback: gemma4:e4b}`.
  - When the primary's provider is not allowed for this request, the call goes to the fallback, which is checked the
    same way.
  - With no allowed fallback, the call is refused and the turn ends `denied`, with the policy decision recorded.
    Nothing is sent.
  - A tier on a disallowed provider is skipped, falling to the nearest allowed tier (lower first), as the cost ceiling
    does.
  - A shadow classifier on a disallowed provider is skipped and recorded.
- **Validation accepts fallbacks.** A slot whose model is not allowed for the agent's own classification is valid
  when it has an allowed policy fallback.
- **Propagation.** A hand-off carries the request's classification. The child applies the strictest of its own and
  the parent's.
- **Live evaluation respects it.** A hosted turn is never sent to an evaluator whose provider is not allowed for that
  turn's classification. That evaluator is skipped, with the reason `provider_not_allowed`.
- **Recording.** Each run records its classification and why (agent, caller, policy id), plus every substitution and
  refusal, in the run ledger, as policy decisions and as trace attributes. The Runs tab shows them.
- **Reference.** `default-router-llm.yaml` declares the local classifier and `gemma4:e4b` as policy fallbacks for its
  o3-mini slots, and the live `default-router-azure` moves to it by revision. The shipped catalog and org baseline get
  an example `pii` policy with `classify_as: confidential`.

## Capabilities

### New Capabilities

- `agent-harness-data-classification`: per-request classification from local sources, runtime enforcement of
  `allowed_providers` on every model and classifier call, policy fallbacks (slots, tiers, shadow), propagation through
  hand-offs, validation with fallbacks, and recording.

### Modified Capabilities

- `live-evaluation`: adds a requirement that a hosted turn is never sent to an evaluator whose provider is not allowed
  for the turn's classification. No existing requirement changes.

## Impact

- **Depends on** `add-config-first-agent-harness`, `add-tiered-model-routing` and `add-harness-task-catalog`, which
  must be archived first. Their capabilities are extended here through the new capability.
- **Backend:**
  - `app/harness/spec.py`: `classify_as` on `pii` and `pattern_guard` policies; `policy_fallback` on a slot's model; a model-reference `shadow_classifier`.
  - `validate.py`.
  - A new `app/harness/classification.py`, which computes the level and checks providers.
  - `context.py`: enforcement in `chat` and `classify`.
  - `runtime.py`: the plan precomputes provider tags per slot, the invoke parameter, propagation and the ledger.
  - `tiering/selection.py` (tier skip), `drivers/catalog_router.py` (shadow) and `core/eval_worker.py` (evaluator
    gating).
  - The API: invoke accepts `data_classification`.
- **Migration 0024:** `harness_run.data_classification` and `classification_reasons`.
- **Frontend:** the run detail shows the classification, its reasons and the substitutions.
- **No change** under `agents/`. Specs without `classify_as` policies or `policy_fallback`s, and agents whose
  providers are all allowed, behave as before.
