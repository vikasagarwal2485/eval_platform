# Proposal: detect personal names and postal addresses in `pii` policies

## Why

The `pii` policy only detects personal data that has a fixed shape: email addresses, phone numbers, payment cards, IP
addresses and national-ID numbers, all found with regular expressions. A request that identifies a person by name or
address is invisible to it. "I am Alberto and i got charged twice in last invoice ABC-202611…" sent to
`chatbot-external` was classified `confidential` only because that agent is registered as `confidential`; the org's
`pii-confidential` policy did not match. The same message sent to an `internal` agent would stay `internal` and could
go to a cloud provider (Azure o3-mini) the org forbids for confidential data. Names and addresses are the most common
personal data in support, billing and HR traffic, which is exactly where the shared control plane is now enforced for
both hosted and external agents.

## What Changes

- **Two new `pii` types, `person` and `address`.**
  - `person` finds personal names with a local named-entity recognizer (NER) model running in the platform backend.
  - `address` finds postal addresses: street addresses and postcodes, combining patterns with the NER model's
    location entities.
  - Both work with every existing `pii` action (`redact`, with the typed placeholders `[REDACTED_PERSON]` and
    `[REDACTED_ADDRESS]`, `deny`, `classify`) and at every hook point, in hosted and external agents alike.
  - A city or country name on its own is not an address, and the name of a product, company or place is not a
    person.
- **Opt-in.** A `pii` policy uses the new types only when it lists them. The default `types` stay the five
  pattern-based ones, so no existing policy starts redacting or reclassifying anything on upgrade. Adding `person` and
  `address` to the org's `pii-confidential` policy is a baseline update (version 5) made after the change ships, and
  previewed first.
- **Fails safely.**
  - A baseline or spec naming `person` or `address` is rejected at validation when the entity model is not installed.
  - The model is loaded when the backend starts, never on the first request, so classification never waits for it.
  - If entity detection fails on a request, the detector counts that as a match, so the request is classified as
    personal data rather than passed through as clean. The failure is recorded.
- **Explains itself without leaking.** A classification reason that came from a `pii` policy names the personal-data
  types it found (`person`, `address`, `email`…), never the values. The types show in:
  - the decision ledger;
  - the hosted turn's root span (`harness.data_classification.pii_types`);
  - the gateway's response header (`x-eval-data-classification-pii-types`);
  - the external SDK's spans.
- **Measured.** A labeled corpus of names and addresses, including tricky cases (lower-case names, names that are
  also common words, product names, cities on their own), sets a recall and precision bar the detector must meet. The
  added classification latency is measured and recorded.
- **BREAKING:** none. Existing policies behave exactly as before. The backend gains a dependency: spaCy and a pinned
  English model.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

These capabilities are introduced by changes that have not been archived yet. Following this repository's
convention, this change adds requirements to them rather than modifying the earlier ones.

- `agent-harness-policies` (from `add-config-first-agent-harness`): the `pii` policy gains the `person` and
  `address` types, their placeholders, opt-in defaults, and validation when the entity model is missing.
- `agent-harness-data-classification` (from `add-classification-aware-model-routing`): local entity recognition is
  part of classifying "from local information only". The requirement still forbids calling any model service. A
  failed detection classifies as a match.
- `agent-control-plane` (from `add-shared-control-plane`): a classification reason names the personal-data types
  that raised it, never the values, in the ledger and in both runtimes' traces.
- `agent-llm-gateway`: the response carries the detected types in `x-eval-data-classification-pii-types`.

## Impact

- **Code:**
  - `backend/app/harness/policies/builtin.py` (`find_pii` gains an entity step);
  - a new `backend/app/harness/policies/entities.py` (the detector, model loading, address rules);
  - `backend/app/harness/spec.py` (`PiiType`);
  - `backend/app/control/classification.py` (reasons carry types);
  - `backend/app/control/service.py` (answer field);
  - `backend/app/harness/telemetry.py` and the hosted span;
  - `backend/app/main.py` (warm the model at startup);
  - `gateway/control_guard.py` (one more header);
  - `agents/eval_agent_sdk` (one more header mapping).

  The frontend is unaffected: policies are edited as YAML, and the classification reasons it shows already come from
  the ledger.
- **Dependencies:** `spacy` and the pinned `en_core_web_sm` model, added to the backend. About 15 MB, CPU only. No
  GPU and no network call at runtime.
- **Performance:** NER adds a few milliseconds per classified request. It runs inside the 2 s budget of the
  gateway's control decision and is measured as part of this change.
- **Data:** no stored data changes. Ledger reason rows gain an optional `types` list.
- **Docs:** `harness/README.md` (policy types), `gateway/README.md` (header), `agents/README.md` (span attribute).
- **Out of scope:**
  - languages other than English;
  - other entity kinds (dates of birth, organisations, account numbers; invoice-number formats belong in a
    `pattern_guard` policy);
  - changing the live org baseline without the operator's go-ahead.
