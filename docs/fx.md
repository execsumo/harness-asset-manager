# fx support

Harness Asset Manager (HAM) supports the personal/global profile of [fx](https://fx.sh/docs), with best-effort coverage verified against fx 0.0.20. HAM detects `fx` on its `PATH` and uses `~/.fx` unless its process has an absolute `FX_HOME`. If `FX_HOME` is invalid, HAM does not fall back to the default profile.

| Asset | Native location under the fx profile | HAM behavior |
|---|---|---|
| Configs | `settings.json` | Capture portable preferences and merge them back without replacing permissions, provider definitions, workspace overrides, hook flags, or skill symlink authorities. |
| Skills | `skills/<name>/SKILL.md` and package files | Install real directory copies. Discover skills in the compatible user roots below without modifying those roots. |
| Agents | `agents/<name>/profile.json` and `prompt.md` | Install or adopt an fx profile with a separate Markdown prompt. |
| MCP | `mcp.json`, under `mcpServers` | Manage stdio and Streamable HTTP entries. Legacy SSE is unsupported. |
| Hooks | `hooks.json` | Manage compatible command hooks. fx 0.0.20 requires `experimental.hooks` and approval of the hook file. Editing the file requires approval again; HAM changes neither the flag nor trust. |
| Permissions | `settings.json`, under `permission` | Manage patterned shell, file read/write, and web denies. Leave execution mode, allow/ask rules, and workspace overrides alone. |
| Slash Commands | None | fx has built-in commands, not a custom command-file loader. Put reusable prompts in Skills and invoke them with `$name`. |

### Skills and profiles

fx also reads `~/.config/opencode/skills`, `~/.codex/skills`, `~/.claude/skills`, `~/.agents/skills`, and `~/.claw/skills`. HAM shows those as compatibility sightings; disabling an fx skill does not remove them. fx only follows skill links in those roots when they resolve within your home or a configured `skill_symlink_authorities` directory. Avoid installing a second copy of a skill already visible to fx: when several skills share a name, `$name` does not select one. See [fx skill discovery](https://fx.sh/docs/capabilities/skills#discovery-roots).

The native fx skills root does not follow symlinked skill packages. For native skills and agent profiles, HAM records the content of the installed copy and refuses to overwrite or remove a locally edited copy. Re-enable a clean binding to apply changes from the store; stopping management leaves the native copy in place. Profile names follow fx's rules: lowercase letters, digits, hyphens or underscores, at most 64 characters, with `main` reserved. The store's `fxProfile` metadata carries native options such as `tools`, `mcp_servers`, `permission_mode`, and `prompt`. HAM maps common portable tool names and refuses unknown names rather than inferring access. An fx MCP allowlist selects already configured servers; it does not install private per-agent MCP servers.

### Scope and precedence

HAM does not manage fx repository assets or `AGENTS.md`. fx loads `.fx.json` as project defaults, then applies personal settings and per-workspace entries; environment variables and CLI options can override them. Project MCP uses `.mcp.json` and fx's own trust workflow. Project profiles, hooks, and skills are outside HAM's global write paths. If you opt into fx's `claude_settings` hook compatibility, HAM leaves those Claude settings alone from its fx binding. See fx's [configuration](https://fx.sh/docs/configure-fx/configuration), [agent profiles](https://fx.sh/docs/configure-fx/agent-profiles), and [MCP](https://fx.sh/docs/capabilities/mcp) references.

Permission patterns use fx's [last-match-wins wildcard syntax](https://fx.sh/docs/configure-fx/permissions#persistent-rules), for example `git push *`. File read denies target `read_file`, not `grep_files` or `glob_files`. Workspace rules replace global rules, and `full-access` bypasses them. HAM never changes the mode to make a deny take effect.
