"""Spec builders shared by the harness tests."""

from __future__ import annotations

import copy
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]
REFERENCE_DIR = ROOT / "harness" / "reference"


def reference(name: str) -> dict:
    return yaml.safe_load((REFERENCE_DIR / f"{name}.yaml").read_text())


def chatbot(name: str = "support-bot", **over) -> dict:
    spec = {
        "apiVersion": "harness/v1",
        "kind": "AgentSpec",
        "name": name,
        "profile": "chatbot",
        "models": {"default": "qwen3:8b"},
        "instructions": {"system_prompt": "You are a helpful, concise assistant."},
        "driver": {"type": "single_shot", "model": "default"},
    }
    spec.update(over)
    return spec


def pipeline(name: str = "my-reasoner", steps: list | None = None, **over) -> dict:
    steps = steps or [
        {"id": "plan", "type": "llm", "model": "reasoning", "prompt": "Plan: {input}"},
        {"id": "solve", "type": "llm", "model": "generation", "prompt": "{input}\n{steps.plan.output}"},
    ]
    models = {}
    for s in steps:
        if s["type"] == "llm":
            models[s["model"]] = "qwen3:8b"
    spec = {
        "apiVersion": "harness/v1",
        "kind": "AgentSpec",
        "name": name,
        "profile": "reasoning",
        "models": models,
        "driver": {"type": "pipeline", "steps": steps},
    }
    spec.update(over)
    return spec


def classification(name: str = "ticket-classifier", **over) -> dict:
    spec = {
        "apiVersion": "harness/v1",
        "kind": "AgentSpec",
        "name": name,
        "profile": "classification",
        "models": {"default": "qwen3:8b"},
        "instructions": {"system_prompt": "Classify the ticket. Answer with one label only."},
        "driver": {"type": "single_shot", "model": "default"},
        "output": {"labels": ["billing", "technical", "other"]},
        "policies": [
            {"id": "labels", "type": "output_schema", "hooks": ["post_model"], "config": {"on_fail": "retry_once"}}
        ],
    }
    spec.update(over)
    return spec


def with_(spec: dict, path: str, value) -> dict:
    """A copy of `spec` with the dotted `path` set to `value`."""
    out = copy.deepcopy(spec)
    node = out
    keys = path.split(".")
    for k in keys[:-1]:
        node = node[int(k)] if isinstance(node, list) else node.setdefault(k, {})
    last = keys[-1]
    if isinstance(node, list):
        node[int(last)] = value
    else:
        node[last] = value
    return out


# ------------------------------------------------------------------ add-tiered-model-routing
TIERS_3 = {"low": "qwen2.5:7b", "medium": "qwen3:8b", "high": "gemma4:e4b"}


def tiered_slot(tiers: dict | None = None, default: str = "medium", thresholds: list | None = None) -> dict:
    return {"tiers": dict(tiers or TIERS_3), "default": default, "thresholds": list(thresholds or [0.35, 0.75])}


def tiered_chatbot(name: str = "tiered-bot", **over) -> dict:
    return chatbot(name, models={"default": tiered_slot()}, **over)


def tiered_pipeline(name: str = "tiered-reasoner", **over) -> dict:
    steps = [
        {"id": "classify", "type": "llm", "model": "classification", "prompt": "Classify: {input}"},
        {"id": "solve", "type": "llm", "model": "reasoning", "prompt": "{input}\n{steps.classify.output}"},
    ]
    spec = pipeline(name, steps=steps, **over)
    spec["models"] = {"classification": "qwen2.5:0.5b", "reasoning": tiered_slot()}
    return spec


# ------------------------------------------------------------------ add-harness-task-catalog
def catalog_router(name: str = "catalog-router", *, targets: list[str] | None = None, kind_map: dict | None = None,
                   classifier: str = "@classifier_model/classifier_model", shadow: str | None = None) -> dict:
    """A router on catalog rules (no connectors, no routing instructions needed)."""
    spec = reference("router")
    spec["name"] = name
    spec["connectors"] = []
    spec["models"] = {"routing": "qwen3:8b", "classification": classifier}
    driver = spec["driver"]
    driver.pop("routing", None)
    driver["rules"] = {"catalog": "tasks"}
    driver["handoff_kinds"] = []
    driver["handoff_targets"] = list(targets if targets is not None else ["chat-target", "reasoning-target"])
    driver["kind_map"] = dict(kind_map if kind_map is not None else
                              {"qa": "chatbot", "generation": "chatbot", "classification": "chatbot"})
    if shadow is not None:
        spec["models"]["shadow"] = shadow
        driver["shadow_classifier"] = "shadow"
    return spec
