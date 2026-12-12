# Tasks

## 1. Dependency and detector

- [x] 1.1 Pin `spacy` and the matching `en_core_web_sm` wheel in `backend/pyproject.toml` (design.md D8), install them into `backend/.venv`, and verify `python -c "import spacy; spacy.load('en_core_web_sm')"` succeeds.
- [x] 1.2 Create `backend/app/harness/policies/entities.py` with `available()`, `warm()` and `find(text, kinds)`. It loads only `tok2vec`+`ner`, honours `EVAL_PII_NER_MODEL` (including `off`) and `EVAL_PII_NER_MAX_CHARS`, and chunks long text (D1, D5). Verify with unit tests for: available, unavailable, `off`, the over-length failure and chunk-boundary entities.
- [x] 1.3 Implement `person` detection: the NER `PERSON` entity, the self-introduction, title and sign-off cues, and the `EVAL_PII_PERSON_IGNORE` list (D2). Verify that tests pass for "I am Alberto…" (one person), "i'm alberto" (cue, lower case) and "Acme Cloud Console" (none).
- [x] 1.4 Implement `address` detection: street addresses with an optional unit, locality and postcode, and postcodes in context (UK on their own; US, IN and CA only with context) (D3). Verify that tests pass for "221B Baker Street, London NW1 6XE" (one address span), "weather in London" (none) and "invoice ABC-202611" (none).

## 2. Policy integration

- [x] 2.1 Add `person` and `address` to `PiiType` in `backend/app/harness/spec.py`, leaving the default `types` unchanged. Verify that a spec test shows an existing default-typed policy round-trips byte-identical and still ignores names.
- [x] 2.2 Merge entity spans into `find_pii` after the regex steps, dropping overlaps and replacing right to left with `[REDACTED_PERSON]` / `[REDACTED_ADDRESS]` (D4). Verify that `tests/harness/test_policies.py` passes the spec scenarios for redact, deny and classify, and that "alberto@x.com" yields only `email`.
- [x] 2.3 Fail safe (D5): when detection fails, `classify` matches, `deny` denies, and `redact` denies with `pii_detection_failed`, recording `detection: failed`. Verify with tests that force the detector to raise and to exceed the length cap.
- [x] 2.4 Reject `person`/`address` at validation when `available()` is false, with error code `pii_detector_unavailable`. This covers spec validation (`app/harness/validate.py`) and `PUT /api/harness/org-policy`. Verify with API tests that the baseline version is unchanged after a refused save, and that the error names the model.
- [x] 2.5 Warm the detector in the backend's startup (`app/main.py` lifespan) before serving. Verify that a startup test shows `available()` is true once the app is up, and that the first classification does not load the model.

## 3. Classification reasons and traces

- [x] 3.1 Make `_policy_matches` return the found types, and have policy reasons carry `types` (and `detection` on failure). Add `RequestClassification.pii_types()` (D6). Verify that a `classify_level` test gives "I am Alberto…" on an internal agent level `confidential` with reasons `agent,policy:pii-confidential` and types `[person]`, and that the ledger row contains no "Alberto".
- [x] 3.2 Hosted: set `harness.data_classification.pii_types` on the root span (`app/harness/telemetry.py` and its runtime use). Verify that a hosted recorder test shows the attribute, and that it is absent when no `pii` policy matched.
- [x] 3.3 External: add `classification_pii_types` to the decide answer (`app/control/service.py`), the `x-eval-data-classification-pii-types` header to `gateway/control_guard.py`, and the header mapping and root-span union to `agents/eval_agent_sdk`. Verify that `tests/control/test_external_traces.py` passes the "names the type, not the value" scenario end to end against fakes.
- [x] 3.4 Parity: a hosted turn and an external decision with the same baseline and the input "I am Alberto, reach me at alberto@x.com" record the same level, reasons and types `email,person`. Verify with a test in `tests/control/test_decide_api.py`.

## 4. Quality and performance

- [x] 4.1 Commit the labeled corpus `backend/tests/harness/fixtures/pii_entities.yaml` (about 150 cases, D7), and a test enforcing these bars with the real model: person recall and precision ≥ 0.90; address recall ≥ 0.90 and precision ≥ 0.95; zero hits on must-not-match cases. Verify the test passes, or switch to `en_core_web_md` per D1 and record why.
- [x] 4.2 Add a latency test asserting p95 ≤ 25 ms for a 1 000-character input, and record the measured p50/p95 in `harness/README.md`. Verify the test passes and the README shows the figures.

## 5. Docs, rollout and verification

- [x] 5.1 Document the new types, placeholders, opt-in defaults, settings (`EVAL_PII_NER_MODEL`, `EVAL_PII_NER_MAX_CHARS`, `EVAL_PII_PERSON_IGNORE`), the fail-safe behavior and the English-only limit in `harness/README.md`. Also document the header in `gateway/README.md` and the span attribute in `agents/README.md`. Verify that `tests/control/test_docs.py` still passes and the documented settings exist in code.
- [x] 5.2 Write the dry run (`python -m app.harness.pii_dry_run`, in `backend/app/harness/pii_dry_run.py`). It replays the last 7 days of turn inputs against a proposed `pii` policy and prints reclassification counts per agent and type, never values (Migration step 2). Verify that a test with seeded turns gives the expected counts and output with no input text.
- [x] 5.3 After deploy and with the operator's go-ahead: run the dry run against the live database, then update the org baseline so `pii-confidential.types` includes `person` and `address` (version 5). Verify live that "I am Alberto and i got charged twice in last invoice ABC-202611…" on `chatbot-external` shows `harness.data_classification.reasons=agent,policy:pii-confidential` and `pii_types=person` in Tempo.
- [x] 5.4 Run the full backend suite, ruff lint, the frontend suite and `openspec validate add-pii-entity-detection --strict`, and verify all pass.
