"""The policy engine (spec `agent-harness-policies`, design.md D7).

At each hook point it evaluates the org baseline's policies first, then the agent's, in declared order, threading
each redaction into the text the next policy sees and stopping at the first deny. Every non-allow decision is
recorded - hook, policy id, source, reason, timestamp and what was found - but never the original text.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from typing import Any

from app.harness.policies.builtin import Outcome, SchemaTarget, evaluate
from app.harness.spec import Policy


@dataclass
class Decision:
    hook: str
    policy_id: str
    source: str  # org | agent | budget | runtime
    decision: str  # deny | redact | retry | budget_stop
    reason: str
    ts: str = field(default_factory=lambda: datetime.now(UTC).isoformat())
    meta: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict:
        return asdict(self)


@dataclass
class HookResult:
    text: str
    denied: Decision | None = None
    retry: Decision | None = None
    retry_prompt: str | None = None

    @property
    def allowed(self) -> bool:
        return self.denied is None and self.retry is None


class PolicyDenied(Exception):
    def __init__(self, decision: Decision):
        super().__init__(f"denied by policy '{decision.policy_id}' ({decision.source}) at {decision.hook}: {decision.reason}")
        self.decision = decision


class PolicyEngine:
    def __init__(
        self,
        org_policies: list[Policy],
        agent_policies: list[Policy],
        *,
        target: SchemaTarget | None = None,
    ):
        self._entries: list[tuple[str, Policy]] = [("org", p) for p in org_policies if p.enabled] + [
            ("agent", p) for p in agent_policies if p.enabled
        ]
        self._target = target or SchemaTarget()
        self.decisions: list[Decision] = []
        self.evaluated = 0  # per-turn count of policy evaluations

    def has(self, hook: str) -> bool:
        return any(hook in p.hooks for _, p in self._entries)

    def run(self, hook: str, text: str, *, retry_allowed: bool = False) -> HookResult:
        """Evaluates every policy for `hook` over `text`. A deny stops evaluation and is returned in `denied`;
        an `output_schema` failure that may be retried is returned in `retry` (the caller makes the corrective call
        and runs the hook again with `retry_allowed=False`)."""
        current = text
        for source, policy in self._entries:
            if hook not in policy.hooks:
                continue
            self.evaluated += 1
            outcome: Outcome = evaluate(policy, hook, current, self._target, retry_allowed=retry_allowed)
            if outcome.kind == "allow":
                current = outcome.text
                continue
            decision = Decision(hook, policy.id, source, outcome.kind, outcome.reason, meta=dict(outcome.meta))
            self.decisions.append(decision)
            if outcome.kind == "deny":
                return HookResult(current, denied=decision)
            if outcome.kind == "retry":
                return HookResult(current, retry=decision, retry_prompt=outcome.retry_prompt)
            current = outcome.text  # redact: the next policy sees the redacted text
        return HookResult(current)

    def check(self, hook: str, text: str) -> str:
        """`run` for hooks that can only allow, redact or deny: returns the (possibly redacted) text, or raises
        `PolicyDenied`."""
        result = self.run(hook, text)
        if result.denied is not None:
            raise PolicyDenied(result.denied)
        return result.text

    def check_messages(self, hook: str, messages: list[dict]) -> list[dict]:
        """`pre_model`: every outgoing message's content goes through the hook."""
        if not self.has(hook):
            return messages
        return [{**m, "content": self.check(hook, m.get("content") or "")} for m in messages]

    def check_value(self, hook: str, value: Any) -> Any:
        """`pre_tool` / `post_tool` over structured arguments: every string inside goes through the hook."""
        if not self.has(hook):
            return value
        if isinstance(value, str):
            return self.check(hook, value)
        if isinstance(value, dict):
            return {k: self.check_value(hook, v) for k, v in value.items()}
        if isinstance(value, list):
            return [self.check_value(hook, v) for v in value]
        return value

    def record(self, decision: Decision) -> None:
        self.decisions.append(decision)
