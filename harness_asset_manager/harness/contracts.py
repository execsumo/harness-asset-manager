from __future__ import annotations

import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Literal, Mapping, TypeAlias

from harness_asset_manager.env_names import env_get

from .resolution import ResolutionContext

FamilyKey = Literal["skills", "mcp", "slash_commands", "hooks", "permissions", "agents", "configs"]

#: How much support a harness is committed to, which is a statement about *our*
#: investment rather than a property of the harness itself.
#:
#: - ``core`` — the harnesses this tool is actually built for. Every family the harness
#:   can support is implemented or verifiably impossible, behaviour is checked against a
#:   live CLI with the evidence recorded in ``handoff.md``, and a gap blocks a release.
#: - ``best_effort`` — kept working, not invested in. May ship on documented assumptions
#:   carrying a ``support_note``; bugs are fixed when someone hits them. Never blocks a
#:   release.
#:
#: Declared once per harness in ``catalog.py`` and derived from everywhere else, the same
#: way column ordering already is. See ``docs`` in ``README.md`` under Supported harnesses.
SupportTier = Literal["core", "best_effort"]
AgentRenderFormat = Literal["markdown", "codex_toml", "fx_profile"]
CommandFileRenderFormat = Literal["frontmatter_markdown", "cursor_plaintext"]
CommandFileScope = Literal["global", "project"]
FileTreeAvailability = Literal["cli", "cli_or_app"]
FileTreeLayout = Literal["flat", "categorized"]
InstallProbe: TypeAlias = str | tuple[str, ...]
PathResolver = Callable[[ResolutionContext], Path]
ScopedPathResolver = Callable[[ResolutionContext, str], Path]
SubtreePath: TypeAlias = tuple[str, ...]
SubtreePathResolver = Callable[[ResolutionContext], SubtreePath]


def is_cli_available(probe: InstallProbe, *, path: str | None) -> bool:
    executables = (probe,) if isinstance(probe, str) else probe
    return any(shutil.which(executable, path=path) is not None for executable in executables)


@dataclass(frozen=True)
class FileTreeDiscoveryRoot:
    kind: str
    scope: str
    label: str
    path_resolver: PathResolver
    locator_prefix: str = ""
    binding_scope: str | None = None


DynamicDiscoveryRootsResolver: TypeAlias = Callable[[ResolutionContext], tuple[FileTreeDiscoveryRoot, ...]]


@dataclass(frozen=True)
class FileTreeBindingProfile:
    shape: Literal["file-tree"] = "file-tree"
    managed_env: str | None = None
    managed_default: PathResolver | None = None
    discovery_roots: tuple[FileTreeDiscoveryRoot, ...] = ()
    availability: FileTreeAvailability = "cli"
    app_probe_paths: tuple[PathResolver, ...] = ()
    layout: FileTreeLayout = "flat"
    default_category: str | None = None
    dynamic_roots_resolver: DynamicDiscoveryRootsResolver | None = None
    scoped_root_resolver: ScopedPathResolver | None = None
    materialized: bool = False

    def resolve_managed_root(self, context: ResolutionContext) -> Path:
        if self.managed_default is None:
            raise ValueError("file-tree binding profile is missing a managed_default resolver")
        if self.managed_env:
            override = env_get(context.env, self.managed_env)
            if override:
                return Path(override)
        return self.managed_default(context)

    def resolve_scoped_root(self, context: ResolutionContext, scope: str) -> Path:
        if self.scoped_root_resolver is None:
            raise ValueError("file-tree binding profile does not support scoped bindings")
        return self.scoped_root_resolver(context, scope)


@dataclass(frozen=True)
class ConfigSubtreeBindingProfile:
    shape: Literal["config-subtree"] = "config-subtree"
    config_path_resolver: PathResolver | None = None
    discovery_config_path_resolvers: tuple[PathResolver, ...] = ()
    source_install_config_path_resolvers: tuple[PathResolver, ...] = ()
    #: Must stay in step with ``config_document.CONFIG_FILE_FORMATS``, which owns the
    #: parse/serialize pair for each of these. Pinned by ``ConfigFileFormatParityTests``.
    file_format: Literal["json", "jsonc", "toml", "yaml"] = "json"
    subtree_path: SubtreePath = ()
    exclusion_keys: frozenset[str] = frozenset()
    discovery_subtree_path_resolvers: tuple[SubtreePathResolver, ...] = ()
    codec: str = "default"
    #: ``configs`` only: further JSON documents that hold preferences beside the main
    #: config file, as ``(preference key, path)``. Each travels whole under its key.
    companion_documents: tuple[tuple[str, PathResolver], ...] = ()
    capability_probe: str | None = None
    capability_unavailable_reason: str | None = None

    def resolve_config_path(self, context: ResolutionContext) -> Path:
        if self.config_path_resolver is None:
            raise ValueError("config-subtree binding profile is missing a config_path_resolver")
        return self.config_path_resolver(context)

    def resolve_discovery_config_paths(self, context: ResolutionContext) -> tuple[Path, ...]:
        if self.config_path_resolver is None:
            raise ValueError("config-subtree binding profile is missing a config_path_resolver")
        paths = [self.config_path_resolver(context)]
        paths.extend(resolver(context) for resolver in self.discovery_config_path_resolvers)
        paths.extend(resolver(context) for resolver in self.source_install_config_path_resolvers)
        return tuple(_dedupe_paths(paths))

    def resolve_discovery_subtree_paths(self, context: ResolutionContext) -> tuple[SubtreePath, ...]:
        paths = [self.subtree_path]
        paths.extend(resolver(context) for resolver in self.discovery_subtree_path_resolvers)
        return tuple(_dedupe_subtree_paths(paths))


@dataclass(frozen=True)
class CommandFileBindingProfile:
    shape: Literal["command-file"] = "command-file"
    root_path_resolver: PathResolver | None = None
    output_dir_resolver: PathResolver | None = None
    invocation_prefix: str = "/"
    render_format: CommandFileRenderFormat = "frontmatter_markdown"
    scope: CommandFileScope = "global"
    docs_url: str = ""
    file_glob: str = "*.md"
    supports_frontmatter: bool = True
    support_note: str | None = None

    def resolve_root_path(self, context: ResolutionContext) -> Path:
        if self.root_path_resolver is None:
            raise ValueError("command-file binding profile is missing a root_path_resolver")
        return self.root_path_resolver(context)

    def resolve_output_dir(self, context: ResolutionContext) -> Path:
        if self.output_dir_resolver is None:
            raise ValueError("command-file binding profile is missing an output_dir_resolver")
        return self.output_dir_resolver(context)


@dataclass(frozen=True)
class AgentFileBindingProfile:
    """Subagent definitions as flat files in a harness-owned directory.

    Distinct from ``FileTreeBindingProfile`` (directory-shaped, for ``<slug>/SKILL.md``)
    and from ``CommandFileBindingProfile`` (carries invocation/render concerns agents
    do not have).

    Two ownership models, driven by ``render_format``:

    - ``markdown`` — the harness reads the same frontmatter+body format the store
      holds, so Harness Asset Manager owns an entry by **symlinking** it into ``output_dir``.
      Verified against live CLIs for Claude and Antigravity.
    - ``codex_toml`` — Codex needs TOML with different keys, so a symlinked ``.md``
      is meaningless. Harness Asset Manager renders a real file and marks it as generated.
      Marker-owned files carry no drift detection: re-enabling overwrites local edits.

    ``unavailable_reason`` marks a harness that has no agent-definition file format at
    all. It still gets a column — parity with the other families — but every cell
    reports ``unsupported`` with this text, rather than being silently omitted.
    """

    shape: Literal["agent-file"] = "agent-file"
    root_path_resolver: PathResolver | None = None
    output_dir_resolver: PathResolver | None = None
    file_glob: str = "*.md"
    render_format: AgentRenderFormat = "markdown"
    docs_url: str = ""
    availability: FileTreeAvailability = "cli"
    unavailable_reason: str | None = None

    def resolve_root_path(self, context: ResolutionContext) -> Path:
        if self.root_path_resolver is None:
            raise ValueError("agent-file binding profile is missing a root_path_resolver")
        return self.root_path_resolver(context)

    def resolve_output_dir(self, context: ResolutionContext) -> Path:
        if self.output_dir_resolver is None:
            raise ValueError("agent-file binding profile is missing an output_dir_resolver")
        return self.output_dir_resolver(context)


def _dedupe_subtree_paths(paths: list[SubtreePath]) -> list[SubtreePath]:
    seen: set[SubtreePath] = set()
    result: list[SubtreePath] = []
    for path in paths:
        if not path or path in seen:
            continue
        seen.add(path)
        result.append(path)
    return result


def _dedupe_paths(paths: list[Path]) -> list[Path]:
    seen: set[Path] = set()
    result: list[Path] = []
    for path in paths:
        if path in seen:
            continue
        seen.add(path)
        result.append(path)
    return result


BindingProfile: TypeAlias = (
    FileTreeBindingProfile
    | ConfigSubtreeBindingProfile
    | CommandFileBindingProfile
    | AgentFileBindingProfile
)


@dataclass(frozen=True)
class HarnessDefinition:
    harness: str
    label: str
    logo_key: str | None
    install_probe: InstallProbe
    support_tier: SupportTier = "best_effort"
    family_support_tiers: Mapping[FamilyKey, SupportTier] = field(default_factory=dict)
    bindings: Mapping[FamilyKey, BindingProfile] = field(default_factory=dict)
    # Whether a subagent on this harness can carry its own inline, isolated MCP
    # server definition (connects on subagent start, disconnects on end, invisible
    # to the main session) rather than only a harness-wide main-session server.
    # Verified from upstream docs, dated 2026-10-07: Claude Code and Codex both
    # support this; every other harness defaults to "unsupported" here because no
    # harness besides those two has documented, verified per-agent MCP isolation —
    # binding a server "to an agent" on an unsupported harness must fall back to
    # the existing harness-level enable path instead of claiming isolation that
    # does not exist.
    mcp_agent_binding: Literal["inline", "unsupported"] = "unsupported"
    context_supported: Callable[[ResolutionContext], bool] | None = None
    # Files whose presence also proves an install, for a harness that can run without
    # its CLI on PATH (a desktop app).
    install_path_resolvers: tuple[PathResolver, ...] = ()

    def is_installed(self, context: ResolutionContext) -> bool:
        if is_cli_available(self.install_probe, path=context.env.get("PATH")):
            return True
        return any(resolver(context).exists() for resolver in self.install_path_resolvers)

    def supports_context(self, context: ResolutionContext) -> bool:
        return self.context_supported is None or self.context_supported(context)

    def supports_family(self, family: FamilyKey) -> bool:
        return family in self.bindings

    def binding_for(self, family: FamilyKey) -> BindingProfile | None:
        return self.bindings.get(family)

    def support_tier_for(self, family: FamilyKey) -> SupportTier:
        return self.family_support_tiers.get(family, self.support_tier)

    def is_core_for(self, family: FamilyKey) -> bool:
        return self.support_tier_for(family) == "core"

    @property
    def is_core(self) -> bool:
        return self.support_tier == "core"


@dataclass(frozen=True)
class HarnessStatus:
    harness: str
    label: str
    logo_key: str | None
    installed: bool
    managed_location: Path | None = None


__all__ = [
    "AgentFileBindingProfile",
    "AgentRenderFormat",
    "BindingProfile",
    "CommandFileScope",
    "CommandFileBindingProfile",
    "CommandFileRenderFormat",
    "ConfigSubtreeBindingProfile",
    "DynamicDiscoveryRootsResolver",
    "FamilyKey",
    "FileTreeAvailability",
    "FileTreeLayout",
    "FileTreeBindingProfile",
    "FileTreeDiscoveryRoot",
    "HarnessDefinition",
    "HarnessStatus",
    "InstallProbe",
    "PathResolver",
    "SubtreePath",
    "SubtreePathResolver",
    "SupportTier",
    "is_cli_available",
]
