"""Evaluation of Minecraft ``rules`` blocks (libraries and arguments)."""

from __future__ import annotations

import re


class RuleContext:
    """Describes the machine the rules are evaluated against."""

    def __init__(
        self,
        os_name: str,
        arch: str,
        os_version: str,
        *,
        features: dict[str, bool] | None = None,
    ) -> None:
        self.os_name = os_name
        self.arch = arch
        self.os_version = os_version
        self.features = features or {}

    def as_dict(self) -> dict:
        return {
            "os_name": self.os_name,
            "arch": self.arch,
            "os_version": self.os_version,
            "features": dict(self.features),
        }


def _match_os(rule_os: dict, ctx: RuleContext) -> bool:
    name = rule_os.get("name")
    if name is not None and name != ctx.os_name:
        return False

    arch = rule_os.get("arch")
    if arch is not None:
        wanted = "x86_64" if arch in ("x86_64", "amd64") else arch
        current = "x86_64" if ctx.arch in ("x86_64", "amd64") else ctx.arch
        if wanted != current:
            return False

    version = rule_os.get("version")
    if version is not None:
        try:
            if not re.search(version, ctx.os_version):
                return False
        except re.error:
            return False
    return True


def _match_features(features: dict, ctx: RuleContext) -> bool:
    for key, expected in features.items():
        if bool(ctx.features.get(key, False)) != bool(expected):
            return False
    return True


def rule_allowed(rules: list | None, ctx: RuleContext) -> bool:
    """Return True when the last applicable rule is an ``allow``."""
    if not rules:
        return True

    allowed = False
    for rule in rules:
        action = rule.get("action", "allow")
        matches = True
        if "os" in rule and not _match_os(rule["os"], ctx):
            matches = False
        if matches and "features" in rule and not _match_features(rule["features"], ctx):
            matches = False
        if matches:
            allowed = action == "allow"
    return allowed
