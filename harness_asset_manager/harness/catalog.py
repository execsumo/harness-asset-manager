from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from harness_asset_manager.env_names import (
    AGY_ROOT_ENV,
    CLAUDE_ROOT_ENV,
    CODEX_ROOT_ENV,
    CURSOR_ROOT_ENV,
    FACTORY_ROOT_ENV,
    HERMES_HOME_ENV,
    HERMES_ROOT_ENV,
    OPENCODE_ROOT_ENV,
    env_get,
)

from .claude_plugins import resolve_claude_plugin_roots
from .contracts import (
    AgentFileBindingProfile,
    CommandFileBindingProfile,
    ConfigSubtreeBindingProfile,
    FamilyKey,
    FileTreeBindingProfile,
    FileTreeDiscoveryRoot,
    HarnessDefinition,
)
from .hermes_profiles import profile_home, profiles_root


def _hermes_home(context) -> Path:
    # Three-way, in order: our own var (with its legacy spelling), then Hermes' own
    # HERMES_HOME, which we do not own and therefore never rename.
    override = env_get(context.env, HERMES_HOME_ENV) or context.env.get("HERMES_HOME")
    return Path(override) if override else context.home / ".hermes"


def _hermes_root(context) -> Path:
    """Resolve the Hermes root directory, distinguishing a root from a named profile.

    If the targeted Hermes home is a named profile (i.e. <root>/profiles/<name>),
    we climb two levels up to find the true root. This mirrors Hermes' own heuristic
    to avoid treating an arbitrary 'profiles' directory segment as a true profiles root.
    """
    home = _hermes_home(context)

    if home.parent.name == "profiles":
        profiles_dir = home.parent
        root_dir = profiles_dir.parent

        if root_dir.name == ".hermes":
            return root_dir
        if (root_dir / "config.yaml").exists() or (root_dir / ".env").exists() or (root_dir / "state.db").exists():
            return root_dir
        if (profiles_dir / ".deleted").is_dir():
            return root_dir

    return home


def _hermes_skills_root(context) -> Path:
    return _hermes_home(context) / "skills"


def _hermes_config_path(context) -> Path:
    return _hermes_home(context) / "config.yaml"


def _hermes_profile_skills_root(context, profile_name: str) -> Path:
    """Resolve a Bot's skills directory from the Hermes root, not HERMES_HOME.

    Hermes changes ``HERMES_HOME`` while running a named profile. Keeping this
    resolver rooted in ``_hermes_root`` avoids nesting a second ``profiles`` tree
    when the HAM process is itself launched from a Bot.
    """
    return profile_home(_hermes_root(context), profile_name) / "skills"


def _resolve_hermes_profile_roots(context) -> tuple[FileTreeDiscoveryRoot, ...]:
    """Discover readable, existing Hermes profile skill roots at scan time."""
    profiles_dir = profiles_root(_hermes_root(context))
    try:
        children = tuple(profiles_dir.iterdir())
    except OSError:
        return ()
    roots: list[FileTreeDiscoveryRoot] = []
    for child in sorted(children, key=lambda path: path.name):
        if child.name.startswith("."):
            continue
        try:
            if not child.is_dir():
                continue
        except OSError:
            continue
        skills_root = child / "skills"
        roots.append(
            FileTreeDiscoveryRoot(
                kind="profile-root",
                scope="canonical",
                label=f"Hermes profile {child.name} skills",
                path_resolver=lambda _context, path=skills_root: path,
                binding_scope=child.name,
            )
        )
    return tuple(roots)


def _factory_home(context) -> Path:
    override = env_get(context.env, FACTORY_ROOT_ENV)
    return Path(override) if override else context.home / ".factory"


def _fx_home(context) -> Path:
    override = context.env.get("FX_HOME")
    return Path(override) if override else context.home / ".fx"


def _fx_context_supported(context) -> bool:
    path = _fx_home(context)
    try:
        return (
            path.is_absolute()
            and path.resolve() not in (Path("/"), context.home.resolve())
            and (not path.exists() or path.is_dir())
        )
    except (OSError, RuntimeError, ValueError):
        return False


def _fx_settings(context) -> Path:
    return _fx_home(context) / "settings.json"


def _fx_skill_roots(context) -> tuple[FileTreeDiscoveryRoot, ...]:
    return tuple(
        FileTreeDiscoveryRoot(
            kind="compat-root",
            scope=scope,
            label=label,
            path_resolver=lambda _context, path=context.home / relative: path,
        )
        for scope, label, relative in (
            ("opencode-compat", "OpenCode skills", ".config/opencode/skills"),
            ("codex-compat", "Codex skills", ".codex/skills"),
            ("claude-compat", "Claude skills", ".claude/skills"),
            ("agents-compat", "Shared agent skills", ".agents/skills"),
            ("claw-compat", "Claw skills", ".claw/skills"),
        )
    )


def _t3_userdata(context) -> Path:
    # T3CODE_HOME is T3 Code's own base-directory override.
    override = context.env.get("T3CODE_HOME")
    return (Path(override) if override else context.home / ".t3") / "userdata"


def _t3_settings(context) -> Path:
    return _t3_userdata(context) / "settings.json"


def _t3_keybindings(context) -> Path:
    return _t3_userdata(context) / "keybindings.json"


# Keys in T3's settings.json that describe this device rather than a preference.
_T3_DEVICE_KEYS = frozenset(
    [
        # Owned by the mcp family.
        "mcpServers",
        # Keyed by this device's project ids.
        "projectSettingsOverrides",
        "projectScriptOverrides",
        "projectAutoPullOverrides",
        "projectAgentBrowserAccessOverrides",
        "codexMcpToolApprovals",
        # This device's identity, paths and SSH hosts.
        "environmentName",
        "environmentIcon",
        "addProjectBaseDirectory",
        "worktreesDirectory",
        "previousWorktreesDirectories",
        "deviceHosts",
        "easDeviceHosts",
        "simlockDeviceHosts",
        # One-time migration and onboarding flags: carrying them would skip
        # the step on a device that has not run it.
        "projectSettingsFolded",
        "providerDisplayNamesMigrated",
        "deviceOnboardingCompleted",
        "githubStarPromptDismissed",
    ]
)


def supported_harness_definitions() -> tuple[HarnessDefinition, ...]:
    return SUPPORTED_HARNESS_DEFINITIONS


def supported_harness_ids() -> tuple[str, ...]:
    return tuple(definition.harness for definition in SUPPORTED_HARNESS_DEFINITIONS)


ProjectFamily = Literal["skills", "agents", "slash_commands", "configs"]
ProjectObservedFamily = Literal["mcp", "hooks"]
ProjectHarness = Literal["claude", "codex"]
PreferenceKey = Literal["showTurnDuration", "spinnerTipsEnabled"]


@dataclass(frozen=True)
class ProjectCapability:
    harness: ProjectHarness
    family: ProjectFamily
    path_template: str
    preference_keys: tuple[PreferenceKey, ...] = ()


# Declared checkout targets. Native loading evidence is a separate release gate.
PROJECT_CAPABILITIES = (
    ProjectCapability("claude", "skills", ".claude/skills/{slug}"),
    ProjectCapability("claude", "agents", ".claude/agents/{slug}.md"),
    ProjectCapability("claude", "slash_commands", ".claude/commands/{slug}.md"),
    ProjectCapability(
        "claude", "configs", ".claude/settings.json", ("showTurnDuration", "spinnerTipsEnabled")
    ),
    ProjectCapability("codex", "skills", ".agents/skills/{slug}"),
)


@dataclass(frozen=True)
class ProjectObservedCapability:
    harness: ProjectHarness
    family: ProjectObservedFamily
    relative_path: str
    config_key: str


# These capabilities are inventory-only; they do not authorize writes or recovery.
PROJECT_OBSERVED_CAPABILITIES = (
    ProjectObservedCapability("claude", "mcp", ".mcp.json", "mcpServers"),
    ProjectObservedCapability("claude", "hooks", ".claude/settings.json", "hooks"),
    ProjectObservedCapability("codex", "mcp", ".codex/config.toml", "mcp_servers"),
    ProjectObservedCapability("codex", "hooks", ".codex/hooks.json", "hooks"),
    ProjectObservedCapability("codex", "hooks", ".codex/config.toml", "hooks"),
)


def mcp_agent_binding_capability(harness: str) -> Literal["inline", "unsupported"]:
    """Whether ``harness`` can carry a true, isolated per-agent MCP server.

    Unknown harness ids default to ``"unsupported"`` too — the same default the
    catalog entries themselves carry, so a caller never has to special-case a
    harness that was removed or renamed.
    """
    return next(
        (
            definition.mcp_agent_binding
            for definition in SUPPORTED_HARNESS_DEFINITIONS
            if definition.harness == harness
        ),
        "unsupported",
    )


def core_harness_ids(family: FamilyKey | None = None) -> tuple[str, ...]:
    """The harnesses this tool is built for — see ``SupportTier``.

    Derived from the catalog rather than listed anywhere else, so promoting or
    demoting a harness is a one-line change in ``SUPPORTED_HARNESS_DEFINITIONS`` and
    the release gates, the coverage ratchet, and the docs follow.
    """
    return tuple(
        definition.harness for definition in SUPPORTED_HARNESS_DEFINITIONS
        if definition.is_core or (family is not None and definition.family_support_tiers and definition.family_support_tiers.get(family) == "core")
    )


def harness_definitions_for_family(family: FamilyKey) -> tuple[HarnessDefinition, ...]:
    return tuple(
        definition for definition in SUPPORTED_HARNESS_DEFINITIONS if definition.supports_family(family)
    )


SUPPORTED_HARNESS_DEFINITIONS: tuple[HarnessDefinition, ...] = (
    HarnessDefinition(
        harness="claude",
        label="Claude",
        logo_key="claude",
        install_probe="claude",
        support_tier="core",
        mcp_agent_binding="inline",
        bindings={
            "configs": ConfigSubtreeBindingProfile(
                config_path_resolver=lambda context: context.home / ".claude" / "settings.json",
                file_format="json",
                subtree_path=(),
                exclusion_keys=frozenset(["permissions", "hooks", "mcpServers"]),
            ),
            "skills": FileTreeBindingProfile(
                managed_env=CLAUDE_ROOT_ENV,
                managed_default=lambda context: context.home / ".claude" / "skills",
                dynamic_roots_resolver=resolve_claude_plugin_roots,
            ),
            "mcp": ConfigSubtreeBindingProfile(
                config_path_resolver=lambda context: context.home / ".claude.json",
                file_format="json",
                subtree_path=("mcpServers",),
                discovery_subtree_path_resolvers=(
                    lambda context: ("projects", str(context.home), "mcpServers"),
                    lambda context: ("projects", str(context.home.resolve()), "mcpServers"),
                ),
                codec="claude-code",
            ),
            "hooks": ConfigSubtreeBindingProfile(
                config_path_resolver=lambda context: context.home / ".claude" / "settings.json",
                file_format="json",
                subtree_path=("hooks",),
                codec="claude-code-hooks",
            ),
            "permissions": ConfigSubtreeBindingProfile(
                config_path_resolver=lambda context: context.home / ".claude" / "settings.json",
                file_format="json",
                subtree_path=("permissions",),
                codec="claude-code-permissions",
            ),
            "agents": AgentFileBindingProfile(
                root_path_resolver=lambda context: context.home / ".claude",
                output_dir_resolver=lambda context: context.home / ".claude" / "agents",
                docs_url="https://code.claude.com/docs/en/sub-agents",
            ),
            "slash_commands": CommandFileBindingProfile(
                root_path_resolver=lambda context: context.home / ".claude",
                output_dir_resolver=lambda context: context.home / ".claude" / "commands",
                invocation_prefix="/",
                render_format="frontmatter_markdown",
                scope="global",
                docs_url="https://code.claude.com/docs/en/slash-commands",
                file_glob="*.md",
                supports_frontmatter=True,
                support_note="Claude Code has merged custom commands into skills, while existing .claude/commands files remain supported.",
            ),
        },
    ),
    HarnessDefinition(
        harness="codex",
        label="Codex",
        logo_key="codex",
        install_probe="codex",
        support_tier="core",
        mcp_agent_binding="inline",
        bindings={
            "configs": ConfigSubtreeBindingProfile(
                config_path_resolver=lambda context: context.home / ".codex" / "config.toml",
                file_format="toml",
                subtree_path=(),
                exclusion_keys=frozenset(["mcp_servers", "hooks", "permissions", "features"]),
            ),
            "skills": FileTreeBindingProfile(
                managed_env=CODEX_ROOT_ENV,
                managed_default=lambda context: context.home / ".agents" / "skills",
                discovery_roots=(
                    FileTreeDiscoveryRoot(
                        kind="admin-root",
                        scope="admin",
                        label="Admin skills root",
                        path_resolver=lambda _context: Path("/etc/codex/skills"),
                    ),
                    FileTreeDiscoveryRoot(
                        kind="legacy-root",
                        scope="legacy",
                        label="Legacy import root",
                        path_resolver=lambda context: context.home / ".codex" / "skills",
                    ),
                ),
            ),
            "mcp": ConfigSubtreeBindingProfile(
                config_path_resolver=lambda context: context.home / ".codex" / "config.toml",
                file_format="toml",
                subtree_path=("mcp_servers",),
                codec="codex",
            ),
            "hooks": ConfigSubtreeBindingProfile(
                config_path_resolver=lambda context: context.home / ".codex" / "config.toml",
                file_format="toml",
                subtree_path=("hooks",),
                codec="codex-hooks",
            ),
            "permissions": ConfigSubtreeBindingProfile(
                config_path_resolver=lambda context: context.home / ".codex" / "config.toml",
                file_format="toml",
                subtree_path=("permissions",),
                codec="codex-permissions",
            ),
            "agents": AgentFileBindingProfile(
                root_path_resolver=lambda context: context.home / ".codex",
                output_dir_resolver=lambda context: context.home / ".codex" / "agents",
                file_glob="*.toml",
                render_format="codex_toml",
                docs_url="https://developers.openai.com/codex/subagents",
            ),
            "slash_commands": CommandFileBindingProfile(
                root_path_resolver=lambda context: context.home / ".codex",
                output_dir_resolver=lambda context: context.home / ".codex" / "prompts",
                invocation_prefix="/prompts:",
                render_format="frontmatter_markdown",
                scope="global",
                docs_url="https://developers.openai.com/codex/custom-prompts",
                file_glob="*.md",
                supports_frontmatter=True,
                support_note="Codex custom prompts are deprecated in favor of skills, but this prompt directory remains verified for slash-command compatibility.",
            ),
        },
    ),
    HarnessDefinition(
        harness="pi",
        label="Pi",
        logo_key="pi",
        install_probe=("pi", "pi-bolt"),
        support_tier="best_effort",
        bindings={
            # Pi's user-level settings file. ``skills`` and ``prompts`` are path
            # lists that the skills and slash-command families already own here,
            # and ``trackingId`` is a per-install analytics UUID, so none of the
            # three are portable preferences.
            "configs": ConfigSubtreeBindingProfile(
                config_path_resolver=lambda context: context.home / ".pi" / "agent" / "settings.json",
                file_format="json",
                subtree_path=(),
                exclusion_keys=frozenset(["skills", "prompts", "trackingId"]),
            ),
            "mcp": ConfigSubtreeBindingProfile(
                config_path_resolver=lambda context: context.home / ".pi" / "agent" / "mcp.json",
                file_format="json",
                subtree_path=("mcpServers",),
                codec="pi",
            ),
            # Pi's global resource directory is ~/.pi/agent. Skills are loaded
            # from its skills subdirectory using the Agent Skills format.
            "skills": FileTreeBindingProfile(
                managed_default=lambda context: context.home / ".pi" / "agent" / "skills",
            ),
            # Pi's subagent extension discovers user agents from this directory.
            "agents": AgentFileBindingProfile(
                root_path_resolver=lambda context: context.home / ".pi" / "agent",
                output_dir_resolver=lambda context: context.home / ".pi" / "agent" / "agents",
                docs_url="https://pi.dev/docs/extensions",
            ),
            # Pi calls these prompt templates; they are invoked as /<name>.
            "slash_commands": CommandFileBindingProfile(
                root_path_resolver=lambda context: context.home / ".pi" / "agent",
                output_dir_resolver=lambda context: context.home / ".pi" / "agent" / "prompts",
                invocation_prefix="/",
                render_format="frontmatter_markdown",
                scope="global",
                docs_url="https://pi.dev/docs/prompt-templates",
                file_glob="*.md",
                supports_frontmatter=True,
            ),
        },
    ),
    HarnessDefinition(
        harness="agy",
        label="Antigravity",
        logo_key="agy",
        install_probe="agy",
        support_tier="core",
        bindings={
            "configs": ConfigSubtreeBindingProfile(
                config_path_resolver=lambda context: context.home / ".gemini" / "antigravity-cli" / "settings.json",
                file_format="json",
                subtree_path=(),
                exclusion_keys=frozenset(["permissions", "toolPermission"]),
            ),
            "skills": FileTreeBindingProfile(
                managed_env=AGY_ROOT_ENV,
                managed_default=lambda context: context.home / ".gemini" / "antigravity-cli" / "skills",
                discovery_roots=(
                    FileTreeDiscoveryRoot(
                        kind="compat-root",
                        scope="agents-compat",
                        label="Agents compatibility root",
                        path_resolver=lambda context: context.home / ".agents" / "skills",
                    ),
                    FileTreeDiscoveryRoot(
                        kind="legacy-root",
                        scope="legacy",
                        label="Legacy import root",
                        path_resolver=lambda context: context.home / ".gemini" / "skills",
                    ),
                ),
            ),
            # Verified by probe: `agy agents` lists definitions dropped in
            # ~/.gemini/antigravity-cli/agents (and ~/.gemini/agents), and follows symlinks.
            "agents": AgentFileBindingProfile(
                root_path_resolver=lambda context: context.home / ".gemini" / "antigravity-cli",
                output_dir_resolver=lambda context: context.home
                / ".gemini"
                / "antigravity-cli"
                / "agents",
            ),
            "mcp": ConfigSubtreeBindingProfile(
                config_path_resolver=lambda context: context.home / ".gemini" / "config" / "mcp_config.json",
                discovery_config_path_resolvers=(
                    lambda context: context.home / ".gemini" / "antigravity-cli" / "mcp_config.json",
                    lambda context: context.home / ".gemini" / "antigravity" / "mcp_config.json",
                    lambda context: context.home / ".gemini" / "antigravity-ide" / "mcp_config.json",
                ),
                file_format="json",
                subtree_path=("mcpServers",),
                codec="antigravity-cli",
            ),
            "hooks": ConfigSubtreeBindingProfile(
                config_path_resolver=lambda context: context.home / ".gemini" / "config" / "hooks.json",
                discovery_config_path_resolvers=(
                    lambda context: context.home / ".gemini" / "antigravity-cli" / "hooks.json",
                    lambda context: context.home / ".gemini" / "antigravity" / "hooks.json",
                    lambda context: context.home / ".gemini" / "antigravity-ide" / "hooks.json",
                    lambda context: context.home / ".agents" / "hooks.json",
                ),
                file_format="json",
                subtree_path=(),
                codec="antigravity-hooks",
            ),
            "permissions": ConfigSubtreeBindingProfile(
                config_path_resolver=lambda context: context.home / ".gemini" / "antigravity-cli" / "settings.json",
                file_format="json",
                subtree_path=("permissions",),
                codec="antigravity-permissions",
            ),
            "slash_commands": CommandFileBindingProfile(
                root_path_resolver=lambda context: context.home / ".gemini" / "antigravity-cli",
                output_dir_resolver=lambda context: context.home
                / ".gemini"
                / "antigravity-cli"
                / "commands",
                invocation_prefix="/",
                render_format="frontmatter_markdown",
                scope="global",
                docs_url="https://antigravity.google/docs/cli/reference",
                file_glob="*.md",
                supports_frontmatter=True,
            ),
        },
    ),
    HarnessDefinition(
        harness="cursor",
        label="Cursor",
        logo_key="cursor",
        install_probe="cursor-agent",
        support_tier="core",
        bindings={
            "configs": ConfigSubtreeBindingProfile(
                config_path_resolver=lambda context: context.home / ".cursor" / "cli-config.json",
                file_format="json",
                subtree_path=(),
                exclusion_keys=frozenset(["permissions", "approvalMode"]),
            ),
            "skills": FileTreeBindingProfile(
                managed_env=CURSOR_ROOT_ENV,
                managed_default=lambda context: context.home / ".cursor" / "skills",
                availability="cli_or_app",
                app_probe_paths=(
                    lambda _context: Path("/Applications/Cursor.app"),
                    lambda context: context.home / "Applications" / "Cursor.app",
                ),
            ),
            "mcp": ConfigSubtreeBindingProfile(
                config_path_resolver=lambda context: context.home / ".cursor" / "mcp.json",
                file_format="json",
                subtree_path=("mcpServers",),
                codec="cursor",
            ),
            "hooks": ConfigSubtreeBindingProfile(
                config_path_resolver=lambda context: context.home / ".cursor" / "hooks.json",
                file_format="json",
                subtree_path=("hooks",),
                codec="cursor-hooks",
            ),
            "permissions": ConfigSubtreeBindingProfile(
                config_path_resolver=lambda context: context.home / ".cursor" / "cli-config.json",
                file_format="json",
                subtree_path=("permissions",),
                codec="cursor-permissions",
            ),
            "agents": AgentFileBindingProfile(
                root_path_resolver=lambda context: context.home / ".cursor",
                output_dir_resolver=lambda context: context.home / ".cursor" / "agents",
                docs_url="https://cursor.com/docs/subagents",
                availability="cli_or_app",
            ),
            "slash_commands": CommandFileBindingProfile(
                root_path_resolver=lambda context: context.home / ".cursor",
                output_dir_resolver=lambda context: context.home / ".cursor" / "commands",
                invocation_prefix="/",
                render_format="cursor_plaintext",
                scope="global",
                docs_url="https://cursor.com/changelog/1-6",
                file_glob="*.md",
                supports_frontmatter=False,
                support_note="Cursor slash command support is verified locally; current public docs emphasize skills while older command files remain supported in practice.",
            ),
        },
    ),
    HarnessDefinition(
        harness="opencode",
        label="OpenCode",
        logo_key="opencode",
        install_probe="opencode",
        support_tier="best_effort",
        bindings={
            # OpenCode keeps every family in one document, so the exclusions have to
            # name OpenCode's own keys: servers live under ``mcp`` (not the Claude
            # spelling ``mcpServers``) and hooks under ``experimental.hook``.
            # ``exclusion_keys`` is top-level only, so the whole ``experimental``
            # block is withheld rather than letting the hooks leak into preferences.
            "configs": ConfigSubtreeBindingProfile(
                config_path_resolver=lambda context: context.home / ".opencode" / "opencode.jsonc",
                file_format="jsonc",
                subtree_path=(),
                exclusion_keys=frozenset(["mcp", "experimental"]),
            ),
            "skills": FileTreeBindingProfile(
                managed_env=OPENCODE_ROOT_ENV,
                managed_default=lambda context: context.xdg_config_home / "opencode" / "skills",
                availability="cli",
                discovery_roots=(
                    FileTreeDiscoveryRoot(
                        kind="compat-root",
                        scope="claude-compat",
                        label="Claude compatibility root",
                        path_resolver=lambda context: context.home / ".claude" / "skills",
                    ),
                    FileTreeDiscoveryRoot(
                        kind="compat-root",
                        scope="agents-compat",
                        label="Agents compatibility root",
                        path_resolver=lambda context: context.home / ".agents" / "skills",
                    ),
                ),
            ),
            "mcp": ConfigSubtreeBindingProfile(
                config_path_resolver=lambda context: context.home / ".opencode" / "opencode.jsonc",
                discovery_config_path_resolvers=(
                    lambda context: context.xdg_config_home / "opencode" / "opencode.json",
                ),
                source_install_config_path_resolvers=(
                    lambda context: context.home / ".opencode" / "opencode.jsonc",
                ),
                file_format="jsonc",
                subtree_path=("mcp",),
                codec="opencode",
            ),
            "hooks": ConfigSubtreeBindingProfile(
                config_path_resolver=lambda context: context.home / ".opencode" / "opencode.jsonc",
                discovery_config_path_resolvers=(
                    lambda context: context.xdg_config_home / "opencode" / "opencode.json",
                ),
                file_format="jsonc",
                subtree_path=("experimental", "hook"),
                codec="opencode-hooks",
            ),
            "agents": AgentFileBindingProfile(
                root_path_resolver=lambda context: context.xdg_config_home / "opencode",
                output_dir_resolver=lambda context: context.xdg_config_home / "opencode" / "agents",
                docs_url="https://opencode.ai/docs/agents/",
            ),
            "slash_commands": CommandFileBindingProfile(
                root_path_resolver=lambda context: context.xdg_config_home / "opencode",
                output_dir_resolver=lambda context: context.xdg_config_home / "opencode" / "commands",
                invocation_prefix="/",
                render_format="frontmatter_markdown",
                scope="global",
                docs_url="https://opencode.ai/docs/commands/",
                file_glob="*.md",
                supports_frontmatter=True,
            ),
        },
    ),
    HarnessDefinition(
        harness="fx",
        label="fx",
        logo_key="fx",
        install_probe="fx",
        context_supported=_fx_context_supported,
        bindings={
            "configs": ConfigSubtreeBindingProfile(
                config_path_resolver=_fx_settings,
                exclusion_keys=frozenset({
                    "credential_source", "experimental", "hooks", "mcpServers", "permission",
                    "permission_mode", "provider", "providers", "sandbox",
                    "skill_symlink_authorities", "workspaces", "yolo_acknowledged",
                }),
            ),
            "skills": FileTreeBindingProfile(
                managed_default=lambda context: _fx_home(context) / "skills",
                dynamic_roots_resolver=_fx_skill_roots,
                materialized=True,
            ),
            "mcp": ConfigSubtreeBindingProfile(
                config_path_resolver=lambda context: _fx_home(context) / "mcp.json",
                subtree_path=("mcpServers",),
                codec="fx",
            ),
            "hooks": ConfigSubtreeBindingProfile(
                config_path_resolver=lambda context: _fx_home(context) / "hooks.json",
                subtree_path=("hooks",),
                codec="fx-hooks",
            ),
            "permissions": ConfigSubtreeBindingProfile(
                config_path_resolver=_fx_settings,
                subtree_path=("permission",),
                codec="fx-permissions",
            ),
            "agents": AgentFileBindingProfile(
                root_path_resolver=_fx_home,
                output_dir_resolver=lambda context: _fx_home(context) / "agents",
                file_glob="*/profile.json",
                render_format="fx_profile",
                docs_url="https://fx.sh/docs/configure-fx/agent-profiles",
            ),
            # fx's slash menu is built-in. User prompts go in Skills and use $name.
        },
    ),
    HarnessDefinition(
        harness="droid",
        label="Factory Droid",
        logo_key=None,
        install_probe="droid",
        support_tier="best_effort",
        bindings={
            # Droid's personal settings file. Hooks are written into this file as
            # well as ~/.factory/hooks.json, and commandAllowlist/Denylist/Blocklist
            # are the command policy docs/factory-droid.md deliberately leaves to the
            # permissions family — neither is a portable preference.
            "configs": ConfigSubtreeBindingProfile(
                config_path_resolver=lambda context: _factory_home(context) / "settings.json",
                file_format="json",
                subtree_path=(),
                exclusion_keys=frozenset(
                    [
                        "mcpServers",
                        "hooks",
                        "commandAllowlist",
                        "commandDenylist",
                        "commandBlocklist",
                    ]
                ),
            ),
            "skills": FileTreeBindingProfile(
                managed_env=FACTORY_ROOT_ENV,
                managed_default=lambda context: _factory_home(context) / "skills",
            ),
            "mcp": ConfigSubtreeBindingProfile(
                config_path_resolver=lambda context: _factory_home(context) / "mcp.json",
                file_format="json",
                subtree_path=("mcpServers",),
                codec="droid",
            ),
            "agents": AgentFileBindingProfile(
                root_path_resolver=_factory_home,
                output_dir_resolver=lambda context: _factory_home(context) / "droids",
                docs_url="https://docs.factory.ai/harness/subagents.md",
            ),
            "slash_commands": CommandFileBindingProfile(
                root_path_resolver=_factory_home,
                output_dir_resolver=lambda context: _factory_home(context) / "commands",
                invocation_prefix="/",
                render_format="frontmatter_markdown",
                scope="global",
                docs_url="https://docs.factory.ai/harness/custom-slash-commands.md",
                file_glob="*.md",
                supports_frontmatter=True,
            ),
        },
    ),
    HarnessDefinition(
        harness="t3",
        label="T3 Code",
        logo_key=None,
        install_probe="t3",
        install_path_resolvers=(_t3_userdata,),
        support_tier="best_effort",
        bindings={
            "configs": ConfigSubtreeBindingProfile(
                config_path_resolver=_t3_settings,
                file_format="json",
                subtree_path=(),
                exclusion_keys=_T3_DEVICE_KEYS,
                companion_documents=(("keybindings.json", _t3_keybindings),),
            ),
            "mcp": ConfigSubtreeBindingProfile(
                config_path_resolver=_t3_settings,
                file_format="json",
                subtree_path=("mcpServers",),
                codec="t3",
            ),
        },
    ),
    HarnessDefinition(
        harness="hermes",
        label="Hermes Agent",
        logo_key="hermes",
        install_probe="hermes",
        support_tier="best_effort",
        family_support_tiers={"skills": "core"},
        bindings={
            "configs": ConfigSubtreeBindingProfile(
                config_path_resolver=_hermes_config_path,
                file_format="yaml",
                subtree_path=(),
                exclusion_keys=frozenset(["mcp_servers"]),
            ),
            "skills": FileTreeBindingProfile(
                managed_env=HERMES_ROOT_ENV,
                managed_default=_hermes_skills_root,
                layout="categorized",
                default_category="harnessam",
                dynamic_roots_resolver=_resolve_hermes_profile_roots,
                scoped_root_resolver=_hermes_profile_skills_root,
            ),
            "mcp": ConfigSubtreeBindingProfile(
                config_path_resolver=_hermes_config_path,
                file_format="yaml",
                subtree_path=("mcp_servers",),
                codec="hermes",
            ),
            # Hermes does not currently document a native static-agent loader, but HAM
            # can maintain the conventional directory for separate Hermes-side support
            # (or other tooling) through the same Markdown symlink/adoption workflow.
            "agents": AgentFileBindingProfile(
                root_path_resolver=_hermes_home,
                output_dir_resolver=lambda context: _hermes_home(context) / "agents",
                docs_url="https://hermes-agent.nousresearch.com/docs/user-guide/features/delegation",
            ),
            "slash_commands": CommandFileBindingProfile(
                root_path_resolver=_hermes_home,
                output_dir_resolver=lambda context: _hermes_home(context) / "commands",
                invocation_prefix="/",
                render_format="frontmatter_markdown",
                scope="global",
                docs_url="",
                file_glob="*.md",
                supports_frontmatter=True,
                # Provisional (RECOMMENDATIONS.md §1.3): the ~/.hermes/commands
                # convention is an unverified assumption and the adapters have never
                # run against a real Hermes install. Surface that so users do not
                # trust unverified writes.
                support_note=(
                    "Provisional: Hermes slash-command conventions are unverified "
                    "against a real Hermes install; writes may not take effect."
                ),
            ),
        },
    ),
)


__all__ = [
    "SUPPORTED_HARNESS_DEFINITIONS",
    "core_harness_ids",
    "harness_definitions_for_family",
    "mcp_agent_binding_capability",
    "supported_harness_definitions",
    "supported_harness_ids",
]
