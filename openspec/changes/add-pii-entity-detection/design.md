# Design: name and address detection in `pii` policies

## Context

See proposal.md, "Why". What the approach builds on:

- **One code path.** Both runtimes classify through `classify_level` → `_policy_matches` → `find_pii`
  (`backend/app/harness/policies/builtin.py`): the hosted harness in-process, and external agents through the
  gateway guard's `/api/control/v1/decide`. Redaction and deny for `pii` policies use the same `find_pii`. A change
  there covers hosted, external, input and output at once.
- **`find_pii` is pure regex.** It runs five ordered steps (email, card, national_id, ip, phone) and returns
  `(redacted text, {type: count})`.
- **`PiiType` is a closed `Literal`** in `backend/app/harness/spec.py`. The live org baseline (version 4) lists its
  types explicitly in `pii-confidential`.
- **Latency budget.** Classification runs on every external model call, inside the guard's
  `EVAL_CONTROL_TIMEOUT_S` (2 s, fail-closed). The SDK traces already carry `harness.data_classification.reasons`.
- **A spec tension.** `agent-harness-data-classification` says classification "SHALL NOT call any model". An
  in-process NER model needs an explicit reading of that rule (spec: "Local entity recognition is local
  information").

## Goals / Non-Goals

**Goals:**
- Find names and postal addresses in English text well enough to raise a classification, measured against a
  labeled corpus.
- Keep detection in-process, deterministic for a given model version, and fast enough for the gateway decision path.
- Never weaken a decision: an unavailable or failing detector makes a policy stricter, not blind.

**Non-Goals:**
- Languages other than English, and other entity kinds (dates of birth, organisations, account numbers).
- Using an LLM or any remote service for detection.
- Making the new types the default.
- Changing the live org baseline as part of the code change. That happens after deploy, with the operator.

## Decisions

### D1. spaCy with a pinned small English model, behind a detector interface

A new module `backend/app/harness/policies/entities.py` owns detection and exposes:
- `available() -> bool`;
- `warm()`;
- `find(text, kinds) -> list[Span]`, where a span is `(start, end, kind)`.

It uses spaCy with `en_core_web_sm`, both pinned exactly. Only `tok2vec` and `ner` run; the tagger, parser,
lemmatizer and attribute ruler are disabled for speed. `EVAL_PII_NER_MODEL` can name a different installed spaCy
pipeline (for example `en_core_web_md`), recorded with each decision as part of its reason.

Alternatives considered:
- **Presidio.** It is built on spaCy, and its value is in recognizers we already have as regexes. Its default
  `LOCATION` recognizer flags every city, which our "a city alone is not an address" scenario forbids. It would add a
  second rules engine to keep consistent with `find_pii`.
- **GLiNER and other transformer NER.** Better zero-shot recall, but it pulls in PyTorch (hundreds of MB), and its
  CPU latency is closer to 100 ms than 5 ms.
- **An LLM classifier through the gateway.** It breaks the local-only requirement, adds a network round trip inside
  the guard's 2 s budget, and would itself need classification.

If the small model misses the corpus bar (D7), the fallback is `en_core_web_md` with the same code. That is a
configuration change, not a redesign.

### D2. `person`: NER plus self-introduction cues

A name is a `PERSON` entity from the model, plus a match of a small set of cue patterns that small models miss,
particularly in lower-case chat text:
- "I am X", "I'm X";
- "my name is X";
- "this is X";
- "Mr/Mrs/Ms/Dr X";
- a sign-off line ("Thanks, X").

Here X is one or two alphabetic tokens and not a stop word.
- **Weak cues need a second opinion.** A weak cue ("i am X", "this is X") counts only when the model, shown X
  title-cased at the same offsets, calls it a person. A lower-case X ending in -ing, -ous, -ful, -able, -ible,
  -ive, -less or -ed is rejected first. That separates "i am alberto" and "this is bill" from "i am happy",
  "this is ridiculous" and "i am charged".
- **Self-introductions don't need the model.** The small model doesn't know every first name: it tags "Sofia" as
  nothing, and "Georgia" and "Paris" as places. So a word after "I am" / "I'm" also counts as a name when the user
  capitalised it (not all-caps), the clause ends or carries on right after it ("and", "from", a comma, a full stop),
  and the model doesn't label it as a nationality, date, number or event ("I am Canadian" stays unmatched).
- **Entities are dropped when they:**
  - overlap a span already found by a pattern-based type, or an address ("221B Baker Street" is not a person);
  - contain a digit ("Order ORD-40011");
  - contain a built-in product or organisation word (console, cloud, portal, suite, team, ltd…), or one listed in
    `EVAL_PII_PERSON_IGNORE`;
  - are one word followed by an object pronoun, which makes them a verb ("Bill me annually").

*Found in implementation:* the model alone tagged "Acme Cloud Console" as a person, so the built-in non-name word
list ships non-empty, not empty as first planned.

### D3. `address`: rules first, NER only as context

A city alone must not count, so NER `GPE`/`LOC`/`FAC` entities never count on their own. An address is one of:
1. **A street address.** A house number (with an optional letter, like 221B), then one to four words, then a street
   suffix (Street/St, Road/Rd, Avenue/Ave, Lane/Ln, Drive/Dr, Boulevard/Blvd, Way, Court/Ct, Place/Pl, Terrace,
   Close, Crescent, Square, Highway…). The span extends over a following unit (Apt/Flat/Suite N), and a
   comma-separated locality and postcode when present.
2. **A postcode in context.** UK postcodes match on their own, since the format is distinctive. US ZIP (5 or 5+4
   digits), Indian PIN (6 digits) and Canadian postcodes match only next to a `GPE` entity, a street address, or a
   cue word (zip, postcode, pin code, postal code). Context is required because bare 5- and 6-digit numbers are
   common: `ABC-202611` must not match.

### D4. Detection is merged into `find_pii`, regex first

`find_pii(text, types)` keeps its signature and its first five steps, so their output is byte-identical. When
`person` or `address` is requested:
- entities are found on the text after the regex redactions;
- any span touching a placeholder is dropped, so an email's local part (`alberto@…`) is reported once, as `email`;
- the remaining spans are replaced right to left with their placeholders.

Counts gain `person` and `address`. `pattern_guard` is unaffected.

### D5. Model lifecycle and failure

- **Startup.** The model is loaded in the backend's startup, when the package is installed, before the app serves
  requests. `available()` is true only after a successful load.
- **Validation.** Spec and baseline validation (`app/harness/validate.py` and the org-policy save path) reject a
  `pii` policy listing `person` or `address` when `available()` is false. The error code is
  `pii_detector_unavailable`, and the message names the package and model to install.
- **Errors at detection time.** The call is wrapped. An exception, or text longer than `EVAL_PII_NER_MAX_CHARS`
  (default 100 000, processed in 10 000-character chunks with a 200-character overlap), makes `find` report "failed"
  for the requested kinds:
  - `classify` treats it as a match;
  - `deny` denies;
  - `redact` denies, with reason `pii_detection_failed`.

  The reason record carries `detection: failed`.
- **Why a length cap and not a timeout.** spaCy cannot be pre-empted mid-document. A deterministic cap keeps the
  worst case bounded and predictable.

### D6. Types travel with the reason, values never do

- `_policy_matches` returns the found types, not a bool.
- A `policy` reason entry becomes `{"source": "policy", "policy": id, "level": level, "types": [...]}`, plus
  `"detection": "failed"` when D5 applied.
- `RequestClassification` gains `pii_types()`, the sorted union over its policy reasons.
- It is emitted as:
  - the hosted root-span attribute `harness.data_classification.pii_types`;
  - the decide answer field `classification_pii_types`;
  - the guard header `x-eval-data-classification-pii-types`;
  - the SDK's header-to-attribute map entry, which writes the same attribute on the call span and on the root span
    (as a union).
- Spans, the ledger and headers only ever receive type names, so a name can't leak through observability.

### D7. Quality bar, measured on a committed corpus

`backend/tests/harness/fixtures/pii_entities.yaml` holds about 150 labeled English snippets: support, billing and HR
phrasing; lower-case chat; names that are common words (Rose, Bill, Will, Mark); product and company names; cities
and countries alone; street addresses in UK, US and IN forms; invoice and order numbers. A test runs the real
detector over the corpus and requires:
- **person:** recall ≥ 0.90 and precision ≥ 0.90;
- **address:** recall ≥ 0.90 and precision ≥ 0.95;
- **must-not-match cases** (a city alone, `ABC-202611`, product names): zero hits.

A latency test asserts p95 ≤ 25 ms for a 1 000-character input on the development machine. The measured figures are
recorded in `harness/README.md`.

### D8. Packaging

`spacy` and `en_core_web_sm` are runtime dependencies of the backend:
- `spacy` pinned exactly;
- the model as a direct wheel URL from spaCy's model releases, matching the spaCy minor version.

No frontend, gateway or agent dependency changes. A deployment can still omit them; D5 then rejects the new types at
validation instead of mis-detecting.

## Risks / Trade-offs

- **[False positives make more traffic local]** Each one raises a request to `confidential`, so it goes to a local
  fallback model, which is slower and weaker than o3-mini. → The corpus precision bar; the ignore list for product
  words; a dry run before the baseline update (Migration step 2) that shows how many recent turns would be
  reclassified.
- **[False negatives]** A small model misses some names, especially uncommon or lower-case ones. → The cue patterns
  in D2; the corpus recall bar; `en_core_web_md` as the documented fallback. The agent's own level remains the floor
  (`chatbot-external` stays `confidential` regardless).
- **[Tool results raise classification]** The classifier scans tool messages, so a knowledge-base passage naming a
  staff member raises the turn. → This is deliberate (stricter is safe) and documented. The effect shows up in the
  dry run.
- **[Fail-safe can over-deny]** A broken model makes every `person` policy classify, and redacting policies deny. →
  Startup refuses to report `available()` unless the model loaded. Failures are recorded per decision, and an
  operator sees them in the ledger.
- **[English only]** Non-English names and addresses are mostly missed. → Stated as a non-goal. The model setting
  allows a multilingual pipeline later.
- **[Startup cost]** Loading takes about 1 s and about 50 MB of RAM in the backend. → It happens once, at startup.

## Migration Plan

1. **Deploy** the backend with the new dependencies and restart it. Policies are unchanged, because the types are
   opt-in.
2. **Dry run.** `backend/.venv/bin/python -m app.harness.pii_dry_run --types ...` (a backend module, since it needs
   the backend's environment) replays the last 7 days of turn inputs against a proposed policy. It lists
   counts per agent of requests that would be reclassified, by type, never the values.
3. **With the operator's go-ahead**, update the org baseline: `pii-confidential.types` += `person`, `address`
   (version 5). This takes effect on the next decision, for hosted and external agents alike.
4. **Rollback.** Save a baseline without the two types (a new version), or set `EVAL_PII_NER_MODEL=off` and restart.
   The second makes the types fail validation, so the baseline must be rolled back first. Both are documented.

## Open Questions

- **The exact pinned spaCy and model versions.** Chosen at implementation, as the newest pair with Python 3.11
  wheels. This does not change the design.
- **Whether to grow the built-in product-word list.** It covers the false positives the corpus showed. Real traffic,
  from the dry run, will show whether it needs more.
