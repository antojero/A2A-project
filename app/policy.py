"""Layers 1+2: authentication (API key -> CallerContext) and the policy engine."""
from __future__ import annotations

import hmac
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from .keys import hash_key

class _StrictLoader(yaml.SafeLoader):
    """Refuses duplicate keys: plain YAML keeps the last one silently, which could change a permission."""


def _no_dupes(loader, node, deep=False):
    keys = [loader.construct_object(k, deep=deep) for k, _ in node.value]
    dupes = {k for k in keys if keys.count(k) > 1}
    if dupes:
        raise ValueError(f"permissions.yaml: duplicate key(s) {sorted(map(str, dupes))} near line {node.start_mark.line + 1}")
    return loader.construct_mapping(node, deep)


_StrictLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _no_dupes)

POLICY_PATH = Path(os.getenv("POLICY_PATH", Path(__file__).parent.parent / "permissions.yaml"))


@dataclass(frozen=True)
class CallerContext:
    agent_id: str
    org: str
    bound: dict = field(default_factory=dict)   # identity-bound values (customer_id, ...)
    tools: dict = field(default_factory=dict)   # tool -> rule


def _methods(caller: dict) -> list[str]:
    """How a caller may log in. Default: OAuth only (API keys are the legacy fallback)."""
    return list(caller.get("auth", ["oauth"]))


class Policy:
    def __init__(self, path: Path = POLICY_PATH):
        raw = re.sub(r"\$\{(\w+)\}", lambda m: os.getenv(m.group(1), ""), path.read_text())
        data = yaml.load(raw, Loader=_StrictLoader)
        self.callers: dict = data["callers"]
        self.egress_block: dict = data.get("egress_block", {})

    def authenticate(self, api_key: str | None) -> CallerContext | None:
        if not api_key:
            return None
        h = hash_key(api_key)
        match = None
        for agent_id, c in self.callers.items():
            expected = c.get("api_key_sha256") or ""
            # constant-time compare; empty hash never matches
            if expected and hmac.compare_digest(expected, h) and "api_key" in _methods(c):
                match = (agent_id, c)
        if not match:
            return None
        agent_id, c = match
        return CallerContext(agent_id, c["org"], dict(c.get("bound", {})), dict(c.get("tools", {})))

    def authenticate_oauth(self, client_id: str) -> CallerContext | None:
        """A verified OAuth token's client id (azp) -> the caller of the same name, if it allows OAuth."""
        c = self.callers.get(client_id)
        if not c or "oauth" not in _methods(c):
            return None
        return CallerContext(client_id, c["org"], dict(c.get("bound", {})), dict(c.get("tools", {})))

    def authenticate_by_id(self, agent_id: str) -> CallerContext | None:
        """Internal use (approvals): rebuild context from current policy."""
        c = self.callers.get(agent_id)
        if not c:
            return None
        return CallerContext(agent_id, c["org"], dict(c.get("bound", {})), dict(c.get("tools", {})))

    def rule(self, caller: CallerContext, tool: str) -> dict | None:
        """Re-read from policy, not from the caller object, so a stale/forged
        context can't widen access."""
        c = self.callers.get(caller.agent_id)
        if not c:
            return None
        rule = c.get("tools", {}).get(tool)
        return None if rule is None else dict(rule)

    def blocked_fields(self, caller: CallerContext) -> set[str]:
        return set(self.egress_block.get(caller.org, []))
