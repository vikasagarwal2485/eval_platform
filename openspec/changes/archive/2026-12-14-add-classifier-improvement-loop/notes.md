# Notes: live end-to-end check (task 8.2), 2026-12-13

## Setup

- `classifier-router-agent-hosted` revision 6 is built from active revision 5, not from `router.yaml`. The live spec
  has other targets and a different `kind_map`. Revision 6 adds the `labeller: gemma4:e4b` slot, sets
  `shadow_classifier: labeller` and raises `max_llm_calls` to 4. Promoted without a gate; the gateway synced the
  `labeller` slot.
- Classifier server on 8765 reports head versions; the combined version recorded on runs is `sha256:3f807c09…`.
- Labeller report `llms/reports/routing/20261212T154802Z.json` uploaded (report 1): gemma4:e4b passes every gate.
  The loop was then enabled with no unmet conditions: schedule 7 days, audit rate 0.02, limit `confidential`.

## Live turns

| Run | Request | Classifier (own) | gemma4 shadow | Items |
|---|---|---|---|---|
| 8ed501c9 | how do i reset my password on your app | support 1.0, product 1.0, simple 0.72 | support, product | 2 × agreed_confident |
| 08c5186e | what does your premium plan include | support 0.53, planning 0.32 (both deferred; qwen3 completed support/product) | support, product | intent agreed_unsure (training), domain disagreed (review) |
| 023779c1 | explain why the sky is blue and 17 × 23 | reasoning 1.0, arithmetic 0.72, simple 0.6 | qa, world | intent disagreed while confident (review), domain disagreed (review) |
| 673ab7e3 | write me a haiku about autumn rain | generation 0.99, draft 0.67, simple 0.95 | generation, draft, simple | agreed_confident, agreed_unsure (training), band audit (review) |

- **Shadow after the answer works.** In run 673ab7e3 the shadow span ended at 06:08:40, after the run ended at
  06:08:32; the run record was then updated. In run 8ed501c9 the shadow finished before the hand-off and was
  recorded with the turn. Answers took 25-31 s (hand-off targets); the reasoning hand-off took 198 s.
- **The worker** compared runs on its 5-minute ticks (06:06:48 and 06:11:48), and the watermark stopped at the
  reasoning run while it was still running.
- **Review and export.** Item 4 (`planning` → `product`) was resolved as accept-labeller to gold. The export then
  had 1 gold row (`label=product`), and the run's intent training row was left out (`excluded.in_gold: 1`): a turn
  goes to gold or training, never both.
- **Release.** Provider `classifier_candidate` (custom, `http://127.0.0.1:8766`, the same bundle) was registered as
  release 1 with version `sha256:3f807c09…`. Its evaluation is `insufficient` (fresh gold: intent 0, domain 1,
  band 0 rows; no frozen-gold report). Recommended thresholds kept the current values. Promoting an insufficient
  release was not tried live; it is covered by `test_classifier_release.py`.

## Found and fixed during the check

1. **The watermark could pass a running run.** The comparison read only finished runs. If a later run finished
   first, the watermark moved past the running one and it was never compared. Now a running run holds the watermark
   like a pending shadow does; one still running an hour after it started is skipped as `never_finished` (task 1.6).
2. **Chat-model classify and routing spans had no duration.** `started_at` was not passed, so the labeller's and
   the routing model's latency were invisible in the ledger and the trace. Fixed (task 1.6).

The backend running now predates both fixes; restart it to pick them up.

## Open: gemma4 misuses `confidence` on the catalog classify tool

In 3 of 4 shadow calls, gemma4 copied its answers into `confidence` instead of scores, for example
`"confidence": {"difficulty": 0.2, "domain": "product", "intent": "support"}`. Ollama does not enforce the tool
schema. Effects:
- the labeller's difficulty is dropped whenever its "confidence" is below `llm_min_confidence` (0.6), so
  difficulty bands are rarely compared (1 of 4 turns);
- the labeller's intent and domain confidences are recorded as none;
- intent and domain values are unaffected.

The labeller report measured gemma4 on the llms prompt, not on this tool, so the qualification does not cover this
behaviour. Options:
- (a) treat a non-numeric confidence as malformed and retry once (one more gemma4 call on most turns);
- (b) let the labeller's difficulty bypass `llm_min_confidence`, since the shadow never routes;
- (c) qualify the labeller on the platform's own tool.

## Redesign: the router's evaluator is the labeller (2026-12-13)

The in-turn shadow above was replaced (design D1, D3, D13). The labeller is now one of the router's evaluators,
asked by the improvement worker after the turn through the gateway, so the router's spec, routing, latency and
budgets no longer change for the loop. The labelling request uses a JSON-schema `response_format`, which Ollama
enforces, so `confidence` should now hold numbers; difficulty is read without `llm_min_confidence`, which answers
the open finding above with option (b). The live check of this is task 9.8.

Live changes so far:
- revision 7 of `classifier-router-agent-hosted` (revision 5's spec: no `labeller` slot or shadow, `max_llm_calls`
  2) was created and promoted; revision 6 is retired;
- the router's evaluators were empty, so `gemma4:e4b` was set as its evaluator. This also turns on live judging of
  the router's turns by `gemma4:e4b` (sample rate 1.0);
- the loop was disabled so the old worker does not skip new turns; it keeps its rows and watermark;
- the local database was upgraded to `0029` (it is additive; the backend upgrades to head at start-up anyway).
