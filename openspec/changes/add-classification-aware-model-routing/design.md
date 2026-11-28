# Design: classification-aware model routing

## Context

See proposal.md for motivation. The relevant current state:

- **Where the provider check runs.** `OrgBaseline.provider_allowed(classification, provider_tags)` is called only from
  `validate.platform_issues`, once per model, for the spec's one `governance.data_classification`.
  - A model's provider tags come from `validate.provider_tags(session, ref)`: the registered provider's name, plus
    `local` for an Ollama-kind provider or a bare local name, and `custom` for a custom-kind provider.
  - The shipped baseline allows `*` for every classification.
- **Model calls.** Every one goes through `RunContext.chat(slot)`. It is resolved to a gateway group by `slot_routes`
  and tier selection (`tiering.selection.choose_tier`). A slot entry may carry a gateway `fallback`, which the gateway
  uses only when the primary is unreachable.
- **The custom-kind classifier** is called through `RunContext.classify(slot)`. The catalog router picks its path in
  `classify_with(ctx, slot)`: custom-kind or chat.
- **Input policies** run in `_run` after the ledger row is opened and before `turn.start`. `pii` and `pattern_guard`
  detection lives in `policies/builtin.py` (`find_pii` and the pattern matching) and is deterministic and local.
- **Hand-offs** pass a signal dict (difficulty, intent, domain) to `invoke`.
- **Live evaluation** (`core/eval_worker.py`) plans each turn's evaluators through `resolve_evaluators`. Unavailable
  ones are skipped with a reason.

## Goals / Non-Goals

**Goals:**
- No hosted call, of any kind, reaches a provider the org baseline in force disallows for that request's
  classification.
- The classification is decided before the first model call, from local information only.
- Routing semantics are unchanged. The same catalog and rules apply; only which model answers changes.

**Non-Goals:**
- **A classifier head for sensitivity.** It is option 3, which can be added later as one more source.
- **Enforcement for external agents.** They hold their own gateway keys; gateway-side enforcement would be a separate
  change.
- **Classifying outputs.**
- **Per-tenant baselines.**
- **Lowering a classification below the agent's own.**

## Decisions

### D1: Request classification: the strictest of three local sources

The new module `app/harness/classification.py` holds:
- `LEVELS = ("public", "internal", "confidential", "restricted")`;
- `strictest(*levels)`;
- `classify_request(spec, org, input, declared, parent) -> RequestClassification(level, reasons, ignored)`.

It evaluates, on the **raw** input, before any policy redacts it:
1. **`agent`:** the spec's `governance.data_classification`.
2. **`caller`:** the invoke's `data_classification`, used only when stricter. A looser value goes to `ignored`.
3. **`policy:<id>`:** every `pii` or `pattern_guard` policy, org baseline first, then the agent's, with `classify_as`
   and the `input` hook, whose detector matches. This reuses `builtin.find_pii` and the pattern matcher directly,
   whatever the policy's action.
4. **`parent`:** the classification received on a hand-off.

The policy models gain `classify_as: DataClassification | None` (omitted while unset, so existing spec hashes are
unchanged). They also gain the action **`classify`**, which detects without denying or redacting. That lets an org
raise classification on PII without also redacting every agent's input.

*Alternative considered: compute it after the input policies, on the redacted text.* Rejected: a redacting policy
would hide the very match that should raise the classification.

### D2: Provider tags per slot are computed once per run

The plan gets `provider_tags: dict[declared_key, set[str]]`, computed in `_plan` with `validate.provider_tags`, for
every declared key: untiered slots, `<slot>__<tier>` keys, custom-kind slots. It also covers each key's gateway
`fallback` model, under `<key>#fallback`. The org baseline is already loaded in the plan.

`allowed(key) = org.provider_allowed(level, tags[key])`. An unregistered provider yields no tags, so it is never
allowed at runtime, the same as at validation.

### D3: Enforcement in the one chokepoint, with a one-hop policy fallback

`RunContext.resolve_slot(slot)` returns the slot to call, or raises `PolicyDenied`:
- If the slot is allowed, it is used.
- If not, the slot's `policy_fallback` model is used when allowed. This is recorded as a policy decision, decision
  `substitute`, source `org`, with `meta {from_slot, from_model, to_slot, to_model, provider, classification,
  baseline_version}`.
- Otherwise a decision `deny` (policy id `org_allowed_providers`) is recorded and `PolicyDenied` raised. The turn
  ends `denied`.

**Where it is called:**
- `chat(slot)` calls it before routing to a group. If the primary is allowed but its gateway `fallback` model is
  not, the call is sent **without** `fallback_group`, and a decision `restrict_fallback` is recorded. The gateway
  could otherwise route a failure to a disallowed provider.
- `classify(slot)` calls it too.
- `classify_with` in the catalog router calls it first, then branches custom-kind or chat on the *resolved* slot.
  That is how a chat-model classifier slot falls back to a custom-kind classifier, and vice versa.

**The fallback is declared on the slot's model** - `routing: {model: '@azure-openai/o3-mini', policy_fallback:
gemma4:e4b}` - and is a model reference, so it is one hop and untiered by construction. It gets the implicit declared
key `<slot>__policy` (`__` is reserved in slot names), and so its own gateway group `<agent>__<slot>__policy`, a place
in the scoped key, provider tags and every per-model validation rule, exactly like a tier's `<slot>__<tier>` key. A
tiered slot may declare one, used when no tier is allowed. The substituted call's span carries
`harness.model.substituted_from=<model>`.

*Alternative considered (and first implemented): `governance.policy_fallbacks`, mapping a slot to another slot.*
Replaced: it needed extra named slots (`local_classifier`, `local_routing`) that only existed to be fallbacks, and the
reader had to join two sections to see what a slot does. It is deprecated - rejected for new specs, still honoured
for stored revisions.

*Alternative considered: an ordered list of fallbacks.* Rejected for now; one local fallback covers the need, and
chains make behaviour hard to predict.

### D4: Tiers on disallowed providers are skipped before the cost ceiling

`choose_tier` gains an `allowed(tier)` predicate:
- Among the declared tiers it first drops the disallowed ones.
- A disallowed selected tier moves to the nearest allowed one, lower tiers first, then higher, recorded as
  `stepdown_reason: provider_not_allowed`.
- The cost-ceiling step-down then runs over the remaining tiers.
- If no tier is allowed, the slot's policy fallback applies (D3).

A tier is a tier of the same slot, so a lower allowed tier is preferred over leaving the slot entirely.

### D5: Shadow and hand-offs

- **Shadow.** `shadow_classifier` may be a model reference (implicit key `driver__shadow`) or a slot name. It is
  checked with `allowed(shadow key)` and skipped, recorded as `skipped:
  provider_not_allowed`, when disallowed. A shadow has no fallback; it exists only to be measured.
- **Hand-offs.** The hand-off signal gains `data_classification`, and `invoke` passes it to the child as
  `parent_classification`, which D1 adds as reason `parent`. Tier sweeps and gates use the agent's own
  classification. They are test traffic on suite inputs, and their `classify_as` policies still apply to the inputs.

### D6: Validation

- **Provider check.** A model whose provider is not allowed for the agent's own classification is still an error
  (`org_provider`), unless its slot's `policy_fallback` is allowed. For a tier, it is allowed when another tier of
  the slot, or the slot's fallback, is allowed.
- **The fallback is checked as a model** at `models.<slot>.policy_fallback` (reference, provider, allowed providers).
- **A non-classifier slot's fallback must not be a custom-kind model**; a router's classifier slot may fall back to a
  custom-kind classifier or a chat model.
- **`governance.policy_fallbacks` is rejected** (`deprecated_field`) for new specs.

### D7: Live evaluation

In `EvaluationWorker._plan`, a turn of a hosted agent looks up its run (`HarnessRun` by agent and turn external id)
and reads `data_classification`. Each configured evaluator's provider tags (`validate.provider_tags`) are checked with
the baseline in force:
- A disallowed evaluator is removed before `resolve_evaluators`, and recorded in the evaluation's detail as
  unavailable with reason `provider_not_allowed`.
- If none is left, the evaluation is skipped with `skip_reason="provider_not_allowed"` and no content is sent.
- A run with no recorded classification (older runs) uses its agent's spec classification.
- External agents are unchanged.

### D8: Recording and API

- **Migration 0024** adds `harness_run.data_classification` (string) and `classification_reasons` (JSON:
  `{level, reasons, ignored}`).
- **Policy decisions** include `substitute`, `restrict_fallback` and `deny` entries.
- **Trace.** The root span carries `harness.data_classification`, which the recorder receives at creation; the
  classification is computed before it. Substituted calls carry `harness.model.substituted_from`.
- **API.** The invoke body accepts `data_classification` (enum). The run detail returns the new fields.
- **The UI** shows a classification badge with its reasons, and substitutions in the decision list.

### D9: Reference spec and baseline

- **`default-router-llm.yaml`** declares exactly two slots:
  `classification: {model: '@azure-openai/o3-mini', policy_fallback: '@classifier_model/classifier_model'}` and
  `routing: {model: '@azure-openai/o3-mini', policy_fallback: gemma4:e4b}`, with
  `shadow_classifier: '@classifier_model/classifier_model'`. The live `default-router-azure` moves to it by revision.
- **`harness/org-baseline.yaml`** gains the operator's stated policy:
  - `allowed_providers`: `confidential: [local, custom]` and `restricted: [local, custom]`;
  - an org policy `{id: pii-confidential, type: pii, hooks: [input], action: classify, classify_as: confidential}`.

  The live baseline moves to it as a new version, after its compliance report shows no active revision rejected.
  Every hosted agent today is `internal`.

## Risks / Trade-offs

- **The PII detector can miss sensitive content.**
  - **Mitigation:** the caller can declare a level, `pattern_guard` rules can be added, and the agent's own level is
    a floor. Missed content can only end up at a provider allowed for the agent's own level.
- **False positives over-restrict.**
  - **Mitigation:** that is the safe direction; the request uses local models. Every raise is recorded with the policy
    that caused it, so a noisy rule shows up in runs.
- **Local fallbacks answer worse than o3-mini.**
  - **Mitigation:** that is the cost of the policy, and it is visible per run. Tier sweeps can tune the local models.
- **Gateway fallbacks bypass the check.**
  - **Mitigation:** the `restrict_fallback` handling (D3) drops a disallowed gateway fallback per call.
- **A baseline change mid-turn.**
  - **Mitigation:** the baseline is read when the run is planned. A change applies from the next turn, per call within
    new turns.

## Migration Plan

1. Archive the three prerequisite changes.
2. Ship migration 0024 and the code.
3. Save the new org baseline version (after its compliance report).
4. Promote the `default-router-azure` revision with fallbacks.

**Rollback:** restore the previous baseline version, roll the router back, and downgrade 0024.
