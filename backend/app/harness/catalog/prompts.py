"""Prompts and tool schemas generated from a task catalog (design.md D6).

Deterministic: the same catalog yields byte-identical instructions and schemas, so a catalog version fully determines
what every chat-model classifier and routing call is offered; `prompt_hash` records it. Enum-constrained fields mean
a model (or text it was given) can at worst pick a wrong *declared* value, never invent an intent, domain or route.
"""

from __future__ import annotations

import json

from app.harness.catalog.model import TaskCatalog
from app.harness.hashing import content_hash

CLASSIFY_TOOL = "classify_request"
ROUTE_TOOL = "route_request"
NO_DOMAIN = "none"
DIMENSIONS = ("intent", "domain", "difficulty")


def _domain_enum(cat: TaskCatalog) -> list[str]:
    return sorted(cat.all_domains()) + [NO_DOMAIN]


def _properties(cat: TaskCatalog, fields: list[str]) -> dict:
    props: dict = {}
    if "intent" in fields:
        props["intent"] = {"type": "string", "enum": list(cat.intents),
                           "description": "What is being asked - exactly one intent id."}
    if "domain" in fields:
        props["domain"] = {"type": "string", "enum": _domain_enum(cat),
                           "description": f"The subject, from the chosen intent's domains; '{NO_DOMAIN}' if none fits."}
    if "difficulty" in fields:
        props["difficulty"] = {"type": "number", "minimum": 0, "maximum": 1,
                               "description": "How hard the request is to answer well, from 0 to 1."}
    return props


def _classify_fields(cat: TaskCatalog) -> list[str]:
    fields = ["intent", "domain"] if cat.all_domains() else ["intent"]
    if "llm" in cat.difficulty.estimate:  # design.md D15: no model is asked for difficulty unless the order says so
        fields.append("difficulty")
    return fields


def _confidence(fields: list[str], cat: TaskCatalog) -> tuple[dict, bool]:
    """The `confidence` property, and whether it is required (a minimum for LLM difficulty estimates is declared and
    difficulty is asked for)."""
    required = "difficulty" in fields and cat.difficulty.llm_min_confidence is not None
    prop = {
        "type": "object",
        "properties": {f: {"type": "number", "minimum": 0, "maximum": 1} for f in fields},
        "description": "Your confidence in each answer, 0 to 1.",
    }
    if required:
        prop["required"] = ["difficulty"]
    return prop, required


def classify_tool(cat: TaskCatalog) -> dict:
    """The chat-model classifier's forced tool: every dimension at once (design.md D5 step 1)."""
    fields = _classify_fields(cat)
    props = _properties(cat, fields)
    if cat.guards:
        props["guards"] = {
            "type": "object",
            "properties": {g.id: {"type": "boolean", "description": g.description} for g in cat.guards},
            "required": [g.id for g in cat.guards],
            "description": "For each guard, whether the request is caught by it.",
        }
    props["confidence"], confidence_required = _confidence(fields, cat)
    required = [*fields, *(["guards"] if cat.guards else []), *(["confidence"] if confidence_required else [])]
    return {"type": "function", "function": {
        "name": CLASSIFY_TOOL,
        "description": "Classify a request against the platform's task catalog.",
        "parameters": {"type": "object", "properties": props, "required": required},
    }}


def route_tool(cat: TaskCatalog, missing: list[str]) -> dict:
    """The routing call's forced tool, limited to the dimensions still missing (design.md D5 step 2)."""
    fields = [f for f in DIMENSIONS if f in missing]
    props = _properties(cat, fields)
    props["confidence"], confidence_required = _confidence(fields, cat)
    return {"type": "function", "function": {
        "name": ROUTE_TOOL,
        "description": "Complete the classification of a request against the platform's task catalog.",
        "parameters": {"type": "object", "properties": props,
                       "required": [*fields, *(["confidence"] if confidence_required else [])]},
    }}


def _catalog_text(cat: TaskCatalog, fields: list[str], *, guards: bool, floor: bool = True) -> str:
    lines: list[str] = []
    if guards and cat.guards:
        lines.append("Guards (true only when the request clearly matches):")
        lines += [f"- {g.id}: {g.description}" for g in cat.guards]
        lines.append("")
    if "intent" in fields or "domain" in fields:
        lines.append("Intents:")
        for iid, intent in cat.intents.items():
            line = f"- {iid}: {intent.description}"
            if intent.examples:
                line += " Examples: " + "; ".join(json.dumps(e) for e in intent.examples) + "."
            if intent.domains and "domain" in fields:
                line += f" Domains: {', '.join(intent.domains)}."
            lines.append(line)
        lines.append("")
    if "difficulty" in fields:
        bands = ", ".join(f"{b.id} [{b.from_:g}-{b.to:g})" for b in cat.bands_sorted())
        lines.append(f"Difficulty: a number from 0 (a greeting or one-fact lookup) to 1 (a long multi-step proof, plan "
                     f"or analysis). Bands: {bands}.")
    lines.append("")
    line = "Confidence: give your confidence (0 to 1) in each answer in `confidence`."
    if floor and "difficulty" in fields and cat.difficulty.llm_min_confidence is not None:
        line += (f" A difficulty with a confidence below {cat.difficulty.llm_min_confidence:g}, or none, is not used - "
                 "say how sure you really are.")
    lines.append(line)
    return "\n".join(lines).rstrip()


def classifier_instructions(cat: TaskCatalog) -> str:
    fields = _classify_fields(cat)
    return (
        f"You classify requests for an AI agent platform. Call the {CLASSIFY_TOOL} tool exactly once with your "
        "classification. Use only the values listed. Do not answer, solve or comment on the request itself.\n\n"
        + _catalog_text(cat, fields, guards=True)
    )


# add-classifier-improvement-loop (design.md D3): the improvement loop's labeller - the router's evaluator, asked after
# the turn through the gateway - answers with a JSON object the gateway constrains to this schema. It always gives a
# difficulty and a confidence per answer; it is never asked about guards and never routes, so no confidence floor.
LABELLER_RETRY_PROMPT = ("Your answer was not one JSON object with the fields asked for. Answer again with only that "
                         "JSON object.")


def labeller_fields(cat: TaskCatalog) -> list[str]:
    return (["intent", "domain"] if cat.all_domains() else ["intent"]) + ["difficulty"]


def labeller_schema(cat: TaskCatalog) -> dict:
    fields = labeller_fields(cat)
    props = _properties(cat, fields)
    props["confidence"] = {"type": "object", "required": fields,
                           "properties": {f: {"type": "number", "minimum": 0, "maximum": 1} for f in fields}}
    return {"type": "object", "properties": props, "required": [*fields, "confidence"]}


def labeller_instructions(cat: TaskCatalog) -> str:
    fields = labeller_fields(cat)
    names = ", ".join(f"`{f}`" for f in fields)
    return (
        f"You label requests for an AI agent platform. Answer with one JSON object: {names}, and `confidence` with "
        "your confidence in each. Use only the values listed. Do not answer, solve or comment on the request itself."
        "\n\n" + _catalog_text(cat, fields, guards=False, floor=False)
    )


def routing_instructions(cat: TaskCatalog, missing: list[str], extra: str | None = None) -> str:
    fields = [f for f in DIMENSIONS if f in missing]
    text = (
        f"You are a routing assistant for an AI agent platform. Call the {ROUTE_TOOL} tool exactly once to complete the "
        "classification of the request below. Use only the values listed. Do not answer, solve or comment on the "
        "request itself.\n\n" + _catalog_text(cat, fields, guards=False)
    )
    if extra and extra.strip():
        text += f"\n\nAdditional instructions:\n{extra.strip()}"
    return text


DEFAULT_RETRY_PROMPT = (
    "You did not call the {tool} tool. Do not reply with text. Call {tool} now with the values for the request above."
)


def prompt_hash(cat: TaskCatalog) -> str:
    return content_hash({
        "classifier": classifier_instructions(cat), "classify_tool": classify_tool(cat),
        "routing": routing_instructions(cat, list(DIMENSIONS)), "route_tool": route_tool(cat, list(DIMENSIONS)),
    })
