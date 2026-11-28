"""Runtime tier selection and the per-turn cost ceiling (spec `agent-harness-model-tiers`; design.md D4, D5)."""

from __future__ import annotations

from dataclasses import dataclass

from app.core.cost import compute_cost
from app.harness.spec import AgentSpec, TieredSlot
from app.providers.refs import is_cloud_ref, parse_ref

# Below this many recorded calls of a slot's tier, the ceiling estimate uses `expected_completion_tokens`.
MIN_HISTORY_CALLS = 20
HISTORY_WINDOW = 200


def effective_ceiling(spec: AgentSpec, org_caps, limits: dict) -> float | None:
    """The per-turn tier cost ceiling: the lowest of the spec's `tiering.objective.max_cost_per_turn_usd`, the org
    baseline's `max_cost_per_turn_usd` and the run's own `max_cost_usd` budget (design.md D5). `None` = no ceiling."""
    candidates = [
        spec.tiering.objective.max_cost_per_turn_usd if spec.tiering is not None else None,
        getattr(org_caps, "max_cost_per_turn_usd", None),
    ]
    values = [v for v in candidates if v is not None]
    if not values:
        return None  # no tier ceiling declared; the run's max_cost_usd still applies post-call as before
    run_cap = limits.get("max_cost_usd")
    if run_cap is not None:
        values.append(run_cap)
    return min(values)


def estimate_prompt_tokens(messages: list[dict]) -> int:
    chars = sum(len(m.get("content") or "") for m in messages if isinstance(m.get("content"), str))
    return max(1, chars // 4)


def p90(values: list[int]) -> int:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(0.9 * len(ordered)))]


@dataclass(frozen=True)
class TierChoice:
    slot: str
    selected: str
    used: str
    difficulty: float | None
    source: str  # router | estimator | default | forced
    stepdown_reason: str | None = None
    estimated_cost: float | None = None

    def as_dict(self) -> dict:
        return {
            "slot": self.slot, "selected": self.selected, "used": self.used, "difficulty": self.difficulty,
            "source": self.source, "stepdown_reason": self.stepdown_reason, "estimated_cost": self.estimated_cost,
        }


class NoAllowedTier(Exception):
    """No tier of a slot is on a provider allowed for the request (the slot's policy fallback applies)."""

    def __init__(self, slot: str):
        super().__init__(f"no tier of slot '{slot}' is on a provider allowed for this request")
        self.slot = slot


class CeilingExhausted(Exception):
    def __init__(self, slot: str, remaining: float, cheapest: float):
        super().__init__(
            f"no tier of slot '{slot}' fits the remaining per-turn cost ceiling "
            f"(${remaining:.6f} left; the cheapest tier is estimated at ${cheapest:.6f})"
        )
        self.remaining = remaining
        self.cheapest = cheapest


def choose_tier(
    slot: str,
    entry: TieredSlot,
    *,
    difficulty: float | None,
    source: str,
    forced_tier: str | None,
    remaining: float | None,
    estimate,  # (tier) -> estimated cost of this call on that tier, USD
    allowed=None,  # (tier) -> whether its provider may be sent this request (add-classification-aware-model-routing)
) -> TierChoice:
    """Selects the slot's tier (a forced tier, else by difficulty, else `default`), then steps down while the
    tier's estimated cost exceeds what remains of the ceiling (spec "The per-turn cost ceiling is never exceeded by
    tier selection"). Raises `CeilingExhausted` when even the lowest tier does not fit."""
    if forced_tier is not None and forced_tier in entry.tiers:
        selected, source = forced_tier, "forced"
    else:
        selected = entry.select(difficulty)
        if difficulty is None:
            source = "default"
    tiers = entry.ordered_tiers()
    start, reason = selected, None
    if allowed is not None and not allowed(selected):
        # design.md D4: the nearest tier whose provider may serve this request - lower tiers first, then higher
        idx = tiers.index(selected)
        candidates = [t for t in reversed(tiers[:idx]) if allowed(t)] + [t for t in tiers[idx + 1:] if allowed(t)]
        if not candidates:
            raise NoAllowedTier(slot)
        start, reason = candidates[0], "provider_not_allowed"
    if remaining is None:
        return TierChoice(slot, selected, start, difficulty, source, reason)
    idx = tiers.index(start)
    cost: float | None = None
    while idx >= 0:
        tier = tiers[idx]
        if allowed is not None and not allowed(tier):
            idx -= 1
            continue
        cost = estimate(tier)
        # An unknown estimate (an unpriced cloud tier with too little history) never steps a call down: the
        # existing post-call cost budget still applies, and the call's measured cost becomes history (D5).
        if cost is None or cost <= remaining:
            stepped = tier != start
            why = "+".join(r for r in (reason, "cost_ceiling" if stepped else None) if r) or None
            return TierChoice(slot, selected, tier, difficulty, source, why, cost)
        idx -= 1
    raise CeilingExhausted(slot, remaining, cost or 0.0)


def estimate_call_cost(
    model_ref: str, prompt_tokens: int, expected_completion_tokens: int, history: list[dict] | None = None
) -> float | None:
    """The estimated USD cost of one call on a tier (design.md D5): with at least `MIN_HISTORY_CALLS` recorded calls
    of that tier, priced as the model the gateway actually reported for them at their p90 completion tokens;
    otherwise priced from the reference's model name at `expected_completion_tokens`. A local model costs 0; an
    unpriced cloud model is `None` (unknown)."""
    history = history or []
    if len(history) >= MIN_HISTORY_CALLS:
        completions = [h["completion_tokens"] for h in history if h.get("completion_tokens") is not None]
        models = [h["model"] for h in history if h.get("model")]
        if completions and models:
            model = max(set(models), key=models.count)
            cost = compute_cost(model, prompt_tokens, p90(completions))
            if cost is not None:
                return cost
    if not is_cloud_ref(model_ref):
        return 0.0
    try:
        name = parse_ref(model_ref).model
    except ValueError:
        return None
    return compute_cost(name, prompt_tokens, expected_completion_tokens)
