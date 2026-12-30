from __future__ import annotations

import re
from typing import Mapping, Protocol

from harness_asset_manager.errors import MutationError

from .store import McpServerSpec, McpSource


class TransportMapper(Protocol):
    """Translates between McpServerSpec and a single harness's per-server payload dict.

    Each harness puts MCP servers under a different sub-tree (e.g. "mcpServers", "mcp",
    "mcp_servers") with slightly different keys. Managers handle the file IO; the
    mapper handles the per-entry shape conversion.
    """

    def spec_to_dict(self, spec: McpServerSpec) -> dict[str, object]: ...

    def dict_to_spec(
        self, name: str, raw: Mapping[str, object], *, source: McpSource | None = None
    ) -> McpServerSpec: ...


# Claude Code / Cursor ------------------------------------------------------


class _TypedMcpServersMapper:
    """Shared mcpServers shape used by Claude Code and Cursor.

    Both clients require explicit ``type`` on writes. The reader intentionally
    accepts older URL-only/command-only entries so Harness Asset Manager can adopt and
    repair configs written by older versions.
    """

    observed_harness: str

    def spec_to_dict(self, spec: McpServerSpec) -> dict[str, object]:
        payload = spec.extras_dict()
        if spec.transport == "stdio":
            payload["type"] = "stdio"
            if spec.command is not None:
                payload["command"] = spec.command
            if spec.args:
                payload["args"] = list(spec.args)
            if spec.env:
                payload["env"] = dict(spec.env)
            return payload

        payload["type"] = spec.transport
        if spec.url is not None:
            payload["url"] = spec.url
        if spec.headers:
            payload["headers"] = dict(spec.headers)
        return payload

    def dict_to_spec(
        self, name: str, raw: Mapping[str, object], *, source: McpSource | None = None
    ) -> McpServerSpec:
        type_value = _str_or_none(raw.get("type")) or _str_or_none(raw.get("transport"))
        if type_value == "stdio" or "command" in raw or "args" in raw:
            return McpServerSpec(
                name=name,
                display_name=name,
                source=source or McpSource.adopted(self.observed_harness, name),
                transport="stdio",
                command=_str_or_none(raw.get("command")),
                args=_str_tuple(raw.get("args")),
                env=_str_pairs(raw.get("env")),
                extras=_extras(raw, {"type", "transport", "command", "args", "env"}),
            )
        if "url" in raw:
            transport = "sse" if type_value == "sse" else "http"
            return McpServerSpec(
                name=name,
                display_name=name,
                source=source or McpSource.adopted(self.observed_harness, name),
                transport=transport,
                url=_str_or_none(raw.get("url")),
                headers=_str_pairs(raw.get("headers")),
                extras=_extras(raw, {"type", "transport", "url", "headers"}),
            )
        raise MutationError(
            f"unsupported {self.observed_harness} mcp entry '{name}': missing 'command' and 'url'",
            status=400,
        )


class ClaudeCodeMapper(_TypedMcpServersMapper):
    observed_harness = "claude"


class CursorMapper(_TypedMcpServersMapper):
    observed_harness = "cursor"


class PiMapper(_TypedMcpServersMapper):
    observed_harness = "pi"

    def spec_to_dict(self, spec: McpServerSpec) -> dict[str, object]:
        if spec.transport == "sse":
            raise MutationError("Pi does not support SSE MCP servers", status=400)
        return super().spec_to_dict(spec)

    def dict_to_spec(
        self, name: str, raw: Mapping[str, object], *, source: McpSource | None = None
    ) -> McpServerSpec:
        if raw.get("type") == "sse" or raw.get("transport") == "sse":
            raise MutationError(f"unsupported Pi MCP entry '{name}': SSE is not supported", status=400)
        return super().dict_to_spec(name, raw, source=source)


class FxMapper(_TypedMcpServersMapper):
    observed_harness = "fx"

    def spec_to_dict(self, spec: McpServerSpec) -> dict[str, object]:
        if spec.transport == "sse":
            raise MutationError("fx supports stdio and Streamable HTTP, not legacy SSE", status=400)
        return super().spec_to_dict(spec)


class DroidMapper(_TypedMcpServersMapper):
    """Factory Droid's ~/.factory/mcp.json mcpServers entries."""

    observed_harness = "droid"


# OpenCode -----------------------------------------------------------------


class OpenCodeMapper:
    """Used by opencode. Stdio = type:local + command:[cmd, ...args]; remote = type:remote.

    Reference: https://opencode.ai/docs/config/
    """

    def spec_to_dict(self, spec: McpServerSpec) -> dict[str, object]:
        payload = spec.extras_dict()
        if spec.transport == "stdio":
            command_list: list[str] = []
            if spec.command is not None:
                command_list.append(spec.command)
            command_list.extend(spec.args_list())
            payload["type"] = "local"
            payload["command"] = command_list
            payload.setdefault("enabled", True)
            if spec.env:
                payload["environment"] = dict(spec.env)
            return payload
        payload["type"] = "remote"
        payload["url"] = spec.url
        payload.setdefault("enabled", True)
        if spec.headers:
            payload["headers"] = dict(spec.headers)
        return payload

    def dict_to_spec(
        self, name: str, raw: Mapping[str, object], *, source: McpSource | None = None
    ) -> McpServerSpec:
        type_value = _str_or_none(raw.get("type"))
        if type_value == "local":
            command_list = raw.get("command")
            command: str | None = None
            args: tuple[str, ...] | None = None
            if isinstance(command_list, list) and command_list:
                command = str(command_list[0])
                rest = [str(x) for x in command_list[1:]]
                args = tuple(rest) if rest else None
            elif isinstance(command_list, str):
                command = command_list
            return McpServerSpec(
                name=name,
                display_name=name,
                source=source or McpSource.adopted("opencode", name),
                transport="stdio",
                command=command,
                args=args,
                env=_str_pairs(raw.get("environment")),
                extras=_extras(raw, {"type", "command", "environment"}),
            )
        if type_value == "remote":
            return McpServerSpec(
                name=name,
                display_name=name,
                source=source or McpSource.adopted("opencode", name),
                transport="http",
                url=_str_or_none(raw.get("url")),
                headers=_str_pairs(raw.get("headers")),
                extras=_extras(raw, {"type", "url", "headers"}),
            )
        raise MutationError(
            f"unsupported opencode mcp entry '{name}': type must be 'local' or 'remote'",
            status=400,
        )


# Codex --------------------------------------------------------------------


class CodexMapper:
    """Used by codex. Flat TOML table per server.

    stdio: {command, args, env}
    http:  {url, http_headers}
    """

    def spec_to_dict(self, spec: McpServerSpec) -> dict[str, object]:
        payload = spec.extras_dict()
        if spec.transport == "stdio":
            if spec.command is not None:
                payload["command"] = spec.command
            if spec.args:
                payload["args"] = list(spec.args)
            if spec.env:
                payload["env"] = dict(spec.env)
            return payload
        if spec.url is not None:
            payload["url"] = spec.url
        if spec.headers:
            payload["http_headers"] = dict(spec.headers)
        return payload

    def dict_to_spec(
        self, name: str, raw: Mapping[str, object], *, source: McpSource | None = None
    ) -> McpServerSpec:
        if "command" in raw or "args" in raw:
            return McpServerSpec(
                name=name,
                display_name=name,
                source=source or McpSource.adopted("codex", name),
                transport="stdio",
                command=_str_or_none(raw.get("command")),
                args=_str_tuple(raw.get("args")),
                env=_str_pairs(raw.get("env")),
                extras=_extras(raw, {"command", "args", "env"}),
            )
        if "url" in raw:
            return McpServerSpec(
                name=name,
                display_name=name,
                source=source or McpSource.adopted("codex", name),
                transport="http",
                url=_str_or_none(raw.get("url")),
                headers=_str_pairs(raw.get("http_headers") or raw.get("headers")),
                extras=_extras(raw, {"url", "http_headers", "headers"}),
            )
        raise MutationError(
            f"unsupported codex mcp entry '{name}': missing 'command' and 'url'",
            status=400,
        )


# Hermes -------------------------------------------------------------------

class HermesMapper:
    # Hermes config.yaml mcp_servers entry shape:
    # stdio: {command, args, env}; http: {url, headers}; sse: {url, transport: sse, headers}

    def spec_to_dict(self, spec: McpServerSpec) -> dict[str, object]:
        payload = spec.extras_dict()
        if spec.transport == "stdio":
            if spec.command is not None:
                payload["command"] = spec.command
            if spec.args:
                payload["args"] = list(spec.args)
            if spec.env:
                payload["env"] = dict(spec.env)
            return payload
        if spec.url is not None:
            payload["url"] = spec.url
        if spec.transport == "sse":
            payload["transport"] = "sse"
        if spec.headers:
            payload["headers"] = dict(spec.headers)
        return payload

    def dict_to_spec(
        self, name: str, raw: Mapping[str, object], *, source: McpSource | None = None
    ) -> McpServerSpec:
        if "command" in raw or "args" in raw:
            return McpServerSpec(
                name=name,
                display_name=name,
                source=source or McpSource.adopted("hermes", name),
                transport="stdio",
                command=_str_or_none(raw.get("command")),
                args=_str_tuple(raw.get("args")),
                env=_str_pairs(raw.get("env")),
                extras=_extras(raw, {"command", "args", "env"}),
            )
        if "url" in raw:
            transport_raw = _str_or_none(raw.get("transport"))
            transport = "sse" if transport_raw == "sse" else "http"
            return McpServerSpec(
                name=name,
                display_name=name,
                source=source or McpSource.adopted("hermes", name),
                transport=transport,
                url=_str_or_none(raw.get("url")),
                headers=_str_pairs(raw.get("headers")),
                extras=_extras(raw, {"url", "transport", "headers"}),
            )
        raise MutationError(
            f"unsupported hermes mcp entry '{name}': missing 'command' and 'url'",
            status=400,
        )


# Antigravity CLI -----------------------------------------------------------


class AntigravityCliMapper:
    """Used by Antigravity CLI (agy). Uses serverUrl for HTTP, and command/args/env for stdio."""

    def spec_to_dict(self, spec: McpServerSpec) -> dict[str, object]:
        payload = spec.extras_dict()
        if spec.transport == "stdio":
            if spec.command is not None:
                payload["command"] = spec.command
            if spec.args:
                payload["args"] = list(spec.args)
            if spec.env:
                payload["env"] = dict(spec.env)
            return payload
        if spec.url is not None:
            payload["serverUrl"] = spec.url
        if spec.headers:
            payload["headers"] = dict(spec.headers)
        return payload

    def dict_to_spec(
        self, name: str, raw: Mapping[str, object], *, source: McpSource | None = None
    ) -> McpServerSpec:
        if "command" in raw or "args" in raw:
            return McpServerSpec(
                name=name,
                display_name=name,
                source=source or McpSource.adopted("agy", name),
                transport="stdio",
                command=_str_or_none(raw.get("command")),
                args=_str_tuple(raw.get("args")),
                env=_str_pairs(raw.get("env")),
                extras=_extras(raw, {"command", "args", "env"}),
            )
        if "serverUrl" in raw or "url" in raw:
            return McpServerSpec(
                name=name,
                display_name=name,
                source=source or McpSource.adopted("agy", name),
                transport="http",
                url=_str_or_none(raw.get("serverUrl") or raw.get("url")),
                headers=_str_pairs(raw.get("headers")),
                extras=_extras(raw, {"serverUrl", "url", "headers"}),
            )
        raise MutationError(
            f"unsupported agy mcp entry '{name}': missing 'command' and 'serverUrl'",
            status=400,
        )


# T3 Code ------------------------------------------------------------------

# T3 rejects the whole settings file (and falls back to defaults) if any server
# breaks these rules, so HAM must never write one that does.
_T3_SERVER_NAME = re.compile(r"[a-z][a-z0-9_-]{0,47}")
_T3_RESERVED_NAMES = frozenset({"t3-code", "t3-code-direct"})


class T3Mapper:
    """T3 Code's ``mcpServers`` entries in ``userdata/settings.json``.

    Connection details nest under ``transport``; env and headers are lists of
    ``{name, value, sensitive}``. A sensitive value lives in T3's own secret store and
    only a redacted placeholder is in the file, so such a server is not portable.
    """

    def spec_to_dict(self, spec: McpServerSpec) -> dict[str, object]:
        if not _T3_SERVER_NAME.fullmatch(spec.name) or spec.name in _T3_RESERVED_NAMES:
            raise MutationError(
                f"T3 Code cannot use the server name '{spec.name}': it needs a lowercase letter first, "
                "then letters, digits, '-' or '_' (48 at most), and must not be reserved by T3",
                status=400,
            )
        if spec.transport == "sse":
            raise MutationError("T3 Code supports stdio and HTTP MCP servers, not SSE", status=400)
        if spec.transport == "stdio":
            if not (spec.command or "").strip():
                raise MutationError(f"T3 Code requires a command for '{spec.name}'", status=400)
            transport: dict[str, object] = {
                "type": "stdio",
                "command": spec.command,
                "args": spec.args_list(),
                "env": _t3_variables(spec.env_dict()),
            }
        else:
            if not (spec.url or "").strip():
                raise MutationError(f"T3 Code requires a URL for '{spec.name}'", status=400)
            transport = {"type": "http", "url": spec.url, "headers": _t3_variables(spec.headers_dict())}
        # Only T3's own flags: another harness's fields could make T3 reject the file.
        extras = spec.extras_dict()
        flags = {key: extras[key] for key in ("enabled", "eager") if isinstance(extras.get(key), bool)}
        return {"enabled": True, **flags, "transport": transport}

    def dict_to_spec(
        self, name: str, raw: Mapping[str, object], *, source: McpSource | None = None
    ) -> McpServerSpec:
        transport = raw.get("transport")
        if not isinstance(transport, Mapping) or transport.get("type") not in ("stdio", "http"):
            raise MutationError(f"unsupported T3 Code mcp entry '{name}': missing transport", status=400)
        if transport.get("oauth") is not None or _t3_holds_secret(raw):
            raise MutationError(
                f"T3 Code keeps secrets for '{name}' outside its settings file, "
                "so it can only be managed in T3 Code",
                status=400,
            )
        origin = source or McpSource.adopted("t3", name)
        extras = _extras(raw, {"transport"})
        # The default carries no information, and keeping it would make an otherwise
        # identical server look different from every other harness's.
        extras = tuple((key, value) for key, value in extras if not (key == "enabled" and value is True))
        if transport.get("type") == "stdio":
            return McpServerSpec(
                name=name,
                display_name=name,
                source=origin,
                transport="stdio",
                command=_str_or_none(transport.get("command")),
                args=_str_tuple(transport.get("args")) or None,
                env=_t3_pairs(transport.get("env")),
                extras=extras,
            )
        return McpServerSpec(
            name=name,
            display_name=name,
            source=origin,
            transport="http",
            url=_str_or_none(transport.get("url")),
            headers=_t3_pairs(transport.get("headers")),
            extras=extras,
        )

    def guard_overwrite(self, name: str, existing: object) -> None:
        """Replacing an entry would make T3 delete the secrets it holds for it."""
        if not isinstance(existing, Mapping):
            return
        transport = existing.get("transport")
        has_oauth = isinstance(transport, Mapping) and transport.get("oauth") is not None
        if has_oauth or _t3_holds_secret(existing):
            raise MutationError(
                f"'{name}' has secrets stored in T3 Code; remove it there before managing it here",
                status=409,
            )


def _t3_variables(values: Mapping[str, str]) -> list[dict[str, object]]:
    return [{"name": key, "value": value, "sensitive": False} for key, value in values.items()]


def _t3_pairs(value: object) -> tuple[tuple[str, str], ...] | None:
    if not isinstance(value, list):
        return None
    pairs = tuple(
        (str(item["name"]), str(item.get("value", "")))
        for item in value
        if isinstance(item, Mapping) and item.get("name")
    )
    return pairs or None


def _t3_holds_secret(entry: Mapping[str, object]) -> bool:
    transport = entry.get("transport")
    if not isinstance(transport, Mapping):
        return False
    variables = [*(transport.get("env") or []), *(transport.get("headers") or [])]
    oauth = transport.get("oauth")
    if isinstance(oauth, Mapping) and oauth.get("clientSecret") is not None:
        return True
    return any(
        isinstance(item, Mapping) and (item.get("sensitive") or item.get("valueRedacted"))
        for item in variables
    )


# Helpers ------------------------------------------------------------------


def _str_or_none(value: object) -> str | None:
    if isinstance(value, str) and value:
        return value
    return None


def _str_tuple(value: object) -> tuple[str, ...] | None:
    if isinstance(value, list):
        return tuple(str(v) for v in value)
    return None


def _str_pairs(value: object) -> tuple[tuple[str, str], ...] | None:
    if isinstance(value, dict) and value:
        return tuple((str(k), str(v)) for k, v in value.items())
    return None


def _extras(
    raw: Mapping[str, object],
    modeled_keys: set[str],
) -> tuple[tuple[str, object], ...]:
    return tuple((str(key), value) for key, value in raw.items() if key not in modeled_keys)


_MAPPERS: dict[str, TransportMapper] = {
    "claude-code": ClaudeCodeMapper(),
    "cursor": CursorMapper(),
    "droid": DroidMapper(),
    "fx": FxMapper(),
    "opencode": OpenCodeMapper(),
    "pi": PiMapper(),
    "codex": CodexMapper(),
    "hermes": HermesMapper(),
    "antigravity-cli": AntigravityCliMapper(),
    "t3": T3Mapper(),
}


def get_mapper(kind: str) -> TransportMapper:
    if kind not in _MAPPERS:
        raise ValueError(f"unknown mapper kind: {kind}")
    return _MAPPERS[kind]


__all__ = [
    "AntigravityCliMapper",
    "ClaudeCodeMapper",
    "CodexMapper",
    "CursorMapper",
    "DroidMapper",
    "HermesMapper",
    "OpenCodeMapper",
    "PiMapper",
    "T3Mapper",
    "TransportMapper",
    "get_mapper",
]
