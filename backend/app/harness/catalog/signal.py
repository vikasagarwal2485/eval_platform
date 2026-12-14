"""The normalised signal (spec `agent-harness-catalog-routing`, "Classifiers of either kind produce the same normalised
signal" and "Difficulty is estimated in the catalog's declared order"; design.md D5, D15).

`{guards, intent, domain, difficulty, discarded, unmapped}`. Every value carries its confidence and a **producer** - how
it was obtained, never which role the router played:

    method   classifier_head | llm_classification | llm_estimate | heuristic | default
    model    the model reference, when a model produced it
    step     classify | complete | fallback
    head, label   a classifier head and its raw label;  tool   the forced tool a chat model answered through

Intent and domain take the first acceptable producer (classifier, then the completion call); a classifier's domain is
kept only when it belongs to the final intent. Difficulty is collected as candidates from every producer and chosen
by the catalog's `difficulty.estimate` order (`classifier`, `llm`, `heuristic`), an LLM estimate counting only with a
confidence at or above `difficulty.llm_min_confidence`; every rejected candidate is recorded with its reason.
"""

from __future__ import annotations

import copy
from typing import Any

from app.harness.catalog.model import TaskCatalog
from app.harness.catalog.prompts import NO_DOMAIN

METHOD_ORDER_KEY = {"classifier_head": "classifier", "llm_estimate": "llm", "heuristic": "heuristic"}


def producer(method: str, *, step: str, model: str | None = None, **extra) -> dict[str, Any]:
    out = {"method": method, "step": step}
    if model is not None:
        out["model"] = model
    out.update({k: v for k, v in extra.items() if v is not None})
    return out


def empty() -> dict[str, Any]:
    return {"guards": {}, "intent": None, "domain": None, "difficulty": None, "difficulty_candidates": [],
            "discarded": [], "unmapped": []}


def _num(v) -> float | None:
    if isinstance(v, str):
        try:
            v = float(v)
        except ValueError:
            return None
    if isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= v <= 1:
        return float(v)
    return None


# ------------------------------------------------------------------ producers
def from_custom(cat: TaskCatalog, results: dict[str, dict], *, model: str | None = None) -> dict[str, Any]:
    """A custom-kind classifier's `/classify` results (head -> {label, confidence}) through the catalog's maps."""
    sig = empty()
    mapped_heads = {m.head for m in cat.signals}
    for head in sorted(set(results) - mapped_heads):
        sig["unmapped"].append({"head": head, "label": (results[head] or {}).get("label")})
    for m in cat.signals:
        res = results.get(m.head)
        if not isinstance(res, dict):
            continue
        label, confidence = res.get("label"), _num(res.get("confidence"))
        prod = producer("classifier_head", step="classify", model=model, head=m.head, label=label)
        below = m.min_confidence is not None and (confidence or 0) < m.min_confidence
        if m.guard is not None:
            triggered = label == m.label
            if triggered and below:
                sig["discarded"].append({"dimension": f"guard:{m.guard}", "value": True, "reason": "below_min_confidence",
                                         "confidence": confidence, "producer": prod})
                triggered = False
            sig["guards"][m.guard] = {"triggered": triggered, "confidence": confidence, "producer": prod}
            continue
        if m.difficulty is not None:
            score = m.difficulty.get(label)
            if score is None:
                sig["unmapped"].append({"head": m.head, "label": label})
            elif below:
                sig["discarded"].append({"dimension": "difficulty", "value": score, "reason": "below_min_confidence",
                                         "confidence": confidence, "producer": prod})
            else:
                sig["difficulty_candidates"].append({"value": float(score), "confidence": confidence, "producer": prod})
            continue
        dimension = "intent" if m.intent is not None else "domain"
        table = m.intent if m.intent is not None else m.domain
        value = (table or {}).get(label)
        if value is None:
            sig["unmapped"].append({"head": m.head, "label": label})
            continue
        if below:
            sig["discarded"].append({"dimension": dimension, "value": value, "reason": "below_min_confidence",
                                     "confidence": confidence, "producer": prod})
            continue
        if sig[dimension] is None:
            sig[dimension] = {"value": value, "confidence": confidence, "producer": prod}
    return sig


def from_tool_args(cat: TaskCatalog, args: dict, *, step: str, model: str | None, tool: str,
                   fields: list[str] | None = None) -> dict[str, Any]:
    """A chat model's tool arguments - the classifier's (`step="classify"`: labels are `llm_classification`) or the
    completion call's (`step="complete"`: `llm_estimate`) - accepting only declared values. Difficulty is always an
    `llm_estimate` candidate. An off-catalog value is recorded as discarded and counts as missing."""
    sig = empty()
    conf = args.get("confidence") if isinstance(args.get("confidence"), dict) else {}
    label_method = "llm_classification" if step == "classify" else "llm_estimate"
    labels = producer(label_method, step=step, model=model, tool=tool)
    wanted = fields or ["intent", "domain", "difficulty"]
    if "intent" in wanted and "intent" in args:
        v = args.get("intent")
        if v in cat.intents:
            sig["intent"] = {"value": v, "confidence": _num(conf.get("intent")), "producer": labels}
        else:
            sig["discarded"].append({"dimension": "intent", "value": v, "reason": "not_in_catalog", "producer": labels})
    if "domain" in wanted and "domain" in args:
        v = args.get("domain")
        if v in cat.all_domains():
            sig["domain"] = {"value": v, "confidence": _num(conf.get("domain")), "producer": labels}
        elif v != NO_DOMAIN:
            sig["discarded"].append({"dimension": "domain", "value": v, "reason": "not_in_catalog", "producer": labels})
        else:
            sig["domain"] = {"value": None, "confidence": _num(conf.get("domain")), "producer": labels}
    if "difficulty" in wanted and "difficulty" in args:
        estimate = producer("llm_estimate", step=step, model=model, tool=tool)
        v = _num(args.get("difficulty"))
        if v is not None:
            sig["difficulty_candidates"].append({"value": v, "confidence": _num(conf.get("difficulty")),
                                                 "producer": estimate})
        else:
            sig["discarded"].append({"dimension": "difficulty", "value": args.get("difficulty"),
                                     "reason": "not_in_range", "producer": estimate})
    guards = args.get("guards") if isinstance(args.get("guards"), dict) else {}
    for g in cat.guards:
        if isinstance(guards.get(g.id), bool):
            sig["guards"][g.id] = {"triggered": guards[g.id], "confidence": None, "producer": labels}
    return sig


def merge(base: dict[str, Any], fill: dict[str, Any]) -> dict[str, Any]:
    """`base` with `fill`'s values only where `base` has none (the first producer of a label wins); difficulty
    candidates, discards and unmapped labels accumulate."""
    out = copy.deepcopy(base)
    for dim in ("intent", "domain"):
        if out[dim] is None and fill.get(dim) is not None:
            out[dim] = fill[dim]
    for gid, g in (fill.get("guards") or {}).items():
        out["guards"].setdefault(gid, g)
    out["difficulty_candidates"] += fill.get("difficulty_candidates") or []
    out["discarded"] += fill.get("discarded") or []
    out["unmapped"] += fill.get("unmapped") or []
    return out


def prefer_fitting_domain(cat: TaskCatalog, merged: dict[str, Any], base: dict[str, Any],
                          fill: dict[str, Any]) -> dict[str, Any]:
    """When both the classifier and the completion call named a domain, keep the classifier's if it belongs to the
    final intent, otherwise the completion call's (recording the classifier's as discarded)."""
    intent = (merged["intent"] or {}).get("value")
    mine, theirs = base.get("domain"), fill.get("domain")
    if not mine or not theirs or intent not in cat.intents:
        return merged
    if mine.get("value") in cat.intents[intent].domains:
        return merged
    out = copy.deepcopy(merged)
    out["domain"] = theirs
    out["discarded"].append({"dimension": "domain", "value": mine.get("value"), "reason": "not_a_domain_of_intent",
                             "confidence": mine.get("confidence"), "producer": mine.get("producer")})
    return out


# ------------------------------------------------------------------ difficulty by the declared order
def _order_key(candidate: dict) -> str | None:
    return METHOD_ORDER_KEY.get((candidate.get("producer") or {}).get("method"))


def rejection(cat: TaskCatalog, candidate: dict) -> str | None:
    """Why a difficulty candidate may not be used, or None when it is acceptable."""
    key = _order_key(candidate)
    if key not in cat.difficulty.estimate:
        return "not_in_order"
    floor = cat.difficulty.llm_min_confidence
    if key == "llm" and floor is not None:
        if candidate.get("confidence") is None:
            return "no_confidence"
        if candidate["confidence"] < floor:
            return "below_min_confidence"
    return None


def needs_llm_difficulty(cat: TaskCatalog, sig: dict[str, Any]) -> bool:
    """Whether the completion call should be asked for difficulty: `llm` is in the order and no method ranked at or
    before it has already produced an acceptable value."""
    order = cat.difficulty.estimate
    if "llm" not in order:
        return False
    rank = order.index("llm")
    return not any(rejection(cat, c) is None and order.index(_order_key(c)) <= rank
                   for c in sig.get("difficulty_candidates") or [])


def missing(cat: TaskCatalog, sig: dict[str, Any]) -> list[str]:
    """What the completion call must still supply: the intent; a domain (always while the intent is unknown, since a
    classifier's domain may not fit it; otherwise when the intent declares domains and none fits yet); and the
    difficulty when the estimation order calls for an LLM estimate."""
    out = []
    if sig["intent"] is None:
        out.append("intent")
    intent = (sig["intent"] or {}).get("value")
    if cat.all_domains():
        if intent is None:
            out.append("domain")
        elif sig["domain"] is None and cat.intents.get(intent) is not None and cat.intents[intent].domains:
            out.append("domain")
    if needs_llm_difficulty(cat, sig):
        out.append("difficulty")
    return out


def unresolved(cat: TaskCatalog, sig: dict[str, Any]) -> list[str]:
    """Why the classifier left each `missing()` dimension to the completion call, as `dimension:reason`:

        below_min_confidence  a value was produced but under its threshold
        unmapped              a head answered with a label its signal map does not list
        not_in_catalog        a chat-model classifier answered outside the catalog's ids
        no_confidence         a chat-model difficulty estimate stated no confidence
        intent_unresolved     the domain is asked again because the intent is (a classifier's domain may not fit it)
        no_signal             nothing produced the dimension

    Empty exactly when nothing is missing, so it explains every field the completion call is asked for."""
    head_dim = {m.head: ("difficulty" if m.difficulty is not None else "intent" if m.intent is not None else "domain")
                for m in cat.signals if m.guard is None}
    out = []
    for dim in missing(cat, sig):
        reason = next((d["reason"] for d in sig["discarded"] if d.get("dimension") == dim), None)
        if reason is None and dim == "difficulty":
            reason = next((r for c in sig.get("difficulty_candidates") or [] if (r := rejection(cat, c))), None)
        if reason is None and any(head_dim.get(u.get("head")) == dim for u in sig["unmapped"]):
            reason = "unmapped"
        if reason is None and dim == "domain" and sig["domain"] is not None:
            reason = "intent_unresolved"
        out.append(f"{dim}:{reason or 'no_signal'}")
    return out


def _select_difficulty(cat: TaskCatalog, candidates: list[dict], discarded: list[dict]) -> dict[str, Any]:
    order = cat.difficulty.estimate
    best = None
    for c in candidates:
        reason = rejection(cat, c)
        if reason is not None:
            discarded.append({"dimension": "difficulty", "value": c["value"], "reason": reason,
                              "confidence": c.get("confidence"), "producer": c["producer"]})
            continue
        if best is None or order.index(_order_key(c)) < order.index(_order_key(best)):
            if best is not None:
                discarded.append({"dimension": "difficulty", "value": best["value"], "reason": "lower_in_order",
                                  "confidence": best.get("confidence"), "producer": best["producer"]})
            best = c
        else:
            discarded.append({"dimension": "difficulty", "value": c["value"], "reason": "lower_in_order",
                              "confidence": c.get("confidence"), "producer": c["producer"]})
    if best is None:
        return {"value": None, "band": None, "producer": producer("default", step="fallback")}
    return {"value": best["value"], "confidence": best.get("confidence"), "band": cat.band_of(best["value"]),
            "producer": best["producer"]}


def finalize(cat: TaskCatalog, sig: dict[str, Any], heuristic) -> dict[str, Any]:
    """The final signal: a domain the chosen intent does not declare is discarded; difficulty is chosen from its
    candidates (plus the heuristic, when the order includes it) by the catalog's estimation order."""
    out = copy.deepcopy(sig)
    intent = (out["intent"] or {}).get("value")
    domain = (out["domain"] or {}).get("value")
    if domain is not None and (intent not in cat.intents or domain not in cat.intents[intent].domains):
        out["discarded"].append({"dimension": "domain", "value": domain, "reason": "not_a_domain_of_intent",
                                 "confidence": (out["domain"] or {}).get("confidence"),
                                 "producer": (out["domain"] or {}).get("producer")})
        out["domain"] = None
    if out["domain"] is not None and out["domain"].get("value") is None:
        out["domain"] = None
    candidates = list(out.pop("difficulty_candidates", []))
    if "heuristic" in cat.difficulty.estimate:
        candidates.append({"value": heuristic(), "confidence": None, "producer": producer("heuristic", step="fallback")})
    out["difficulty"] = _select_difficulty(cat, candidates, out["discarded"])
    for g in cat.guards:
        out["guards"].setdefault(g.id, {"triggered": False, "confidence": None, "producer": None})
    return out


def own_view(cat: TaskCatalog, sig: dict[str, Any]) -> dict[str, dict]:
    """The classifier's own answer per dimension, as it gave it - including a value below its `min_confidence`, which
    `from_custom` keeps only as `discarded` (add-classifier-improvement-loop design.md D2). For the improvement loop's
    comparison: `{"intent" | "domain" | "band": {"value", "confidence", "confident"}}`, a dimension the classifier gave
    no value for left out. `confident` is whether the value cleared its threshold; difficulty is compared by band."""
    out: dict[str, dict] = {}

    def put(dim: str, value, confidence, confident: bool) -> None:
        if value is not None and dim not in out:
            out[dim] = {"value": value, "confidence": confidence, "confident": confident}

    for dim in ("intent", "domain"):
        entry = sig.get(dim)
        if entry:
            put(dim, entry.get("value"), entry.get("confidence"), True)
    for cand in sig.get("difficulty_candidates") or []:
        if _num(cand.get("value")) is not None:
            put("band", cat.band_of(float(cand["value"])), cand.get("confidence"), True)
    for d in sig.get("discarded") or []:
        if d.get("reason") != "below_min_confidence":
            continue
        dim = d.get("dimension")
        if dim in ("intent", "domain"):
            put(dim, d.get("value"), d.get("confidence"), False)
        elif dim == "difficulty" and _num(d.get("value")) is not None:
            put("band", cat.band_of(float(d["value"])), d.get("confidence"), False)
    return out


def finalize_shadow(cat: TaskCatalog, sig: dict[str, Any]) -> dict[str, Any]:
    """A shadow classifier's signal as the classifier alone produced it - nothing completed, no heuristic - so the
    agreement report measures the classifier itself (design.md D8)."""
    out = copy.deepcopy(sig)
    intent = (out["intent"] or {}).get("value")
    domain = (out["domain"] or {}).get("value")
    if domain is not None and intent is not None and (intent not in cat.intents or domain not in cat.intents[intent].domains):
        out["discarded"].append({"dimension": "domain", "value": domain, "reason": "not_a_domain_of_intent",
                                 "producer": (out["domain"] or {}).get("producer")})
        out["domain"] = None
    selected = _select_difficulty(cat, list(out.pop("difficulty_candidates", [])), out["discarded"])
    out["difficulty"] = selected if selected["value"] is not None else None
    return out
