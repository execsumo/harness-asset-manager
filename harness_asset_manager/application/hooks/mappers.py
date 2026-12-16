from __future__ import annotations

import hashlib
from typing import Callable, Iterable, Mapping, Protocol

from harness_asset_manager.errors import MutationError

from .store import HookSpec


class RawHookEntry:
    def __init__(self, id: str, event: str, match: str | None, payload: dict[str, object]):
        self.id = id
        self.event = event
        self.match = match
        self.payload = payload


def _manual_hook_id(command: str) -> str:
    return f"manual:{hashlib.sha256(command.encode('utf-8')).hexdigest()[:16]}"


def _remove_item(items: list[object], item: object) -> None:
    # By identity: a user copy can compare equal to the managed entry.
    for index, candidate in enumerate(items):
        if candidate is item:
            del items[index]
            return


def _ambiguous_hook(id: str, locations: list[str]) -> MutationError:
    return MutationError(
        f"Hook '{id}' matches {len(locations)} entries ({', '.join(locations)}), so the one "
        "Harness Asset Manager wrote cannot be identified. Remove the extra copies by hand, "
        "then retry.",
        status=409,
    )


def _upsert_hook(
    hook_list: list[object],
    payload: dict[str, object],
    *,
    id: str,
    location: str,
    matches: Callable[[object], bool],
) -> None:
    """Write the managed hook into ``hook_list`` and nowhere else.

    The one occurrence that ``matches`` is replaced in place, so a re-enable repairs
    drift; with none it is appended. Entries under other events are never looked at:
    the same command there is a separate user hook.
    """
    found = [index for index, hook in enumerate(hook_list) if matches(hook)]
    if len(found) > 1:
        raise _ambiguous_hook(id, [f"{location}[{index}]" for index in found])
    if found:
        hook_list[found[0]] = payload
    else:
        hook_list.append(payload)


def _single_target(id: str, targets: list[tuple[str, ...]]) -> tuple[str, ...] | None:
    """The one occurrence to remove, ``None`` when there is none, 409 when several match."""
    if not targets:
        return None
    if len(targets) > 1:
        raise _ambiguous_hook(id, [target[0] for target in targets])
    return targets[0]


class HookMapper(Protocol):
    """Translates between HookSpec and a single harness's hook configuration shape."""

    def read_entries(self, document: dict[str, object], specs: Iterable[HookSpec] = ()) -> list[RawHookEntry]: ...

    def enable_hook(self, document: dict[str, object], spec: HookSpec) -> None: ...

    def disable_hook(
        self,
        document: dict[str, object],
        id: str,
        spec: HookSpec | None = None,
    ) -> bool:
        """Remove the one occurrence of ``id`` that the app wrote or adopted.

        ``spec`` is the managed record and locates the occurrence (event, matcher
        group, command). Returns whether anything changed; raises a 409
        ``MutationError`` when the occurrence cannot be told apart from look-alikes.
        """
        ...

    def spec_to_dict(self, spec: HookSpec) -> dict[str, object]: ...

    def dict_to_spec(
        self,
        event: str,
        match: str | None,
        raw: Mapping[str, object],
    ) -> HookSpec: ...

    def representable(self, spec: HookSpec) -> tuple[bool, str | None, str | None]: ...


_CLAUDE_EVENTS = {
    "PreToolUse": "pre_tool_use",
    "PostToolUse": "post_tool_use",
    "UserPromptSubmit": "user_prompt_submit",
    "SessionStart": "session_start",
    "Stop": "stop",
    "PreCompact": "pre_compact",
}

_CLAUDE_MATCHERS = {
    "Bash": "shell",
    "Read": "file_read",
    "Edit|Write": "file_write",
    "Edit": "file_write",
    "Write": "file_write",
    "mcp__.*": "mcp",
    "WebFetch": "web",
    "*": "any",
}


_CLAUDE_WRITE_MATCHERS = {
    "shell": "Bash",
    "file_read": "Read",
    "file_write": "Edit|Write",
    "mcp": "mcp__.*",
    "web": "WebFetch",
    "any": "*",
}
_CLAUDE_WRITE_EVENTS = {event: native for native, event in _CLAUDE_EVENTS.items()}


class ClaudeCodeHooksMapper:
    """Mapper for Claude Code hooks under ~/.claude/settings.json."""

    def representable(self, spec: HookSpec) -> tuple[bool, str | None, str | None]:
        supported_events = {"pre_tool_use", "post_tool_use", "user_prompt_submit", "session_start", "stop", "pre_compact"}
        if spec.event not in supported_events:
            return False, f"Event '{spec.event}' is not supported by Claude Code", None
        if spec.event in ("pre_tool_use", "post_tool_use"):
            supported_categories = {"any", "shell", "file_read", "file_write", "mcp", "web"}
            cat = spec.match or "any"
            if cat not in supported_categories:
                return False, f"Tool category '{cat}' is not supported by Claude Code", None
        return True, None, None

    def spec_to_dict(self, spec: HookSpec) -> dict[str, object]:
        payload: dict[str, object] = {
            "type": "command",
            "command": spec.command,
            "id": spec.id,
        }
        if spec.timeout is not None:
            payload["timeout"] = spec.timeout
        return payload

    def dict_to_spec(
        self,
        event: str,
        match: str | None,
        raw: Mapping[str, object],
    ) -> HookSpec:
        command = raw.get("command")
        if not isinstance(command, str):
            raise MutationError("Hook command must be a string", status=400)
        
        timeout_raw = raw.get("timeout")
        timeout: int | None = None
        if isinstance(timeout_raw, (int, float)):
            timeout = int(timeout_raw)
        elif isinstance(timeout_raw, str) and timeout_raw.isdigit():
            timeout = int(timeout_raw)

        raw_id = raw.get("id")
        if isinstance(raw_id, str) and raw_id:
            hook_id = raw_id
        else:
            cmd_hash = hashlib.sha256(command.encode("utf-8")).hexdigest()[:16]
            hook_id = f"manual:{cmd_hash}"

        return HookSpec(
            id=hook_id,
            event=event,
            command=command,
            match=match,
            timeout=timeout,
        )

    def read_entries(self, document: dict[str, object], specs: Iterable[HookSpec] = ()) -> list[RawHookEntry]:
        hooks_subtree = document.get("hooks")
        if not isinstance(hooks_subtree, dict):
            return []

        event_map = _CLAUDE_EVENTS
        matcher_map = _CLAUDE_MATCHERS

        entries: list[RawHookEntry] = []
        for native_event, matcher_groups in hooks_subtree.items():
            if not isinstance(matcher_groups, list):
                continue
            canonical_event = event_map.get(native_event, native_event)
            for group in matcher_groups:
                if not isinstance(group, dict):
                    continue
                native_matcher = group.get("matcher")
                canonical_match = matcher_map.get(native_matcher, native_matcher) if native_matcher is not None else None
                hooks_list = group.get("hooks", [])
                if not isinstance(hooks_list, list):
                    continue
                for hook in hooks_list:
                    if not isinstance(hook, dict):
                        continue
                    command = hook.get("command", "")
                    raw_id = hook.get("id")
                    if isinstance(raw_id, str) and raw_id:
                        hook_id = raw_id
                    else:
                        matched_id = None
                        for s in specs:
                            if s.event == canonical_event and s.match == canonical_match and s.command == command:
                                matched_id = s.id
                                break
                        if matched_id:
                            hook_id = matched_id
                        else:
                            hook_id = _manual_hook_id(command if isinstance(command, str) else repr(command))
                    entries.append(
                        RawHookEntry(
                            id=hook_id,
                            event=canonical_event,
                            match=canonical_match,
                            payload=dict(hook),
                        )
                    )
        return entries

    def observed_identity(
        self, event: str, matcher: str | None, payload: Mapping[str, object], specs: Iterable[HookSpec],
    ) -> str | None:
        """Only link a project command to an unambiguous, behaviorally equivalent User spec."""
        if payload.get("type") != "command":
            return None
        tagged = payload.get("id")
        actual = {key: value for key, value in payload.items() if key != "id"}
        candidates: set[str] = set()
        for spec in specs:
            if (tagged is not None and tagged != spec.id) or not self.representable(spec)[0]:
                continue
            if event != _CLAUDE_WRITE_EVENTS.get(spec.event, spec.event):
                continue
            if matcher != (_CLAUDE_WRITE_MATCHERS.get(spec.match) if spec.match else None):
                continue
            expected = self.spec_to_dict(spec)
            expected.pop("id")
            if actual == expected and all(type(actual[key]) is type(value) for key, value in expected.items()):
                candidates.add(spec.id)
        return next(iter(candidates)) if len(candidates) == 1 else None

    def enable_hook(self, document: dict[str, object], spec: HookSpec) -> None:
        if "hooks" not in document:
            document["hooks"] = {}
        hooks_subtree = document["hooks"]
        if not isinstance(hooks_subtree, dict):
            raise MutationError("The top-level 'hooks' key is not an object", status=409)

        native_event = _CLAUDE_WRITE_EVENTS.get(spec.event, spec.event)
        native_matcher = _CLAUDE_WRITE_MATCHERS.get(spec.match) if spec.match else None

        if native_event not in hooks_subtree:
            hooks_subtree[native_event] = []
        event_list = hooks_subtree[native_event]
        if not isinstance(event_list, list):
            raise MutationError(f"The hook event '{native_event}' is not an array", status=409)

        target_group = None
        for group in event_list:
            if not isinstance(group, dict):
                continue
            group_matcher = group.get("matcher")
            if native_matcher is None:
                if "matcher" not in group or group_matcher is None:
                    target_group = group
                    break
            else:
                if group_matcher == native_matcher:
                    target_group = group
                    break

        if target_group is None:
            target_group = {"hooks": []}
            if native_matcher is not None:
                target_group["matcher"] = native_matcher
            event_list.append(target_group)

        if "hooks" not in target_group or not isinstance(target_group["hooks"], list):
            target_group["hooks"] = []

        hook_payload = self.spec_to_dict(spec)
        hooks_list = target_group["hooks"]

        updated = False
        for idx, entry in enumerate(hooks_list):
            if isinstance(entry, dict) and entry.get("id") == spec.id:
                hooks_list[idx] = hook_payload
                updated = True
                break
        if not updated:
            hooks_list.append(hook_payload)

        # Cleanup other matcher groups or events
        for ev, ev_list in list(hooks_subtree.items()):
            if not isinstance(ev_list, list):
                continue
            for grp in list(ev_list):
                if not isinstance(grp, dict) or "hooks" not in grp or not isinstance(grp["hooks"], list):
                    continue
                if ev == native_event and grp is target_group:
                    grp["hooks"] = [h for h in grp["hooks"] if not (isinstance(h, dict) and h.get("id") == spec.id and h is not hook_payload)]
                    continue
                grp["hooks"] = [h for h in grp["hooks"] if not (isinstance(h, dict) and h.get("id") == spec.id)]
                if not grp["hooks"]:
                    ev_list.remove(grp)
            if not ev_list:
                hooks_subtree.pop(ev, None)

    def disable_hook(
        self,
        document: dict[str, object],
        id: str,
        spec: HookSpec | None = None,
    ) -> bool:
        hooks_subtree = document.get("hooks")
        if not isinstance(hooks_subtree, dict):
            return False

        # The app tags every hook it writes with its id, so a tagged entry is the
        # app's own write. An id-less entry can only be the managed hook when that hook
        # was adopted (a ``manual:`` id), and then only at the adopted event and
        # matcher, never wherever the same command appears.
        adopted = id.startswith("manual:")
        tagged: list[tuple[str, ...]] = []
        untagged: list[tuple[str, ...]] = []
        occurrences: dict[tuple[str, ...], tuple[str, list[object], dict[str, object], object]] = {}
        for native_event, groups in hooks_subtree.items():
            if not isinstance(groups, list):
                continue
            canonical_event = _CLAUDE_EVENTS.get(native_event, native_event)
            for group_index, group in enumerate(groups):
                if not isinstance(group, dict):
                    continue
                hooks_list = group.get("hooks")
                if not isinstance(hooks_list, list):
                    continue
                native_matcher = group.get("matcher")
                canonical_match = (
                    _CLAUDE_MATCHERS.get(native_matcher, native_matcher)
                    if native_matcher is not None
                    else None
                )
                for hook_index, hook in enumerate(hooks_list):
                    if not isinstance(hook, dict):
                        continue
                    key = (f"{native_event}[{native_matcher or ''}]", str(group_index), str(hook_index))
                    occurrences[key] = (native_event, groups, group, hook)
                    raw_id = hook.get("id")
                    if isinstance(raw_id, str) and raw_id:
                        if raw_id == id:
                            tagged.append(key)
                        continue
                    hook_command = hook.get("command")
                    if not adopted:
                        continue
                    if spec is not None:
                        if (
                            canonical_event == spec.event
                            and canonical_match == spec.match
                            and hook_command == spec.command
                        ):
                            untagged.append(key)
                    elif isinstance(hook_command, str) and _manual_hook_id(hook_command) == id:
                        untagged.append(key)

        target = _single_target(id, tagged or untagged)
        if target is None:
            return False
        native_event, groups, group, hook = occurrences[target]
        hooks_list = group["hooks"]
        assert isinstance(hooks_list, list)
        _remove_item(hooks_list, hook)
        if not hooks_list and set(group) <= {"matcher", "hooks"}:
            _remove_item(groups, group)
        if not groups:
            hooks_subtree.pop(native_event, None)
        if not hooks_subtree:
            document.pop("hooks", None)
        return True


class FxHooksMapper(ClaudeCodeHooksMapper):
    """fx uses Claude-shaped command hooks, with separate profile trust."""

    def representable(self, spec: HookSpec) -> tuple[bool, str | None, str | None]:
        supported, reason, _ = super().representable(spec)
        if not supported:
            return False, reason, None
        if spec.match not in (None, "any") and spec.event not in ("pre_tool_use", "post_tool_use"):
            return False, "This fx event does not take a portable tool matcher", None
        if spec.timeout is not None and not 0 < spec.timeout <= 600:
            return False, "fx hook timeouts must be between 1 and 600 seconds", None
        if not spec.id.startswith("manual:") and not (
            0 < len(spec.id) <= 128 and all(c.isascii() and (c.isalnum() or c in "._-") for c in spec.id)
        ):
            return False, "fx hook IDs allow up to 128 ASCII letters, digits, dots, dashes or underscores", None
        return True, None, "fx 0.0.20 requires experimental.hooks and approval of new or changed hook files. HAM changes neither."

    def spec_to_dict(self, spec: HookSpec) -> dict[str, object]:
        result = super().spec_to_dict(spec)
        if spec.id.startswith("manual:"):
            result.pop("id", None)
        return result

    def dict_to_spec(self, event: str, match: str | None, raw: Mapping[str, object]) -> HookSpec:
        if raw.get("type") != "command" or set(raw) - {"type", "command", "id", "timeout"}:
            raise MutationError("This fx hook uses native options HAM cannot round-trip", status=400)
        timeout = raw.get("timeout")
        if timeout is not None and type(timeout) is not int:
            raise MutationError("HAM only supports integer hook timeouts", status=400)
        return super().dict_to_spec(event, match, raw)

    def enable_hook(self, document: dict[str, object], spec: HookSpec) -> None:
        matches = [entry for entry in self.read_entries(document, (spec,)) if entry.id == spec.id]
        payload = self.spec_to_dict(spec)
        if len(matches) > 1:
            raise MutationError(f"Several fx hooks use ID {spec.id!r}", status=409)
        if matches and (matches[0].event, matches[0].match, matches[0].payload) == (spec.event, spec.match, payload):
            return
        if spec.id.startswith("manual:"):
            raise MutationError("An id-less fx hook can be adopted in place but cannot be recreated safely", status=409)
        if matches:
            self.disable_hook(document, spec.id, spec=spec)
        hooks = document.setdefault("hooks", {})
        if not isinstance(hooks, dict):
            raise MutationError("The top-level 'hooks' key is not an object", status=409)
        event = _CLAUDE_WRITE_EVENTS[spec.event]
        groups = hooks.setdefault(event, [])
        if not isinstance(groups, list):
            raise MutationError(f"The fx hook event {event!r} is not an array", status=409)
        matcher = _CLAUDE_WRITE_MATCHERS.get(spec.match) if spec.match else None
        group = next((g for g in groups if isinstance(g, dict) and g.get("matcher") == matcher), None)
        if group is None:
            group = {"hooks": []} if matcher is None else {"matcher": matcher, "hooks": []}
            groups.append(group)
        entries = group.get("hooks")
        if not isinstance(entries, list):
            raise MutationError(f"The fx hook group in {event!r} has no handler array", status=409)
        entries.append(payload)


class CodexHooksMapper(ClaudeCodeHooksMapper):
    """Mapper for OpenAI Codex hooks under ~/.codex/config.toml."""

    def representable(self, spec: HookSpec) -> tuple[bool, str | None, str | None]:
        supported_events = {"pre_tool_use", "post_tool_use", "user_prompt_submit", "session_start", "stop", "pre_compact"}
        if spec.event not in supported_events:
            return False, f"Event '{spec.event}' is not supported by Codex", None
        if spec.event in ("pre_tool_use", "post_tool_use"):
            supported_categories = {"any", "shell", "file_read", "file_write", "mcp", "web"}
            cat = spec.match or "any"
            if cat not in supported_categories:
                return False, f"Tool category '{cat}' is not supported by Codex", None
        return True, None, None


class CursorHooksMapper:
    """Mapper for Cursor hooks under ~/.cursor/hooks.json."""

    def representable(self, spec: HookSpec) -> tuple[bool, str | None, str | None]:
        supported_events = {"pre_tool_use", "post_tool_use", "user_prompt_submit", "session_start", "stop", "pre_compact"}
        if spec.event not in supported_events:
            return False, f"Event '{spec.event}' is not supported by Cursor", None
        if spec.event in ("pre_tool_use", "post_tool_use"):
            supported_categories = {"any", "shell", "file_read", "file_write", "mcp"}
            cat = spec.match or "any"
            if cat not in supported_categories:
                return False, f"Tool category '{cat}' is not supported by Cursor", None
        return True, None, None

    def spec_to_dict(self, spec: HookSpec) -> dict[str, object]:
        return {"command": spec.command}

    def dict_to_spec(
        self,
        event: str,
        match: str | None,
        raw: Mapping[str, object],
    ) -> HookSpec:
        command = raw.get("command")
        if not isinstance(command, str):
            raise MutationError("Hook command must be a string", status=400)
        cmd_hash = hashlib.sha256(command.encode("utf-8")).hexdigest()[:16]
        return HookSpec(
            id=f"manual:{cmd_hash}",
            event=event,
            command=command,
            match=match,
        )

    def _event_mapping(self) -> dict[tuple[str, str | None], str]:
        return {
            ("pre_tool_use", "shell"): "beforeShellExecution",
            ("post_tool_use", "shell"): "afterShellExecution",
            ("pre_tool_use", "file_read"): "beforeReadFile",
            ("post_tool_use", "file_write"): "afterFileEdit",
            ("pre_tool_use", "mcp"): "beforeMCPExecution",
            ("post_tool_use", "mcp"): "afterMCPExecution",
            ("pre_tool_use", "any"): "preToolUse",
            ("post_tool_use", "any"): "postToolUse",
            ("user_prompt_submit", None): "beforeSubmitPrompt",
            ("session_start", None): "sessionStart",
            ("stop", None): "stop",
            ("pre_compact", None): "preCompact",
        }

    def read_entries(self, document: dict[str, object], specs: Iterable[HookSpec] = ()) -> list[RawHookEntry]:
        hooks_subtree = document.get("hooks")
        if not isinstance(hooks_subtree, dict):
            return []

        rev_map: dict[str, tuple[str, str | None]] = {}
        for (ev, cat), native in self._event_mapping().items():
            rev_map[native] = (ev, cat)

        entries: list[RawHookEntry] = []
        for native_event, hook_list in hooks_subtree.items():
            if not isinstance(hook_list, list) or native_event not in rev_map:
                continue
            canonical_event, canonical_match = rev_map[native_event]
            for hook in hook_list:
                if not isinstance(hook, dict):
                    continue
                command = hook.get("command", "")
                
                hook_id = None
                for s in specs:
                    if s.event == canonical_event and s.match == canonical_match and s.command == command:
                        hook_id = s.id
                        break
                if not hook_id:
                    cmd_hash = hashlib.sha256(command.encode("utf-8")).hexdigest()[:16]
                    hook_id = f"manual:{cmd_hash}"
                
                entries.append(
                    RawHookEntry(
                        id=hook_id,
                        event=canonical_event,
                        match=canonical_match,
                        payload=dict(hook),
                    )
                )
        return entries

    def enable_hook(self, document: dict[str, object], spec: HookSpec) -> None:
        document["version"] = 1
        if "hooks" not in document:
            document["hooks"] = {}
        hooks_subtree = document["hooks"]
        if not isinstance(hooks_subtree, dict):
            raise MutationError("The 'hooks' key is not an object", status=409)

        cat = spec.match or "any" if spec.event in ("pre_tool_use", "post_tool_use") else None
        native_event = self._event_mapping().get((spec.event, cat))
        if not native_event:
            raise MutationError(f"Event ({spec.event}, {cat}) is not supportable on Cursor", status=400)

        if native_event not in hooks_subtree:
            hooks_subtree[native_event] = []
        hook_list = hooks_subtree[native_event]
        if not isinstance(hook_list, list):
            raise MutationError(f"The hook event '{native_event}' is not an array", status=409)

        _upsert_hook(
            hook_list,
            self.spec_to_dict(spec),
            id=spec.id,
            location=native_event,
            matches=lambda hook: isinstance(hook, dict) and hook.get("command") == spec.command,
        )

    def disable_hook(
        self,
        document: dict[str, object],
        id: str,
        spec: HookSpec | None = None,
    ) -> bool:
        hooks_subtree = document.get("hooks")
        if not isinstance(hooks_subtree, dict):
            return False

        # Cursor entries carry no id, so a managed hook is its command under the one
        # native event its (event, match) maps to — the same rule ``read_entries`` uses.
        if spec is not None:
            cat = spec.match or "any" if spec.event in ("pre_tool_use", "post_tool_use") else None
            native_event = self._event_mapping().get((spec.event, cat))
            events = [native_event] if native_event else []
        else:
            events = list(hooks_subtree)

        targets: list[tuple[str, ...]] = []
        occurrences: dict[tuple[str, ...], tuple[str, list[object], object]] = {}
        for event in events:
            hook_list = hooks_subtree.get(event)
            if not isinstance(hook_list, list):
                continue
            for index, hook in enumerate(hook_list):
                if not isinstance(hook, dict):
                    continue
                hook_command = hook.get("command")
                if spec is not None:
                    matched = hook_command == spec.command
                else:
                    matched = isinstance(hook_command, str) and _manual_hook_id(hook_command) == id
                if matched:
                    key = (event, str(index))
                    targets.append(key)
                    occurrences[key] = (event, hook_list, hook)

        target = _single_target(id, targets)
        if target is None:
            return False
        event, hook_list, hook = occurrences[target]
        _remove_item(hook_list, hook)
        if not hook_list:
            hooks_subtree.pop(event, None)
        if not hooks_subtree:
            document.pop("hooks", None)
        return True


class OpenCodeHooksMapper:
    """Mapper for OpenCode hooks nested under experimental.hook in JSON."""

    def representable(self, spec: HookSpec) -> tuple[bool, str | None, str | None]:
        if spec.event == "stop":
            return True, None, None
        if spec.event == "post_tool_use" and spec.match == "file_write":
            return True, None, None
        return False, "Only 'stop' and 'post_tool_use' with 'file_write' match are supported on OpenCode", None

    def spec_to_dict(self, spec: HookSpec) -> dict[str, object]:
        return {"command": ["/bin/sh", "-c", spec.command]}

    def dict_to_spec(
        self,
        event: str,
        match: str | None,
        raw: Mapping[str, object],
    ) -> HookSpec:
        argv = raw.get("command")
        if not isinstance(argv, list):
            raise MutationError("OpenCode hook command must be an argv list", status=400)
        
        if len(argv) == 3 and argv[0] == "/bin/sh" and argv[1] == "-c":
            command = argv[2]
        else:
            command = " ".join(str(arg) for arg in argv)
            
        cmd_hash = hashlib.sha256(command.encode("utf-8")).hexdigest()[:16]
        return HookSpec(
            id=f"manual:{cmd_hash}",
            event=event,
            command=command,
            match=match,
        )

    def read_entries(self, document: dict[str, object], specs: Iterable[HookSpec] = ()) -> list[RawHookEntry]:
        exp = document.get("experimental")
        if not isinstance(exp, dict):
            return []
        hook_subtree = exp.get("hook")
        if not isinstance(hook_subtree, dict):
            return []

        entries: list[RawHookEntry] = []

        file_edited = hook_subtree.get("file_edited")
        if isinstance(file_edited, dict):
            for glob, hook_list in file_edited.items():
                if not isinstance(hook_list, list):
                    continue
                for hook in hook_list:
                    if not isinstance(hook, dict):
                        continue
                    argv = hook.get("command")
                    if not isinstance(argv, list):
                        continue
                    if len(argv) == 3 and argv[0] == "/bin/sh" and argv[1] == "-c":
                        command = argv[2]
                    else:
                        command = " ".join(str(arg) for arg in argv)

                    hook_id = None
                    for s in specs:
                        if s.event == "post_tool_use" and s.match == "file_write" and s.command == command:
                            hook_id = s.id
                            break
                    if not hook_id:
                        cmd_hash = hashlib.sha256(command.encode("utf-8")).hexdigest()[:16]
                        hook_id = f"manual:{cmd_hash}"

                    entries.append(
                        RawHookEntry(
                            id=hook_id,
                            event="post_tool_use",
                            match="file_write",
                            payload=dict(hook),
                        )
                    )

        session_completed = hook_subtree.get("session_completed")
        if isinstance(session_completed, list):
            for hook in session_completed:
                if not isinstance(hook, dict):
                    continue
                argv = hook.get("command")
                if not isinstance(argv, list):
                    continue
                if len(argv) == 3 and argv[0] == "/bin/sh" and argv[1] == "-c":
                    command = argv[2]
                else:
                    command = " ".join(str(arg) for arg in argv)

                hook_id = None
                for s in specs:
                    if s.event == "stop" and s.command == command:
                        hook_id = s.id
                        break
                if not hook_id:
                    cmd_hash = hashlib.sha256(command.encode("utf-8")).hexdigest()[:16]
                    hook_id = f"manual:{cmd_hash}"

                entries.append(
                    RawHookEntry(
                        id=hook_id,
                        event="stop",
                        match=None,
                        payload=dict(hook),
                    )
                )

        return entries

    def enable_hook(self, document: dict[str, object], spec: HookSpec) -> None:
        if "experimental" not in document:
            document["experimental"] = {}
        exp = document["experimental"]
        if not isinstance(exp, dict):
            raise MutationError("The 'experimental' key is not an object", status=409)

        if "hook" not in exp:
            exp["hook"] = {}
        hook_subtree = exp["hook"]
        if not isinstance(hook_subtree, dict):
            raise MutationError("The 'experimental.hook' key is not an object", status=409)

        hook_payload = self.spec_to_dict(spec)

        def same_command(hook: object) -> bool:
            return isinstance(hook, dict) and hook.get("command") == hook_payload["command"]

        if spec.event == "stop":
            if "session_completed" not in hook_subtree:
                hook_subtree["session_completed"] = []
            session_completed = hook_subtree["session_completed"]
            if not isinstance(session_completed, list):
                raise MutationError("The 'experimental.hook.session_completed' key is not an array", status=409)
            _upsert_hook(
                session_completed,
                hook_payload,
                id=spec.id,
                location="session_completed",
                matches=same_command,
            )

        elif spec.event == "post_tool_use" and spec.match == "file_write":
            if "file_edited" not in hook_subtree:
                hook_subtree["file_edited"] = {}
            file_edited = hook_subtree["file_edited"]
            if not isinstance(file_edited, dict):
                raise MutationError("The 'experimental.hook.file_edited' key is not an object", status=409)
            if "*" not in file_edited:
                file_edited["*"] = []
            hook_list = file_edited["*"]
            if not isinstance(hook_list, list):
                raise MutationError("The 'experimental.hook.file_edited.*' key is not an array", status=409)
            _upsert_hook(
                hook_list,
                hook_payload,
                id=spec.id,
                location="file_edited[*]",
                matches=same_command,
            )
        else:
            raise MutationError(f"Unsupported event for OpenCode: {spec.event}", status=400)

    def disable_hook(
        self,
        document: dict[str, object],
        id: str,
        spec: HookSpec | None = None,
    ) -> bool:
        exp = document.get("experimental")
        if not isinstance(exp, dict):
            return False
        hook_subtree = exp.get("hook")
        if not isinstance(hook_subtree, dict):
            return False

        def unwrapped(hook: object) -> str | None:
            if not isinstance(hook, dict):
                return None
            argv = hook.get("command")
            if not isinstance(argv, list):
                return None
            if len(argv) == 3 and argv[0] == "/bin/sh" and argv[1] == "-c":
                return str(argv[2])
            return " ".join(str(arg) for arg in argv)

        def matching(hook_list: object, location: str) -> list[tuple[str, ...]]:
            if not isinstance(hook_list, list):
                return []
            found: list[tuple[str, ...]] = []
            for index, hook in enumerate(hook_list):
                command = unwrapped(hook)
                if command is None:
                    continue
                if spec is not None:
                    matched = command == spec.command
                else:
                    matched = _manual_hook_id(command) == id
                if matched:
                    key = (location, str(index))
                    found.append(key)
                    occurrences[key] = (hook_list, hook)
            return found

        occurrences: dict[tuple[str, ...], tuple[list[object], object]] = {}
        file_edited = hook_subtree.get("file_edited")
        globs = list(file_edited) if isinstance(file_edited, dict) else []
        session_targets: list[tuple[str, ...]] = []
        if spec is None or spec.event == "stop":
            session_targets = matching(hook_subtree.get("session_completed"), "session_completed")
        star_targets: list[tuple[str, ...]] = []
        glob_targets: list[tuple[str, ...]] = []
        if isinstance(file_edited, dict) and (
            spec is None or (spec.event == "post_tool_use" and spec.match == "file_write")
        ):
            for glob in globs:
                found = matching(file_edited.get(glob), f"file_edited[{glob}]")
                (star_targets if glob == "*" else glob_targets).extend(found)

        if spec is None:
            targets = session_targets + star_targets + glob_targets
        elif spec.event == "stop":
            targets = session_targets
        else:
            # The app writes file-edit hooks under "*"; another glob is only the
            # managed hook when it was adopted from there and is the sole candidate.
            targets = star_targets or glob_targets

        target = _single_target(id, targets)
        if target is None:
            return False
        hook_list, hook = occurrences[target]
        _remove_item(hook_list, hook)
        if not hook_list:
            if target[0] == "session_completed":
                hook_subtree.pop("session_completed", None)
            elif isinstance(file_edited, dict):
                glob = target[0][len("file_edited[") : -1]
                file_edited.pop(glob, None)
                if not file_edited:
                    hook_subtree.pop("file_edited", None)
        if not hook_subtree:
            exp.pop("hook", None)
        if not exp:
            document.pop("experimental", None)
        return True


_ANTIGRAVITY_EVENTS = {
    "PreToolUse": "pre_tool_use",
    "PostToolUse": "post_tool_use",
    "Stop": "stop",
    "PreInvocation": "user_prompt_submit",
}


def _antigravity_matcher(raw_matcher: str | None) -> str | None:
    if raw_matcher is None:
        return None
    if raw_matcher in ("*", "", "any"):
        return "any"
    if raw_matcher in ("run_command", "bash", "shell"):
        return "shell"
    if raw_matcher in ("view_file", "read_file", "file_read"):
        return "file_read"
    if raw_matcher in (
        "write_to_file|replace_file_content|multi_replace_file_content",
        "write_to_file",
        "replace_file_content",
        "multi_replace_file_content",
        "file_write",
    ):
        return "file_write"
    if raw_matcher in ("read_url_content|search_web", "read_url_content", "search_web", "web"):
        return "web"
    return raw_matcher


class AntigravityHooksMapper:
    """Mapper for Antigravity hooks under ~/.gemini/config/hooks.json."""

    def representable(self, spec: HookSpec) -> tuple[bool, str | None, str | None]:
        supported_events = {"pre_tool_use", "post_tool_use", "stop", "user_prompt_submit"}
        if spec.event not in supported_events:
            return False, f"Event '{spec.event}' is not supported by Antigravity", None
        if spec.event in ("pre_tool_use", "post_tool_use"):
            supported_categories = {"any", "shell", "file_read", "file_write", "web"}
            cat = spec.match or "any"
            if cat not in supported_categories:
                return False, f"Tool category '{cat}' is not supported by Antigravity", None
        if spec.event == "user_prompt_submit":
            return (
                True,
                None,
                "On Antigravity this maps to PreInvocation, which fires before every model invocation, not only on user-prompt submit.",
            )
        return True, None, None

    def spec_to_dict(self, spec: HookSpec) -> dict[str, object]:
        payload: dict[str, object] = {
            "type": "command",
            "command": spec.command,
        }
        if spec.timeout is not None:
            payload["timeout"] = spec.timeout
        return payload

    def dict_to_spec(
        self,
        event: str,
        match: str | None,
        raw: Mapping[str, object],
    ) -> HookSpec:
        command = raw.get("command")
        if not isinstance(command, str):
            raise MutationError("Hook command must be a string", status=400)
        
        timeout_raw = raw.get("timeout")
        timeout: int | None = None
        if isinstance(timeout_raw, (int, float)):
            timeout = int(timeout_raw)
        elif isinstance(timeout_raw, str) and timeout_raw.isdigit():
            timeout = int(timeout_raw)

        cmd_hash = hashlib.sha256(command.encode("utf-8")).hexdigest()[:16]
        return HookSpec(
            id=f"manual:{cmd_hash}",
            event=event,
            command=command,
            match=match,
            timeout=timeout,
        )

    def read_entries(self, document: dict[str, object], specs: Iterable[HookSpec] = ()) -> list[RawHookEntry]:
        event_map = _ANTIGRAVITY_EVENTS
        _canonicalize_matcher = _antigravity_matcher

        entries: list[RawHookEntry] = []
        for hook_id, hook_entry in document.items():
            if not isinstance(hook_entry, dict):
                continue
            for native_event, val in hook_entry.items():
                if native_event == "enabled":
                    continue
                canonical_event = event_map.get(native_event)
                if not canonical_event:
                    continue
                
                if native_event in ("Stop", "PreInvocation"):
                    if isinstance(val, list):
                        for hook in val:
                            if not isinstance(hook, dict):
                                continue
                            entries.append(
                                RawHookEntry(
                                    id=hook_id,
                                    event=canonical_event,
                                    match=None,
                                    payload=dict(hook),
                                )
                            )
                else:
                    if isinstance(val, list):
                        for group in val:
                            if not isinstance(group, dict):
                                continue
                            native_matcher = group.get("matcher")
                            canonical_match = _canonicalize_matcher(native_matcher if isinstance(native_matcher, str) else None)
                            hooks_list = group.get("hooks", [])
                            if isinstance(hooks_list, list):
                                for hook in hooks_list:
                                    if not isinstance(hook, dict):
                                        continue
                                    entries.append(
                                        RawHookEntry(
                                            id=hook_id,
                                            event=canonical_event,
                                            match=canonical_match,
                                            payload=dict(hook),
                                        )
                                    )
        return entries

    def enable_hook(self, document: dict[str, object], spec: HookSpec) -> None:
        if spec.id not in document:
            document[spec.id] = {}
        entry = document[spec.id]
        if not isinstance(entry, dict):
            raise MutationError(f"Antigravity hook entry '{spec.id}' is not an object", status=409)

        entry["enabled"] = True
        
        for k in list(entry.keys()):
            if k != "enabled":
                entry.pop(k)

        hook_payload = self.spec_to_dict(spec)

        if spec.event == "stop":
            entry["Stop"] = [hook_payload]
        elif spec.event == "user_prompt_submit":
            entry["PreInvocation"] = [hook_payload]
        elif spec.event in ("pre_tool_use", "post_tool_use"):
            native_event = "PreToolUse" if spec.event == "pre_tool_use" else "PostToolUse"
            matcher_map = {
                "shell": "run_command",
                "file_read": "view_file",
                "file_write": "write_to_file|replace_file_content|multi_replace_file_content",
                "web": "read_url_content|search_web",
                "any": "*",
            }
            native_matcher = matcher_map.get(spec.match or "any", "*")
            entry[native_event] = [
                {
                    "matcher": native_matcher,
                    "hooks": [hook_payload],
                }
            ]
        else:
            raise MutationError(f"Unsupported event for Antigravity: {spec.event}", status=400)

    def disable_hook(
        self,
        document: dict[str, object],
        id: str,
        spec: HookSpec | None = None,
    ) -> bool:
        # Antigravity keys every hook entry by its id, so the managed hook lives only
        # under ``document[id]``. Another key holding the same command is a user hook.
        entry = document.get(id)
        if not isinstance(entry, dict):
            return False

        occurrences: list[tuple[str, list[object], dict[str, object] | None, dict[str, object]]] = []
        for native_event, value in entry.items():
            if native_event not in _ANTIGRAVITY_EVENTS or not isinstance(value, list):
                continue
            if native_event in ("Stop", "PreInvocation"):
                occurrences.extend(
                    (native_event, value, None, hook) for hook in value if isinstance(hook, dict)
                )
                continue
            for group in value:
                if not isinstance(group, dict):
                    continue
                hooks_list = group.get("hooks")
                if isinstance(hooks_list, list):
                    occurrences.extend(
                        (native_event, hooks_list, group, hook)
                        for hook in hooks_list
                        if isinstance(hook, dict)
                    )

        other_keys = [key for key in entry if key != "enabled"]
        if len(occurrences) == 1 and len(other_keys) == 1:
            # Exactly the shape the app writes: the whole entry is the managed hook.
            document.pop(id, None)
            return True
        if not occurrences:
            return False

        def is_managed(occurrence: tuple[str, list[object], dict[str, object] | None, dict[str, object]]) -> bool:
            if spec is None:
                return False
            native_event, _, group, hook = occurrence
            if _ANTIGRAVITY_EVENTS[native_event] != spec.event or hook.get("command") != spec.command:
                return False
            if group is None:
                return True
            raw_matcher = group.get("matcher")
            canonical = _antigravity_matcher(raw_matcher if isinstance(raw_matcher, str) else None)
            return canonical == (spec.match or "any")

        managed = [occurrence for occurrence in occurrences if is_managed(occurrence)]
        if len(managed) != 1:
            raise MutationError(
                f"Hook entry '{id}' holds {len(occurrences)} hooks and {len(managed)} of them "
                "match the managed hook, so the one to remove cannot be identified. Edit the "
                "entry by hand, then retry.",
                status=409,
            )
        native_event, container, group, hook = managed[0]
        _remove_item(container, hook)
        if group is not None and not container and set(group) <= {"matcher", "hooks"}:
            event_list = entry[native_event]
            assert isinstance(event_list, list)
            _remove_item(event_list, group)
        if not entry[native_event]:
            entry.pop(native_event, None)
        if not [key for key in entry if key != "enabled"]:
            document.pop(id, None)
        return True


_MAPPERS: dict[str, HookMapper] = {
    "claude-code-hooks": ClaudeCodeHooksMapper(),
    "codex-hooks": CodexHooksMapper(),
    "fx-hooks": FxHooksMapper(),
    "cursor-hooks": CursorHooksMapper(),
    "opencode-hooks": OpenCodeHooksMapper(),
    "antigravity-hooks": AntigravityHooksMapper(),
}


def get_mapper(kind: str) -> HookMapper:
    if kind not in _MAPPERS:
        raise ValueError(f"unknown hooks mapper kind: {kind}")
    return _MAPPERS[kind]


__all__ = [
    "ClaudeCodeHooksMapper",
    "CodexHooksMapper",
    "CursorHooksMapper",
    "OpenCodeHooksMapper",
    "AntigravityHooksMapper",
    "HookMapper",
    "RawHookEntry",
    "get_mapper",
]
