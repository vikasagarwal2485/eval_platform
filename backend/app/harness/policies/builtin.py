"""The built-in policy types (spec `agent-harness-policies`, "Built-in policy types").

Every type is deterministic and pure: `evaluate(policy, hook, text, ctx)` returns an `Outcome` and never calls a
model service or the network, so policy latency is negligible and results are reproducible (design.md D7). The `pii`
types `person` and `address` use an in-process entity model (`entities.py`, add-pii-entity-detection); when it cannot
run, the policy fails safe (`pii_detection_failed`). An outcome's
`meta` describes what was found (types, counts) and never contains the matched text itself.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Literal

from jsonschema import Draft202012Validator

from app.harness.spec import (
    ENTITY_PII_TYPES,
    InputLengthPolicy,
    OutputSchemaPolicy,
    PatternGuardPolicy,
    PiiPolicy,
    Policy,
)

Kind = Literal["allow", "deny", "redact", "retry"]


@dataclass
class Outcome:
    kind: Kind
    text: str
    reason: str = ""
    meta: dict[str, Any] = field(default_factory=dict)
    retry_prompt: str | None = None


@dataclass(frozen=True)
class SchemaTarget:
    """What `output_schema` checks against when its own config names nothing: the spec's `output` section."""

    labels: tuple[str, ...] | None = None
    json_schema: dict | None = None


# ------------------------------------------------------------------ input_length
def _input_length(policy: InputLengthPolicy, text: str) -> Outcome:
    limit = policy.config.max_chars
    if len(text) > limit:
        return Outcome("deny", text, f"input is {len(text)} characters, over the limit of {limit}",
                       {"length": len(text), "max_chars": limit})
    return Outcome("allow", text)


# ------------------------------------------------------------------ pattern_guard
def pattern_matches(policy: PatternGuardPolicy, text: str) -> list[int]:
    """Indexes of the policy's patterns that match `text` (detection only)."""
    flags = re.IGNORECASE if policy.config.ignore_case else 0
    return [i for i, pattern in enumerate(policy.config.patterns) if re.compile(pattern, flags).search(text)]


def _pattern_guard(policy: PatternGuardPolicy, text: str) -> Outcome:
    if policy.action == "classify":
        return Outcome("allow", text)  # detection feeds the data classification only (classification.py)
    flags = re.IGNORECASE if policy.config.ignore_case else 0
    matched: list[int] = []
    out = text
    for i, pattern in enumerate(policy.config.patterns):
        rx = re.compile(pattern, flags)
        if rx.search(out):
            matched.append(i)
            if policy.action == "redact":
                out = rx.sub(policy.config.replacement, out)
    if not matched:
        return Outcome("allow", text)
    meta = {"patterns": matched}
    if policy.action == "deny":
        return Outcome("deny", text, f"text matched blocked pattern(s) {matched}", meta)
    return Outcome("redact", out, f"redacted text matching pattern(s) {matched}", meta)


# ------------------------------------------------------------------ pii
_EMAIL = re.compile(r"(?<![\w.+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}(?![\w-])")
_CARD = re.compile(r"(?<![\d-])(?:\d[ -]?){12,18}\d(?![\d-])")
_NATIONAL_ID = re.compile(r"(?<![\d-])(?!000|666|9\d\d)\d{3}-(?!00)\d{2}-(?!0000)\d{4}(?![\d-])")
_IPV4 = re.compile(r"(?<![\d.])(?:(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)\.){3}(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)(?![\d.])")
_IPV6 = re.compile(
    r"(?<![:\w])(?:[0-9A-Fa-f]{1,4}:){7}[0-9A-Fa-f]{1,4}(?![:\w])"
    r"|(?<![:\w])(?:[0-9A-Fa-f]{1,4}:){1,6}:(?:[0-9A-Fa-f]{1,4}:){0,5}[0-9A-Fa-f]{1,4}(?![:\w])"
)
_PHONE = re.compile(
    r"(?<![\w+])(?:\+\d{1,3}[\s.-]?)?(?:\(\d{2,4}\)|\d{2,4})[\s.-]\d{3,4}[\s.-]\d{3,4}(?![\w])"
    r"|(?<![\w+])\+\d{7,14}(?!\w)"
)

PLACEHOLDERS = {
    "email": "[REDACTED_EMAIL]",
    "card": "[REDACTED_CARD]",
    "national_id": "[REDACTED_NATIONAL_ID]",
    "ip": "[REDACTED_IP]",
    "phone": "[REDACTED_PHONE]",
    "person": "[REDACTED_PERSON]",
    "address": "[REDACTED_ADDRESS]",
}
_PLACEHOLDER = re.compile(r"\[REDACTED_[A-Z_]+\]")


def luhn_ok(digits: str) -> bool:
    total, parity = 0, len(digits) % 2
    for i, ch in enumerate(digits):
        d = int(ch)
        if i % 2 == parity:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


def _sub_counting(rx: re.Pattern, text: str, placeholder: str, accept=lambda m: True) -> tuple[str, int]:
    count = 0

    def repl(m: re.Match) -> str:
        nonlocal count
        if not accept(m):
            return m.group(0)
        count += 1
        return placeholder

    return rx.sub(repl, text), count


def _card_match(m: re.Match) -> bool:
    digits = re.sub(r"\D", "", m.group(0))
    return 13 <= len(digits) <= 19 and luhn_ok(digits)


_REGEX_STEPS: list[tuple[str, re.Pattern, Any]] = [
    ("email", _EMAIL, lambda m: True),
    ("card", _CARD, _card_match),
    ("national_id", _NATIONAL_ID, lambda m: True),
    ("ip", _IPV4, lambda m: True),
    ("ip", _IPV6, lambda m: ":" in m.group(0) and any(c.isalpha() or c == ":" for c in m.group(0))),
    ("phone", _PHONE, lambda m: len(re.sub(r"\D", "", m.group(0))) >= 7),
]


def pii_values(text: str, types: list[str]) -> dict[str, list[str]]:
    """The values `find_pii` would redact, by type, found the same way and in the same order. For a caller that
    holds the text in memory and must put a released value back - never stored."""
    values: dict[str, list[str]] = {}
    out = text
    wanted = set(types)
    for kind, rx, accept in _REGEX_STEPS:
        if kind not in wanted:
            continue

        def repl(m: re.Match, kind=kind, accept=accept) -> str:
            if not accept(m):
                return m.group(0)
            values.setdefault(kind, []).append(m.group(0))
            return PLACEHOLDERS[kind]

        out = rx.sub(repl, out)
    if wanted & set(ENTITY_PII_TYPES):
        from app.harness.policies import entities

        taken = [m.span() for m in _PLACEHOLDER.finditer(out)]
        for sp in entities.find(out, [k for k in ENTITY_PII_TYPES if k in wanted]):
            if not any(s < sp.end and sp.start < e for s, e in taken):
                values.setdefault(sp.kind, []).append(out[sp.start:sp.end])
    return values


def find_pii(text: str, types: list[str]) -> tuple[str, dict[str, int]]:
    """Returns (redacted text, {type: count}). Order matters: emails first (they can contain digits), then the
    digit-heavy types from most to least specific, so a card number is never mistaken for a phone number. Names and
    addresses come last, found on the already-redacted text, so a value another type found ("alberto@x.com") is
    reported once. Raises `entities.DetectionFailed` when `person` / `address` were asked for and could not be
    detected - callers fail safe."""
    counts: dict[str, int] = {}
    out = text
    wanted = set(types)
    for kind, rx, accept in _REGEX_STEPS:
        if kind not in wanted:
            continue
        out, n = _sub_counting(rx, out, PLACEHOLDERS[kind], accept)
        if n:
            counts[kind] = counts.get(kind, 0) + n
    if wanted & set(ENTITY_PII_TYPES):
        from app.harness.policies import entities

        taken = [m.span() for m in _PLACEHOLDER.finditer(out)]
        spans = [sp for sp in entities.find(out, [k for k in ENTITY_PII_TYPES if k in wanted])
                 if not any(s < sp.end and sp.start < e for s, e in taken)]
        for sp in reversed(spans):
            out = out[:sp.start] + PLACEHOLDERS[sp.kind] + out[sp.end:]
            counts[sp.kind] = counts.get(sp.kind, 0) + 1
    return out, counts


def _pii(policy: PiiPolicy, text: str) -> Outcome:
    if policy.action == "classify":
        return Outcome("allow", text)  # detection feeds the data classification only (classification.py)
    from app.harness.policies.entities import DetectionFailed

    try:
        redacted, counts = find_pii(text, list(policy.config.types))
    except DetectionFailed as exc:
        # fail safe (add-pii-entity-detection D5): text that could not be checked is never passed on unchecked -
        # deny and redact both deny
        kinds = [k for k in policy.config.types if k in ENTITY_PII_TYPES]
        return Outcome("deny", text, f"pii_detection_failed: could not check for {', '.join(kinds)} ({exc})",
                       {"types": kinds, "detection": "failed", "code": "pii_detection_failed"})
    if not counts:
        return Outcome("allow", text)
    meta = {"types": sorted(counts), "counts": counts}
    found = ", ".join(sorted(counts))
    if policy.action == "deny":
        return Outcome("deny", text, f"text contains personal data ({found})", meta)
    return Outcome("redact", redacted, f"redacted personal data ({found})", meta)


# ------------------------------------------------------------------ output_schema
_FENCE = re.compile(r"^```(?:json)?\s*(.*?)\s*```$", re.DOTALL)
_THINK = re.compile(r"<think>.*?</think>", re.DOTALL)


def normalize_label(text: str, labels: list[str]) -> str | None:
    """The declared spelling of the label `text` names, comparing case-insensitively after trimming whitespace and
    trailing punctuation, or None when it names none."""
    candidate = _THINK.sub("", text).strip().strip("`'\"").strip().rstrip(".!").strip()
    for label in labels:
        if candidate.casefold() == label.strip().casefold():
            return label
    return None


def _output_schema(policy: OutputSchemaPolicy, text: str, target: SchemaTarget, *, retry_allowed: bool) -> Outcome:
    labels = policy.config.labels if policy.config.labels is not None else (list(target.labels) if target.labels else None)
    schema = policy.config.json_schema if policy.config.json_schema is not None else target.json_schema
    if labels:
        label = normalize_label(text, labels)
        if label is not None:
            return Outcome("allow", label, meta={"normalized": label != text})
        reason = f"output is not one of the labels {labels}"
        prompt = policy.config.retry_prompt or (
            "Your previous answer was not valid. Answer with exactly one of these labels and nothing else: "
            + ", ".join(labels)
        )
    else:
        body = _THINK.sub("", text).strip()
        m = _FENCE.match(body)
        if m:
            body = m.group(1)
        try:
            value = json.loads(body)
            errors = sorted(Draft202012Validator(schema or {}).iter_errors(value), key=lambda e: list(e.path))
        except (json.JSONDecodeError, ValueError):
            errors = None
        if errors == []:
            return Outcome("allow", json.dumps(value, ensure_ascii=False) if m else body)
        reason = "output is not valid JSON" if errors is None else f"output does not match the schema: {errors[0].message}"
        prompt = policy.config.retry_prompt or (
            "Your previous answer was not valid. Answer with only a JSON value matching this schema, and nothing "
            "else:\n" + json.dumps(schema)
        )
    if policy.config.on_fail == "retry_once" and retry_allowed:
        return Outcome("retry", text, reason, retry_prompt=prompt)
    return Outcome("deny", text, reason)


# ------------------------------------------------------------------ dispatch
def evaluate(policy: Policy, hook: str, text: str, target: SchemaTarget, *, retry_allowed: bool = False) -> Outcome:
    if isinstance(policy, InputLengthPolicy):
        return _input_length(policy, text)
    if isinstance(policy, PatternGuardPolicy):
        return _pattern_guard(policy, text)
    if isinstance(policy, PiiPolicy):
        return _pii(policy, text)
    if isinstance(policy, OutputSchemaPolicy):
        return _output_schema(policy, text, target, retry_allowed=retry_allowed)
    raise TypeError(f"unknown policy type {type(policy).__name__}")  # pragma: no cover - closed union
