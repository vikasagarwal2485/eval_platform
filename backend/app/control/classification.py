"""Request data classification and provider allowance (spec `agent-harness-data-classification`; design.md D1, D2).

Part of the shared control plane (add-shared-control-plane D2): the same rules classify a hosted agent's request
(`classify_request`, from its spec) and an external agent's model call (`classify_level`, from its registered level
and the org baseline's policies).

A hosted request's classification is decided before any model call, from local information only - the strictest of
the agent's own `governance.data_classification`, a level the caller declares (it can only raise it), every `pii` /
`pattern_guard` policy with `classify_as` (org baseline first, then the agent's) that matches the *raw* input, and the
level a parent passes on a hand-off. It then decides, per call, whether a provider may be sent the request
(`OrgBaseline.provider_allowed` for that level).
"""

from __future__ import annotations

from dataclasses import dataclass, field

from app.harness.policies.builtin import find_pii, pattern_matches
from app.harness.spec import ENTITY_PII_TYPES, AgentSpec, PatternGuardPolicy, PiiPolicy

LEVELS: tuple[str, ...] = ("public", "internal", "confidential", "restricted")


def rank(level: str) -> int:
    return LEVELS.index(level)


def strictest(*levels: str | None) -> str:
    present = [lv for lv in levels if lv in LEVELS]
    return max(present, key=rank) if present else "internal"


@dataclass
class RequestClassification:
    level: str
    reasons: list[dict] = field(default_factory=list)  # {"source": agent|caller|policy|parent, "level", "policy"?}
    ignored: list[dict] = field(default_factory=list)  # a caller label looser than the agent's own
    declared: str | None = None  # the caller's label as sent - whether it raised, matched or was ignored

    def as_dict(self) -> dict:
        out = {"level": self.level, "reasons": self.reasons, "ignored": self.ignored}
        if self.declared is not None:
            out["declared"] = self.declared
        return out

    def trace_attributes(self) -> dict:
        """The root span's classification attributes (None values are not set)."""
        from app.harness import telemetry as T

        return {
            T.HARNESS_DATA_CLASSIFICATION: self.level,
            T.HARNESS_DATA_CLASSIFICATION_REASONS: ",".join(self.reason_labels()),
            T.HARNESS_DATA_CLASSIFICATION_CALLER: self.declared,
            T.HARNESS_DATA_CLASSIFICATION_CALLER_IGNORED: True if any(
                i["source"] == "caller" for i in self.ignored) else None,
            T.HARNESS_DATA_CLASSIFICATION_PII_TYPES: ",".join(self.pii_types()) or None,
        }

    def pii_types(self) -> list[str]:
        """The personal-data types the matching `pii` policies found - type names only, never values
        (add-pii-entity-detection D6)."""
        return sorted({t for r in self.reasons for t in r.get("types") or []})

    def reason_labels(self) -> list[str]:
        return [f"policy:{r['policy']}" if r["source"] == "policy" else r["source"] for r in self.reasons]


def _policy_matches(policy, text: str) -> dict | None:
    """None when `policy` does not match `text`; otherwise what it found - `{"types": [...]}` for a `pii` policy
    (plus `"detection": "failed"` when names or addresses could not be checked, which counts as found: D5)."""
    if isinstance(policy, PiiPolicy):
        from app.harness.policies.entities import DetectionFailed

        try:
            counts = find_pii(text, list(policy.config.types))[1]
        except DetectionFailed:
            return {"types": sorted(t for t in policy.config.types if t in ENTITY_PII_TYPES), "detection": "failed"}
        return {"types": sorted(counts)} if counts else None
    if isinstance(policy, PatternGuardPolicy):
        return {} if pattern_matches(policy, text) else None
    return None


def classify_request(spec: AgentSpec, org, text: str, *, declared: str | None = None,
                     parent: str | None = None) -> RequestClassification:
    """A hosted request: the agent's spec level and policies, plus the org baseline's."""
    return classify_level(spec.governance.data_classification, [*getattr(org, "policies", []), *spec.policies],
                          text, declared=declared, parent=parent)


def classify_level(own: str, policies, text: str, *, declared: str | None = None,
                   parent: str | None = None) -> RequestClassification:
    """The strictest of the agent's own level `own`, a caller label (raise only), a parent's level and every
    `classify_as` input policy in `policies` that matches `text`. Calls no model."""
    reasons = [{"source": "agent", "level": own}]
    ignored: list[dict] = []
    if declared is not None:
        if rank(declared) > rank(own):
            reasons.append({"source": "caller", "level": declared})
        elif rank(declared) < rank(own):
            ignored.append({"source": "caller", "level": declared, "reason": "looser_than_agent"})
    if parent is not None and rank(parent) > rank(own):
        reasons.append({"source": "parent", "level": parent})
    for policy in policies:
        level = getattr(policy, "classify_as", None)
        if level is None or not policy.enabled or "input" not in policy.hooks:
            continue
        found = _policy_matches(policy, text)
        if found is not None:
            reasons.append({"source": "policy", "policy": policy.id, "level": level, **found})
    return RequestClassification(strictest(*(r["level"] for r in reasons)), reasons, ignored, declared)


def tags_allowed(org, level: str, tags: set[str] | None) -> bool:
    """Whether a provider with `tags` may be sent a `level` request. No tags (an unregistered provider) is never
    allowed."""
    return bool(tags) and org.provider_allowed(level, tags)
