# T3 Code support

Support tier: **best effort**. Schema and behaviour were read from the T3 Code 0.1.18 server
binary and a live `~/.t3/userdata` on Linux. It has not been verified against the desktop app
on macOS, and no restore has been observed applying inside a running T3 server.

## What HAM manages

| Family | Files |
|---|---|
| Configs | `~/.t3/userdata/settings.json` and `keybindings.json` |
| MCP servers | `mcpServers` in that `settings.json` |

`T3CODE_HOME` replaces `~/.t3`. T3 counts as installed when `t3` is on `PATH` or the
`userdata` directory exists (a desktop-only install). Skills, agents, slash commands, hooks
and permissions belong to the providers T3 runs, so manage those on their own harness columns.
Per-project settings and project MCP servers are not managed. Neither are themes.

T3 watches `settings.json` and reloads it, so a restore should not need a restart.

## Keeping devices in step

Sync the HAM store between machines (see the README). Then:

1. First machine: `ham configs enable t3`.
2. Each other machine, after syncing the store: `ham configs restore t3`.
3. After changing settings: `ham configs capture t3 --explicit`, then sync the store.
4. To see which way things moved: `ham configs diff t3`, or open T3 Code on the Configs page.

MCP servers travel through the MCP family: adopt them once, then enable them for T3 Code on
each machine (or `ham bootstrap`).

## What stays on each device

- Anything keyed by a project id (`projectSettingsOverrides` and friends).
- The environment's name and icon, project and worktree directories, SSH and device hosts.
- Onboarding and migration flags.
- Keys that hold a secret or an absolute path. T3 keeps secret values in its own store, and
  they are never copied. A whole top-level key is held back if anything inside it matches, so a
  `providerInstances` entry with a custom binary path keeps **all** of `providerInstances` on
  that machine. `ham configs list --json` lists held-back keys under `withheld`. Any variable
  T3 marks sensitive, or whose name looks like a secret, holds its key back the same way. A
  held-back key keeps whatever value the snapshot already had.
- A `keybindings.json` that does not parse, which HAM leaves untouched.

## Limits

- T3 writes only non-default values. A reset, like a removed `keybindings.json`, travels only
  to a machine that had synced the old value before; a new machine keeps whatever it has.
- Restore takes the shared side: it replaces or removes synced values you also changed here.
- Secret detection goes by T3's sensitive flag and by recognisable names and token formats.
  A secret stored under an unremarkable name is not detected, so mark it sensitive in T3.
- `providerInstances` and `keybindings.json` are each replaced whole, not merged.
- A value nested inside a key follows that key.
- An MCP server with a sensitive variable or an OAuth block cannot be adopted or overwritten by
  HAM. Manage it in T3 Code.
- T3 server names must match `^[a-z][a-z0-9_-]{0,47}$`. HAM refuses to write others, because
  one bad entry makes T3 ignore the whole settings file.
