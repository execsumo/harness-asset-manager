# Project assets Phase A handoff

Mafee owns this handoff. The approved scope and release gates are in [the reviewed plan](plan-project-assets.md).

## Registry API

| Method and path | Contract |
| --- | --- |
| `GET /api/projects` | Lists registry records and the declared Claude and Codex targets. Each target has `verification: pending` until native loading is proven. |
| `POST /api/projects` | Registers an absolute Git checkout root. Returns 201 for a new record or 200 with the original record for a checkout alias. |
| `PATCH /api/projects/{project_id}` | Changes the name, enabled harnesses, or both. An empty harness list disables all targets. |
| `DELETE /api/projects/{project_id}` | Removes the local registry record and returns 204. The checkout and User stores keep their bytes. |

The registry stores its version, checkout UUID, canonical root, root and Git metadata identities, display name, and harness choices in `project-registry.json`. The dedicated state directory holds the registry when state already lives outside the portable data directory. Co-located installations use a sibling directory such as `~/.harnessam-local`. Keep this directory outside folder synchronization. Git is required for registry validation. The sole inspection command is `git rev-parse` with system/global config and optional locks disabled, inherited Git overrides removed, and fsmonitor disabled.

A linked worktree has its own root and Git admin directory identities. Root and metadata identities use device and inode, plus birth time where the runtime exposes it. The persisted ID remains tied to the registered root. For a missing, moved, or replaced root, explicitly unregister and register the intended checkout. Indistinguishable histories on filesystems that recycle inode numbers without exposing birth time are outside this identity guarantee. Descriptor-relative walking requires POSIX support.

All paths in the project namespace require a loopback peer and Host, loopback Origin when present, and no recognized proxy identity or forwarding headers. Tailnet and valid remote bearer credentials still work for the existing User API. A reverse proxy that rewrites Host to loopback and strips every identifying header is indistinguishable from local traffic and must stay outside this deployment configuration.

## Interfaces for B, C1, D and E

| Owner | Input from Phase A |
| --- | --- |
| B | `registry.open_checkout(project_id, harness, family)` lends a verified root descriptor for the context lifetime. Read target paths from `PROJECT_CAPABILITIES` and validate slugs before interpolation. Use `probe_file` for bounded single-file reads. Add tree, gitlink, and collision detection in B. Report local status and source status independently. |
| C1 | Use `revision_digest`, `RevisionFile`, and the shared golden vectors. Keep source bytes, renderer output, and portable pin records distinct. Use R3's versioned lockfile and deterministic ordering. The encoder takes verified inputs. The snapshot reader owns rejection of invalid or colliding names, links, and unsupported files. |
| D | Use a bounded no-follow reader and `GuardedPublisher` with a test stub. Configuration responses carry allowlisted Boolean values or typed changes only. Validate both documents before patching. Preserve the exact non-selected bytes using source spans. The ordinary renderer can normalize whitespace around closing braces. |
| E | Use generated OpenAPI components and [mock responses](../tests/fixtures/projects/mock-responses.json). Compose query keys from explicit scope and locator fields. Enable calls only when the corresponding routes become available. |

The shared digest is SHA-256 over the byte sequence `HAM-ASSET\0\1`, an unsigned 64-bit big-endian entry count, then entries sorted by UTF-8 relative-name bytes. Each entry contains the u64 name length, name bytes, one executable byte (0 or 1), u64 content length, and exact content bytes. Use the fixed logical name `content` for a single-file asset. The text format is `sha256:<lowercase-hex>`. [Golden frame vectors](../tests/fixtures/projects/digest-v1.json)

The following route contracts are available as OpenAPI components for downstream implementation. The registry is the only live API in Phase A.

| Planned method and path | Models |
| --- | --- |
| `GET /api/projects/{project_id}/inventory/{harness}/{family}` | `ProjectAssetsInventory` or `ProjectPreferencesInventory` |
| `POST /api/projects/{project_id}/preview` | `AssetPreviewRequest` or `PreferencePreviewRequest`, returning `AssetPreview` or `PreferencePreview` |
| `POST /api/projects/{project_id}/apply` | `ApplyRequest` → `ApplyResult` |
| `POST /api/projects/{project_id}/check-updates` | `CheckUpdatesRequest` → `CheckUpdatesResult` |
| `POST /api/projects/{project_id}/reconnect-source` | `ReconnectSourceRequest` → `ReconnectSourceResult` |

For preview/apply, the route project is the destination project when present, otherwise the source project. The server must validate that anchor and bind it to the token. Install and import require a source locator. Resync uses the destination's verified pin. For preference copy require distinct scopes and the same selected keys at both endpoints. Require explicit confirmation for reconnect and verify the candidate against the pin before accepting it as an origin. The planned error envelope is `{code, error}` with 403 for remote, 404 for a missing registration, 409 for stale/collision/recovery, and 422 for invalid targets or values. Use `stale_preview`, `collision`, and `recovery_required` for those specific 409 outcomes.

`probe_file` returns absence or a file stamp containing identity and the SHA-256 of the raw bytes. It rejects unsafe file types, links, nested Git markers and over-limit files with 422, and reports detected changes while reading with 409. C2 must separately validate Git index boundaries and the continued reachability of descriptor-held paths. The publisher contract uses a staged object and expected target identity/digest, with `None` reserved for exclusive creation. Preserve the staged object on collision and the displaced object on exchange conflict. Report an unsupported primitive before touching the destination.

## Publication and settings evidence

The isolated filesystem tests exercise descriptor-relative `renameatx_np` on macOS 26.7.1/APFS. `RENAME_EXCL` prevented file and directory overwrite when an external object appeared after preview. `RENAME_SWAP` retained an outside replacement file, a directory package, and a late symlink as displaced objects. A still-open external writer continued updating the displaced inode after exchange. Process exit left both expected names observable before exchange, after exchange, and after directory fsync. The test includes Linux `renameat2` equivalents for a native Linux run. This machine supplied macOS evidence.

An open directory descriptor continued to address a detached parent after a name replacement. A precheck cannot eliminate that race. C2 must keep both sides, check path reachability before and after publication, and report recovery required if reachability changed. Automatic cleanup or rollback could lose an edit or require finding the detached parent. C2 still owns the transaction journal, restart/recovery under injected termination and external edits, fault handling for detached parent paths, Git portability checks, and platform-specific power-loss verification. A per-checkout HAM lock coordinates HAM writers. External writers can ignore it.

The strict settings proof checks byte equality outside changed values or insertion points, including CRLF, trailing whitespace, escaped keys, non-ASCII text, and sensitive-looking unselected fields. It rejects invalid JSON, duplicate keys at any depth, non-objects, invalid Boolean types and non-allowlisted selections. It proves a source-span patch on the existing parser. Preference endpoints still depend on production guarded publication and native harness evidence. Asset transfers, preferences and project UI remain gated.

## Verification

- `./.venv/bin/python -m unittest discover -s tests/unit -p 'test_project*.py'` passed 18 tests on macOS. The focused integration run passed 37 cases across registry routes, auth and request guards, Hermes scoped bindings, and Pi.
- `./.venv/bin/python -m unittest discover -s tests/integration -p 'test_*.py'` passed all 363 integration tests.
- `npm run codegen:openapi`, `npm run codegen:check`, and `git diff --check` passed. Comparing the generated schema with the base found only added paths and components.
- `npm run validate` passed backend lint, typecheck and audit, then stopped at `BootstrapPlannerDecisionTableTests.test_decision_table_skills`. The test expects Cursor to be absent even though the catalog finds `/Applications/Cursor.app` on this host. The same assertion failed from an unmodified archive of `origin/main` at `63d16d6`.
- The build and remaining frontend checks ran separately. Dependency audit, version and release-target checks, lint, typecheck, coverage and build passed. Vitest passed 627 tests across 100 files.

## Later native discovery verification

On macOS, Codex CLI 0.173.0 advertised a temporary checkout's `.agents/skills` fixture in `codex debug prompt-input`. Claude Code 2.1.336 listed the temporary project skill, subagent, and legacy command in its startup event. Both runs used isolated configuration directories, denied network access, and limited writes to the fixture. In project-only settings mode, Claude started without a settings diagnostic for Boolean `showTurnDuration` and `spinnerTipsEnabled` values. It named each key in a diagnostic when that value was replaced with a non-Boolean. Claude stopped before making a model request, so the timing and spinner display effects were outside the offline check.

Transfer tests independently staged and committed an installed file and its lockfile, then verified both in a fresh clone. A journal with a process-local preview guard only confirms fully published changes after restart. A partially published guarded transaction retains its staged and displaced data and requires explicit resolution.

## Local transfer opt-in

Project browsing is available on normal local launches. Pass the flags for the writes you want to use to `ham serve`, or to `ham start` when starting a new background server. The project API requires a local connection.

| Flag | Workspace actions |
| --- | --- |
| `--enable-project-transfers` | Install, update, and resync into a project, with source reconnect and exact-match linking. |
| `--enable-project-user-imports` | Import into a new canonical User slug. Enable the imported asset separately from its User workspace. |
| `--enable-project-preference-copies` | Review and copy selected Boolean preferences between Claude settings scopes. |

Moving the User store moves its revision snapshots. Switching to another store uses that store's snapshots and requires a fresh transfer preview. Project registrations stay in their machine-local directory across either operation.

## Interrupted publication

When a checkout reports that it requires recovery, preserve its live files and the matching transaction directory before making manual edits. The checkout journal is under `project-publication/<project UUID without hyphens>` next to `project-registry.json`. Each transaction has its own directory. Its `intent-…` file identifies the affected paths and the expected staged and displaced objects. Numbered entries may contain the staged payload or the displaced local file. Keep the journal private because those entries may contain complete local files.

## Follow-on: View project MCP servers and hooks

From a local HAM connection, open **MCP Servers** or **Hooks** and select a filled cell in a registered project's column to see read-only details for that project. Assets found only in projects appear on separate rows from User assets. Editing a User asset still changes only your user-scoped configuration.

HAM looks for these files relative to the registered checkout root, for each harness enabled on that project:

| Harness | MCP Servers | Hooks |
| --- | --- | --- |
| Claude Code | `.mcp.json` | `.claude/settings.json` |
| Codex | `.codex/config.toml` (`mcp_servers`) | `.codex/hooks.json` or the inline `[hooks]` table in `.codex/config.toml` |

The project details do not show commands, environment variables, or headers. HAM does not execute anything from these files, and a filled cell shows what HAM found, not whether the harness loads it. You cannot edit project MCP servers or hooks in HAM, import them into User scope, or transfer them, even when project writes are enabled for other asset types.
