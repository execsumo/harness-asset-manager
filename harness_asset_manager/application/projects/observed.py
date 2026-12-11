from __future__ import annotations

import hashlib
import json
import tomllib
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import PurePosixPath

from harness_asset_manager.application.hooks.mappers import (
    ClaudeCodeHooksMapper,
    CodexHooksMapper,
)
from harness_asset_manager.application.hooks.store import HookSpec
from harness_asset_manager.errors import MutationError
from harness_asset_manager.harness.catalog import ProjectObservedCapability

from .contracts import probe_file

_MAX_CONFIG_BYTES = 1024 * 1024
_HOOK_FIELDS = {
    "command": ("command",),
    "http": ("url",),
    "mcp_tool": ("server", "tool"),
    "prompt": ("prompt",),
    "agent": ("prompt",),
}

# Only documented event names may appear in labels; arbitrary config keys stay private.
_HOOK_EVENTS = frozenset({
    "ConfigChange", "CwdChanged", "Elicitation", "ElicitationResult", "FileChanged", "InstructionsLoaded",
    "Interrupt", "MessageDisplay", "Notification", "PermissionDenied", "PermissionRequest", "PostCompact",
    "PostModelRequest", "PostModelSwitch", "PostToolBatch", "PostToolUse", "PostToolUseFailure", "PreCompact",
    "PreModelRequest", "PreModelSwitch", "PreSkillShellCommand", "PreToolUse", "SessionEnd", "SessionStart",
    "Setup", "Stop", "StopFailure", "SubagentStart", "SubagentStop", "TaskCompleted", "TaskCreated",
    "TeammateIdle", "UserPromptExpansion", "UserPromptSubmit", "WorktreeCreate", "WorktreeRemove",
})


@dataclass(frozen=True)
class ObservedIdentity:
    id: str
    name: str


@dataclass(frozen=True)
class Observation:
    items: tuple[ObservedIdentity, ...] = ()
    issue: str | None = None


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key")
        result[key] = value
    return result


def _invalid_constant(_value: str) -> None:
    raise ValueError("Non-JSON constant")


def read_observed_config(
    root_fd: int, target: ProjectObservedCapability, specs: tuple[HookSpec, ...] = (),
) -> Observation:
    """Read one fixed target, returning identities and a config-value-free diagnostic."""
    path = PurePosixPath(target.relative_path)
    try:
        probe = probe_file(root_fd, path, max_bytes=_MAX_CONFIG_BYTES)
    except MutationError as error:
        return Observation(issue=str(error))  # probe_file uses fixed messages only.
    if probe is None:
        return Observation()
    try:
        text = probe.content.decode("utf-8")
        document: object = tomllib.loads(text) if path.suffix == ".toml" else json.loads(
            text, object_pairs_hook=_unique_object, parse_constant=_invalid_constant,
        )
        if not isinstance(document, dict) or not isinstance(section := document.get(target.config_key, {}), dict):
            raise ValueError
        if target.family == "mcp":
            names = tuple(sorted(name for name, entry in section.items() if name.isprintable() and isinstance(entry, dict)))
            return Observation(
                tuple(ObservedIdentity(name, name) for name in names),
                "Some MCP declarations have an invalid shape." if len(names) != len(section) else None,
            )
        return _observe_hooks(section, target, specs)
    except (ValueError, RecursionError):
        return Observation(issue="Project configuration has an invalid format.")


def _observe_hooks(
    section: dict[str, object], target: ProjectObservedCapability, specs: tuple[HookSpec, ...],
) -> Observation:
    mapper = ClaudeCodeHooksMapper() if target.harness == "claude" else CodexHooksMapper()
    items: dict[str, ObservedIdentity] = {}
    counts: Counter[str] = Counter()
    specs_by_command: dict[str, list[HookSpec]] = defaultdict(list)
    for spec in specs:
        specs_by_command[spec.command].append(spec)
    invalid = False
    for event, groups in section.items():
        if not isinstance(groups, list):
            invalid = True
            continue
        for group in groups:
            if not isinstance(group, dict) or not isinstance(handlers := group.get("hooks"), list):
                invalid = True
                continue
            matcher = group.get("matcher")
            if matcher is not None and not isinstance(matcher, str):
                invalid = True
                continue
            for handler in handlers:
                if not isinstance(handler, dict) or not isinstance(kind := handler.get("type"), str):
                    invalid = True
                    continue
                fields = _HOOK_FIELDS.get(kind)
                if fields is None or not all(isinstance(handler.get(key), str) and handler[key] for key in fields):
                    invalid = True
                    continue
                command = handler.get("command")
                candidates = specs_by_command.get(command, ()) if isinstance(command, str) else ()
                canonical = (
                    mapper.observed_identity(event, matcher, handler, candidates)
                    if group.keys() <= {"matcher", "hooks"} else None
                )
                if canonical is not None and canonical.isprintable():
                    items.setdefault(canonical, ObservedIdentity(canonical, canonical))
                    continue
                # User manual IDs hash only the command, which could merge different
                # events, matchers, or handlers. Keep the full native identity instead.
                extras = {key: value for key, value in group.items() if key not in {"matcher", "hooks"}}
                identity = json.dumps((event, matcher, handler, extras), sort_keys=True, default=repr)
                asset_id = "project-hook:" + hashlib.sha256(identity.encode("ascii")).hexdigest()
                if asset_id not in items:
                    label = event if event in _HOOK_EVENTS else "Project hook"
                    counts[label] += 1
                    items[asset_id] = ObservedIdentity(asset_id, f"{label} · {counts[label]}")
    return Observation(tuple(items.values()), "Some hook declarations have an invalid shape." if invalid else None)
