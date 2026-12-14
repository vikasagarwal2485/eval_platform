"""The evaluator invariant: a model never evaluates a turn it helped produce (design D5).

Pure and Ollama-free, like `plan_judgements` for benchmark runs, so the invariant is unit-testable without a
running Ollama or any provider. `same_model`/`same_family` are also used directly by agent settings validation
(an evaluator equal to the declared model is rejected at save time).
"""

from __future__ import annotations

from collections.abc import Callable, Collection
from dataclasses import dataclass, field

from app.providers.refs import parse_ref

DigestLookup = Callable[[str], str | None]


def _base_family(model_id: str) -> str:
    """The part of a model id before its first ':' - `qwen3` for `qwen3:8b` and for `qwen3:latest`."""
    return model_id.split(":", 1)[0]


# add-config-first-agent-harness: a gateway-routed call is recorded with the concrete deployment the gateway reports
# (`x-litellm-model-name`), e.g. `ollama_chat/qwen3:8b` for the local model the registry calls `qwen3:8b`. Those are
# the same model, so a local reference is compared without LiteLLM's local-provider prefix - otherwise an evaluator
# `qwen3:8b` would be wrongly allowed to judge turns its own model produced through the gateway.
_LITELLM_LOCAL_PREFIXES = ("ollama_chat/", "ollama/")


def _local_name(ref: str) -> str:
    for prefix in _LITELLM_LOCAL_PREFIXES:
        if ref.startswith(prefix) and len(ref) > len(prefix):
            return ref[len(prefix) :]
    return ref


def _parse(ref: str, local_providers: Collection[str] = ()):
    r = parse_ref(ref)
    if not r.is_cloud:
        return parse_ref(_local_name(ref))
    # add-ollama-provider-kind: `@ollama-main/gemma4:e4b` is the Ollama model `gemma4:e4b` behind a registered
    # provider, and the gateway reports its calls as `ollama_chat/gemma4:e4b` - one model, three spellings
    if r.provider in local_providers and not r.model.startswith("@"):
        return parse_ref(_local_name(r.model))
    return r


def same_model(
    a: str, b: str, digest_of: DigestLookup | None = None, *, local_providers: Collection[str] = ()
) -> bool:
    """True if `a` and `b` refer to the same model.

    Two enterprise references match only on (provider, model id) - providers report no digest. Two Ollama names
    match on the normalized reference (ignoring a LiteLLM local-provider prefix such as `ollama_chat/`), or, when
    `digest_of` resolves both to the same non-empty digest, on that (so `qwen3:8b` and `qwen3:latest` count as the
    same model when they resolve to one download). `local_providers`: the registered `ollama`-kind provider names;
    a reference to one of them is compared as the Ollama name it carries.
    """
    try:
        ra, rb = _parse(a, local_providers), _parse(b, local_providers)
    except ValueError:
        return a == b
    if ra == rb:
        return True
    if ra.is_cloud or rb.is_cloud:
        return False  # cloud references never match by digest; providers report none
    if digest_of is not None:
        da, db = digest_of(ra.model), digest_of(rb.model)
        if da and db and da == db:
            return True
    return False


def same_family(a: str, b: str, *, local_providers: Collection[str] = ()) -> bool:
    """True if `a` and `b` are different models of the same family/provider (e.g. `qwen3:8b` vs `qwen3:32b`)."""
    try:
        ra, rb = _parse(a, local_providers), _parse(b, local_providers)
    except ValueError:
        return False
    if ra.provider != rb.provider:
        return False
    return ra.model != rb.model and _base_family(ra.model) == _base_family(rb.model)


@dataclass(frozen=True)
class EvaluatorPlan:
    """Which of an agent's configured evaluators may score one turn, by identity alone (no availability check)."""

    eligible: list[str] = field(default_factory=list)
    same_family: list[str] = field(default_factory=list)  # eligible evaluators flagged as likely self-preference
    skip_reason: str | None = None  # set (and eligible empty) when the turn cannot be evaluated at all


def plan_turn_evaluators(
    evaluators: list[str],
    turn_models: list[str],
    *,
    models_unknown: bool = False,
    digest_of: DigestLookup | None = None,
    local_providers: Collection[str] = (),
) -> EvaluatorPlan:
    """Who may evaluate a turn, given the models that actually produced it.

    `models_unknown` or an empty `turn_models` means the agent did not report which model(s) it used: the turn is
    never evaluated by default rather than assumed safe to judge with anything (design D5/spec `trace-ingestion`).
    """
    if models_unknown or not turn_models:
        return EvaluatorPlan(skip_reason="agent_model_unknown")
    eligible: list[str] = []
    flagged: list[str] = []
    for e in evaluators:
        if any(same_model(e, m, digest_of, local_providers=local_providers) for m in turn_models):
            continue  # this evaluator produced (part of) the turn: never eligible for it
        eligible.append(e)
        if any(same_family(e, m, local_providers=local_providers) for m in turn_models):
            flagged.append(e)
    if not eligible:
        return EvaluatorPlan(skip_reason="no_eligible_evaluator")
    return EvaluatorPlan(eligible=eligible, same_family=flagged)
