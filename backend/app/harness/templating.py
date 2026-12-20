"""The restricted prompt-template language for pipeline steps (design.md, "Example" - template rendering).

Exactly three kinds of variable exist - `{input}`, `{steps.<id>.output}` and `{history}` (the conversation so far,
add-human-handoff-ledger; `llm` prompts only, the validator enforces it) - and literal braces are written `{{` and
`}}`. There is no attribute, index or format-spec access of any kind: this is a small hand-written scanner, never
`str.format`, so a template such as `{input.__class__}` is an error at validation time instead of an object walk
at run time.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

_STEP_VAR = re.compile(r"^steps\.([A-Za-z_][A-Za-z0-9_-]{0,63})\.output$")


HISTORY = "history"


class TemplateError(ValueError):
    pass


@dataclass(frozen=True)
class Var:
    """One variable reference: `{input}`, `{history}` or a step's output."""

    raw: str
    step: str | None  # None for {input} and {history}

    @property
    def is_history(self) -> bool:
        return self.raw == HISTORY


def _parse(template: str) -> list[str | Var]:
    """Splits `template` into literal text and variable references, or raises `TemplateError`."""
    parts: list[str | Var] = []
    buf: list[str] = []
    i, n = 0, len(template)
    while i < n:
        ch = template[i]
        if ch == "{":
            if i + 1 < n and template[i + 1] == "{":
                buf.append("{")
                i += 2
                continue
            end = template.find("}", i + 1)
            if end == -1:
                raise TemplateError("unclosed '{' in template (write '{{' for a literal brace)")
            raw = template[i + 1 : end]
            if "{" in raw:
                raise TemplateError(f"nested '{{' in template variable {raw!r}")
            if raw in ("input", HISTORY):
                var = Var(raw, None)
            else:
                m = _STEP_VAR.match(raw)
                if m is None:
                    raise TemplateError(
                        f"unknown template variable {{{raw}}}: only {{input}}, {{history}} and "
                        "{steps.<id>.output} are allowed"
                    )
                var = Var(raw, m.group(1))
            if buf:
                parts.append("".join(buf))
                buf = []
            parts.append(var)
            i = end + 1
            continue
        if ch == "}":
            if i + 1 < n and template[i + 1] == "}":
                buf.append("}")
                i += 2
                continue
            raise TemplateError("single '}' in template (write '}}' for a literal brace)")
        buf.append(ch)
        i += 1
    if buf:
        parts.append("".join(buf))
    return parts


def variables(template: str) -> list[Var]:
    """The variables `template` references, in order. Raises `TemplateError` for a malformed template."""
    return [p for p in _parse(template) if isinstance(p, Var)]


def history_text(history: list[dict]) -> str:
    """The conversation as `{history}` renders it: one line per message - `Customer: ...`, `Agent: ...`, or a
    person's reply as stored (`[Reply from <destination>] ...`)."""
    lines = []
    for m in history:
        content = m.get("content") or ""
        if m.get("role") == "user":
            lines.append(f"Customer: {content}")
        elif content.startswith("[Reply from "):
            lines.append(content)
        else:
            lines.append(f"Agent: {content}")
    return "\n".join(lines)


def uses_history(template: str) -> bool:
    try:
        return any(v.is_history for v in variables(template))
    except TemplateError:
        return False


def render(template: str, *, input: str, steps: dict[str, str], history: str = "") -> str:
    """Renders `template`. `steps` maps a step id to its output; referencing a step not in it is an error (the
    validator guarantees this never happens for a stored spec). `history` is the rendered conversation."""
    out: list[str] = []
    for part in _parse(template):
        if isinstance(part, str):
            out.append(part)
        elif part.is_history:
            out.append(history)
        elif part.step is None:
            out.append(input)
        else:
            if part.step not in steps:
                raise TemplateError(f"template references step {part.step!r}, which has not run")
            out.append(steps[part.step])
    return "".join(out)


def template_strings(value) -> list[str]:
    """Every string inside a (possibly nested) tool-step `arguments` value - each one is a template."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [s for v in value.values() for s in template_strings(v)]
    if isinstance(value, list):
        return [s for v in value for s in template_strings(v)]
    return []


def render_value(value, *, input: str, steps: dict[str, str]):
    """Renders every string inside a tool step's `arguments`, preserving its structure."""
    if isinstance(value, str):
        return render(value, input=input, steps=steps)
    if isinstance(value, dict):
        return {k: render_value(v, input=input, steps=steps) for k, v in value.items()}
    if isinstance(value, list):
        return [render_value(v, input=input, steps=steps) for v in value]
    return value
