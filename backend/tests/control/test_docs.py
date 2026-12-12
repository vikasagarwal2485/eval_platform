"""add-shared-control-plane task 8.1: the documentation's commands, YAML and settings match the code."""

from __future__ import annotations

import re
import shlex
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "agents"))

import chatbot  # noqa: E402
import classifier_router_agent  # noqa: E402
import reasoning_agent  # noqa: E402

MODULES = {"chatbot": chatbot, "reasoning_agent": reasoning_agent, "classifier_router_agent": classifier_router_agent}
DOCS = [ROOT / "README.md", ROOT / "agents" / "README.md", ROOT / "gateway" / "README.md", ROOT / "harness" / "README.md"]


def _commands(path: Path) -> list[tuple[dict, str, list[str]]]:
    """Every `python -m <agent>` command in the file's bash blocks: (inline env, module, args)."""
    out = []
    for block in re.findall(r"```bash\n(.*?)```", path.read_text(), re.DOTALL):
        joined = re.sub(r"\\\n\s*", " ", block)
        for line in joined.splitlines():
            line = line.split(" #", 1)[0].strip()
            m = re.search(r"python -m (?:agents\.)?(chatbot|reasoning_agent|classifier_router_agent)\b(.*)", line)
            if not m or "..." in line:
                continue
            env = dict(re.findall(r"(?:^|\s)([A-Z_]+)=(\S+)", line[: m.start()]))
            args = []
            for token in shlex.split(m.group(2)):
                if token in ("|", "&&", ";") or token.startswith(("2>", ">")):
                    break  # the rest is shell plumbing, not the agent's arguments
                args.append(token)
            out.append((env, m.group(1), args))
    return out


ALL = [(p.name, *c) for p in DOCS for c in _commands(p)]


def test_the_docs_have_commands_for_every_reference_agent():
    assert {module for _, _, module, _ in ALL} == set(MODULES)


@pytest.mark.parametrize("doc, env, module, args", ALL, ids=[f"{d}:{m}:{i}" for i, (d, _, m, _) in enumerate(ALL)])
def test_every_documented_agent_command_parses(monkeypatch, doc, env, module, args):
    for k in ("EVAL_AGENT_TOKEN", "EVAL_GATEWAY_KEY"):
        monkeypatch.delenv(k, raising=False)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    parsed = MODULES[module].build_arg_parser().parse_args(args)
    assert parsed.platform_url
    assert parsed.token, f"{doc}: a {module} example gives no ingest token"
    if module != "classifier_router_agent":  # the router makes no model call of its own: it has no gateway key
        assert parsed.gateway_key, f"{doc}: a {module} example gives no gateway key"
    for flag in ("--ollama-url", "--model", "--chatbot-agent-ollama-url", "--routing", "--routing-model-group",
                 "--classifier-url"):
        assert flag not in args, f"{doc}: {flag} no longer exists"


def test_the_gateway_registers_the_control_guard():
    config = yaml.safe_load((ROOT / "gateway" / "config.yaml").read_text())
    assert config["litellm_settings"]["callbacks"] == "control_guard.proxy_handler_instance"
    guard = (ROOT / "gateway" / "control_guard.py").read_text()
    assert "proxy_handler_instance = ControlGuard()" in guard


def test_the_documented_control_settings_exist():
    readme = (ROOT / "README.md").read_text() + (ROOT / "gateway" / "README.md").read_text()
    guard = (ROOT / "gateway" / "control_guard.py").read_text()
    config = (ROOT / "backend" / "app" / "config.py").read_text()
    for var in ("EVAL_CONTROL_URL", "EVAL_CONTROL_TOKEN", "EVAL_CONTROL_TIMEOUT_S", "EVAL_CONTROL_FAIL_MODE"):
        assert var in readme and var in guard
    for var in ("EVAL_CONTROL_TOKEN", "EVAL_CONTROL_UNMANAGED_KEYS"):
        assert var in readme and var in config


def test_the_harness_readmes_baseline_example_is_valid():
    from app.harness.org_policy import OrgBaseline

    text = (ROOT / "harness" / "README.md").read_text()
    section = text.split("## One control plane for hosted and external agents", 1)[1].split("\n## ", 1)[0]
    [block] = re.findall(r"```yaml\n(.*?)```", section, re.DOTALL)
    baseline = OrgBaseline.model_validate(yaml.safe_load(block))
    assert baseline.min_external_enforcement == "enforce" and baseline.require_catalog_routing is False


def test_the_documented_pii_entity_settings_exist():
    """add-pii-entity-detection task 5.1."""
    readme = (ROOT / "harness" / "README.md").read_text()
    code = (ROOT / "backend" / "app" / "harness" / "policies" / "entities.py").read_text()
    for var in ("EVAL_PII_NER_MODEL", "EVAL_PII_NER_MAX_CHARS", "EVAL_PII_PERSON_IGNORE"):
        assert var in readme and var in code
    for name in ("[REDACTED_PERSON]", "pii_detector_unavailable", "pii_detection_failed",
                 "harness.data_classification.pii_types"):
        assert name in readme
    assert "x-eval-data-classification-pii-types" in (ROOT / "gateway" / "README.md").read_text()


def test_the_live_evaluation_gateway_docs_match_the_code():
    """route-live-evaluation-through-gateway task 3.1."""
    readme = (ROOT / "README.md").read_text()
    gateway = (ROOT / "gateway" / "README.md").read_text()
    from app.core import gateway_sync as gs
    from app.core.eval_worker import GATEWAY_NOT_CONFIGURED

    for text in (readme, gateway):
        assert gs.EVALUATOR_KEY_ALIAS in text and "/api/control/v1/admin/rotate-evaluator-key" in text
    assert GATEWAY_NOT_CONFIGURED in readme and gs.EVALUATOR_GROUP_PREFIX in readme
    for var in ("EVAL_GATEWAY_URL", "EVAL_GATEWAY_ADMIN_KEY", "EVAL_SECRET_KEY"):
        assert var in readme
