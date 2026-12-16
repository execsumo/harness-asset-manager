from __future__ import annotations

import shutil
from contextlib import nullcontext
from dataclasses import dataclass
from dataclasses import replace as dataclass_replace
from pathlib import Path
from typing import TYPE_CHECKING, Iterable, Literal, cast

from harness_asset_manager.application.asset_archive import AssetArchiveStore
from harness_asset_manager.atomic_files import atomic_write_text, file_lock
from harness_asset_manager.errors import MutationError
from harness_asset_manager.harness.binding_targets import BindingTarget
from harness_asset_manager.harness.catalog import mcp_agent_binding_capability
from harness_asset_manager.harness.hermes_profiles import hermes_profile_name
from harness_asset_manager.hashing import hash_file

from ..materialized_binding import MaterializedBinding
from ..mcp.mappers import get_mapper
from ..mcp.store import McpServerStore
from .adapters import GENERATED_MARKER, AgentHarnessAdapter, parse_codex_agent
from .fx_profile import METADATA_KEY, FxProfile
from .hermes_profile import ensure_profile
from .inventory import TargetResolver
from .ledger import AgentBindingLedger, build_record
from .model import (
    AgentAdoptConflict,
    AgentAdoptionValidationError,
    AgentDefinition,
    AgentParseError,
    AgentTarget,
    McpAgentBinding,
)
from .parser import parse_agent_document, render_agent_document, split_frontmatter
from .store import AgentStore

if TYPE_CHECKING:
    from harness_asset_manager.application.asset_tags import AssetTagService
    from harness_asset_manager.application.mcp.mutations import McpMutationService
    from harness_asset_manager.application.skills import (
        SkillsMutationService,
        SkillsQueryService,
    )

ConflictResolution = Literal["keep_store", "replace_store"]

# Agent-harness ids (``AgentTarget.id`` / ``AgentDefinition.harness``) do not always
# match the MCP mapper key for the same harness (the agents catalog calls Claude
# Code's harness id "claude", Antigravity's "agy"; the MCP mapper dict keys them
# "claude-code" and "antigravity-cli"). Harnesses absent here use the same id in
# both places.
_MCP_MAPPER_BY_AGENT_HARNESS: dict[str, str] = {
    "claude": "claude-code",
    "agy": "antigravity-cli",
}


@dataclass(frozen=True)
class BulkAdoptResult:
    adopted: tuple[str, ...]
    skipped: tuple[tuple[str, str], ...]  # (ref, reason)


class AgentMutationService:
    """Writes agent bindings.

    Like the inventory service, targets are resolved per call so a harness the user
    just enabled or disabled in Settings takes effect without a restart.

    Every successful binding change is recorded in the ledger here rather than inside
    ``AgentHarnessAdapter``: this service is the only write funnel (the adapters are
    also used by the read-only inventory), so one place records and one place forgets.
    """

    def __init__(
        self,
        store: AgentStore,
        resolve: TargetResolver,
        ledger: AgentBindingLedger,
        asset_tags: AssetTagService | None = None,
        skills_queries: SkillsQueryService | None = None,
        skills_mutations: SkillsMutationService | None = None,
        resolve_all: TargetResolver | None = None,
        hermes_root: Path | None = None,
        mcp_store: McpServerStore | None = None,
        mcp_mutations: McpMutationService | None = None,
        archive: AssetArchiveStore | None = None,
        reconcile_lock_path: Path | None = None,
    ) -> None:
        self.store = store
        self.archive = archive
        self.reconcile_lock_path = reconcile_lock_path
        self._resolve = resolve
        self._resolve_all = resolve_all or resolve
        self.ledger = ledger
        self.asset_tags = asset_tags
        self.skills_queries = skills_queries
        self.skills_mutations = skills_mutations
        self.hermes_root = hermes_root
        # Canonical MCP server lookup and the harness-level enable path, used by
        # ``validate_mcp_servers``/``set_mcp_bindings`` below. Optional like the
        # skills dependencies above, so a container that does not wire MCP support
        # degrades to refusing those two calls rather than failing to construct.
        self.mcp_store = mcp_store
        self.mcp_mutations = mcp_mutations

    @property
    def targets(self) -> tuple[AgentTarget, ...]:
        return self._resolve()[0]

    @property
    def adapters(self) -> dict[str, AgentHarnessAdapter]:
        return self._resolve()[1]

    def set_tags(self, ref: str, tags: Iterable[str]) -> dict[str, object]:
        canonical_key: str | None = None
        if "/" not in ref:
            agent = self.store.get(ref)
            if agent is not None:
                canonical_key = agent.slug
        else:
            try:
                harness, slug = self._split_ref(ref)
                adapter = self.adapters.get(harness)
                if adapter is not None:
                    harness_path = adapter.binding_path(slug)
                    if harness_path.is_file() and not harness_path.is_symlink():
                        canonical_key = f"{harness}/{slug}"
            except Exception:
                pass
        if canonical_key is None:
            raise MutationError(f"unknown agent ref: {ref}", status=404, code="agent_not_found")
        if self.asset_tags is None:
            raise MutationError("asset tag service is not configured", status=500)
        updated_tags = self.asset_tags.set_tags("agents", canonical_key, tags)
        return {"tags": updated_tags}

    set_agent_tags = set_tags

    # -- per-harness binding ------------------------------------------------

    def set_archived(self, ref: str, *, archived: bool) -> dict[str, bool]:
        if "/" in ref:
            raise MutationError("only managed agents can be archived", status=400)
        agent = self.store.get(ref)
        if agent is None:
            raise MutationError(f"agent not found: {ref}", status=404)
        if self.archive is None or self.reconcile_lock_path is None:
            raise MutationError("archive service is not configured", status=500)
        with file_lock(self.reconcile_lock_path):
            if self.archive.is_archived("agents", ref) == archived:
                return {"ok": True}
            if archived:
                records = self.ledger.load().get(ref, {})
                _, adapters = self._resolve_all()
                if set(records) - set(adapters):
                    raise MutationError("cannot verify all recorded bindings", status=409)
                owned = []
                for harness, adapter in adapters.items():
                    path = adapter.binding_path(ref)
                    if not path.exists() and not path.is_symlink():
                        continue
                    record = records.get(harness)
                    if adapter.renders:
                        safe = (record is not None and record.rendered_sha256 is not None
                                and not path.is_symlink() and path.is_file()
                                and hash_file(path) == record.rendered_sha256 and adapter.owns(path))
                    else:
                        safe = path.is_symlink() and path.resolve() == agent.path.resolve()
                    if not safe:
                        raise MutationError(f"cannot safely remove unverified binding: {harness}", status=409)
                    owned.append(adapter)
                for adapter in owned:
                    adapter.disable(ref)
                self.ledger.forget_slug(ref)
            self.archive.set_archived("agents", ref, archived=archived)
        return {"ok": True}

    def enable(self, slug: str, harness: str) -> None:
        agent = self._require_agent(slug)
        self._enable(self._adapter(harness), harness, agent)

    def disable(self, slug: str, harness: str) -> None:
        self._require_agent(slug)
        self._disable(self._adapter(harness), harness, slug)

    def partition_harnesses(self, harnesses: list[str]) -> tuple[list[str], list[tuple[str, str]]]:
        """Split requested harness ids into the ones that can carry an agent and the rest.

        ``set_harnesses`` validates up front and raises on the first id it does not
        recognise, which is right when the caller is correcting an existing binding set.
        Creation is the other case: the agent file already exists by then, so one bad id
        must degrade to a named failure rather than sink the whole request.
        """
        supported: list[str] = []
        unsupported: list[tuple[str, str]] = []
        for harness in harnesses:
            try:
                self._adapter(harness)
            except MutationError as error:
                unsupported.append((harness, str(error)))
            else:
                supported.append(harness)
        return supported, unsupported

    def set_harnesses(self, slug: str, harnesses: list[str]) -> tuple[list[str], list[tuple[str, str]]]:
        agent = self._require_agent(slug)
        wanted = set(harnesses)
        for harness in wanted:
            self._adapter(harness)  # validate before mutating anything
        succeeded: list[str] = []
        failed: list[tuple[str, str]] = []
        for target in self.targets:
            if not target.supports_agents:
                # Nothing to enable or disable; not a failure either.
                continue
            adapter = self.adapters[target.id]
            try:
                if target.id in wanted:
                    self._enable(adapter, target.id, agent)
                else:
                    self._disable(adapter, target.id, slug)
                succeeded.append(target.id)
            except MutationError as error:
                failed.append((target.id, str(error)))
        return succeeded, failed

    # -- adoption -----------------------------------------------------------

    def adopt(self, ref: str, on_conflict: ConflictResolution | None = None) -> str:
        """Take ownership of an unmanaged harness file.

        ``ref`` is ``<harness>/<slug>``. On a store-name collision this raises
        ``AgentAdoptConflict`` unless the caller states which side wins — the server
        never guesses, because either choice discards someone's content.
        """
        harness, slug = self._split_ref(ref)
        adapter = self._adapter(harness)
        harness_path = adapter.binding_path(slug)
        if not harness_path.is_file() or harness_path.is_symlink():
            raise MutationError(f"no unmanaged agent at {harness_path}")

        store_path = self.store.path_for(slug)
        collides = store_path.exists()
        if collides:
            if on_conflict is None:
                raise AgentAdoptConflict(slug, store_path, harness_path)
            if on_conflict not in ("keep_store", "replace_store"):
                raise MutationError(f"unknown conflict resolution: {on_conflict}")

        if adapter.materialized:
            try:
                return self._adopt_fx(adapter, slug, ref, keep_store=collides and on_conflict == "keep_store")
            except AgentParseError as error:
                raise MutationError(str(error), status=400) from error

        if not (collides and on_conflict == "keep_store"):
            missing_fields = self._missing_adoption_fields(adapter, harness_path)
            if missing_fields:
                raise AgentAdoptionValidationError(missing_fields, rendered=adapter.renders)

        if collides:
            if on_conflict == "replace_store":
                self._write_store_from_harness(adapter, harness_path, slug)
            # keep_store: the store file stands; the harness copy is simply displaced.
            harness_path.unlink()
        elif adapter.renders:
            # Codex agents are TOML; convert into the store's markdown rather than
            # moving a file the store cannot parse.
            self.store.agents_root.mkdir(parents=True, exist_ok=True)
            self._write_store_from_harness(adapter, harness_path, slug)
            harness_path.unlink()
        else:
            self.store.agents_root.mkdir(parents=True, exist_ok=True)
            self.store.write_codex_extras(slug, {})
            shutil.move(str(harness_path), str(store_path))

        # Re-links and re-records in one step: the fresh record's store hash is taken
        # from the file we just wrote, so a later clobber is measured against the
        # content this harness actually received.
        self._enable(adapter, harness, self._require_agent(slug))
        if self.asset_tags is not None:
            existing_tags = self.asset_tags.get_tags("agents", ref)
            if existing_tags:
                self.asset_tags.set_tags("agents", slug, existing_tags)
        return slug

    def _adopt_fx(
        self, adapter: AgentHarnessAdapter, slug: str, ref: str, *, keep_store: bool,
    ) -> str:
        path = adapter.binding_path(slug)
        revision = adapter.fx_adoption_revision(path)
        binding = MaterializedBinding(path.parent)
        if keep_store:
            agent = self._require_agent(slug)
            # Validate the store profile before taking ownership of an occupied folder.
            FxProfile.from_agent(agent)
            document = None
        else:
            native = FxProfile.read(path)
            document = render_agent_document(
                name=slug, description=native.description, prompt=native.prompt,
                extra_metadata=[(METADATA_KEY, dict(native.options))],
            )
        lock = file_lock(self.reconcile_lock_path) if self.reconcile_lock_path else nullcontext()
        with lock:
            if self.archive and self.archive.is_archived("agents", slug):
                raise MutationError("unarchive the agent before adopting it", status=409)
            binding.claim(revision)
            try:
                if document is not None:
                    self.store.write_raw(slug, document)
                if keep_store:
                    self._enable_locked(adapter, adapter.target.id, self._require_agent(slug))
                else:
                    self.ledger.upsert(slug, build_record(
                        harness=adapter.target.id, store_path=self.store.path_for(slug), rendered_path=path,
                    ))
            except Exception:
                binding.remove(keep_copy=True)
                raise
        if self.asset_tags is not None:
            existing_tags = self.asset_tags.get_tags("agents", ref)
            if existing_tags:
                self.asset_tags.set_tags("agents", slug, existing_tags)
        return slug

    def _missing_adoption_fields(
        self, adapter: AgentHarnessAdapter, harness_path: Path
    ) -> tuple[Literal["name", "description", "prompt"], ...]:
        """Return HAM contract fields absent from a donor, without fallbacks.

        Parsers intentionally fall back to a filename for display, but adoption must
        not turn a donor that a harness tolerated into an incomplete HAM agent.
        """
        try:
            if adapter.renders:
                document = parse_codex_agent(harness_path, fallback_name="")
                fields = (
                    ("name", document.name),
                    ("description", document.description),
                    ("prompt", document.prompt),
                )
            else:
                metadata, prompt = split_frontmatter(harness_path.read_text(encoding="utf-8"))
                fields = (
                    ("name", metadata.get("name")),
                    ("description", metadata.get("description")),
                    ("prompt", prompt),
                )
        except Exception as error:  # noqa: BLE001 - keep adoption refusal user-visible
            raise MutationError(
                f"cannot validate {harness_path}: {error}", status=400
            ) from error

        return cast(
            tuple[Literal["name", "description", "prompt"], ...],
            tuple(
                field
                for field, value in fields
                if not str(value or "").strip()
            ),
        )

    def _write_store_from_harness(self, adapter: AgentHarnessAdapter, harness_path: Path, slug: str) -> None:
        """Whatever the harness holds, expressed in the store's markdown format."""
        if not adapter.renders:
            self.store.write_raw(slug, harness_path.read_text(encoding="utf-8"))
            self.store.write_codex_extras(slug, {})
            return
        parsed = parse_codex_agent(harness_path)
        self.store.write_codex_agent(
            slug,
            name=parsed.name,
            description=parsed.description,
            prompt=parsed.prompt,
            extras=dict(parsed.extras),
        )

    def adopt_all(self) -> BulkAdoptResult:
        """Adopt every non-conflicting unmanaged agent; report the rest for the user."""
        adopted: list[str] = []
        skipped: list[tuple[str, str]] = []
        for target in self.targets:
            adapter = self.adapters[target.id]
            for path in adapter.unmanaged_paths():
                ref = f"{target.id}/{adapter.slug_for(path)}"
                try:
                    adopted.append(self.adopt(ref))
                except AgentAdoptConflict:
                    skipped.append((ref, "an agent with this name already exists in the store"))
                except AgentAdoptionValidationError as error:
                    skipped.append((ref, f"{error}. {error.guidance}"))
                except MutationError as error:
                    skipped.append((ref, str(error)))
        return BulkAdoptResult(tuple(adopted), tuple(skipped))

    # -- skills validation & auto-enable -----------------------------------

    def validate_skills(self, skills: Iterable[str] | None) -> tuple[str, ...]:
        """Validate, normalize, and dedupe skill slugs while preserving caller order.

        Every slug must resolve to a managed skill in the skills inventory.
        Unknown or unmanaged slugs raise MutationError with status=400, code="invalid_skill".
        """
        if skills is None:
            return ()
        seen: set[str] = set()
        deduped: list[str] = []
        for raw in skills:
            bare = raw.removeprefix("shared:").strip()
            if bare and bare not in seen:
                seen.add(bare)
                deduped.append(bare)

        if self.skills_queries is not None:
            inventory = self.skills_queries.inventory()
            managed_slugs = {
                entry.package_dir
                for entry in inventory.entries
                if entry.kind == "managed" and entry.package_dir is not None
            }
            for slug in deduped:
                if slug not in managed_slugs:
                    raise MutationError(
                        f"skill '{slug}' is unknown or not managed in harnessAM",
                        status=400,
                        code="invalid_skill",
                    )
        return tuple(deduped)

    # -- MCP agent-level binding --------------------------------------------

    def validate_mcp_servers(self, names: Iterable[str] | None) -> tuple[str, ...]:
        """Validate, normalize, and dedupe MCP server names while preserving order.

        Every name must resolve to a canonical, managed ``McpServerSpec`` in the
        MCP store. Unknown names raise ``MutationError`` with status=400,
        code="invalid_mcp_server" -- mirrors ``validate_skills``.
        """
        if names is None:
            return ()
        seen: set[str] = set()
        deduped: list[str] = []
        for raw in names:
            bare = raw.strip()
            if bare and bare not in seen:
                seen.add(bare)
                deduped.append(bare)

        if self.mcp_store is not None:
            for name in deduped:
                if self.archive and self.archive.is_archived("mcp", name):
                    raise MutationError(f"unarchive MCP server before binding: {name}", status=409)
                if self.mcp_store.get_managed(name) is None:
                    raise MutationError(
                        f"MCP server '{name}' is unknown or not managed in harnessAM",
                        status=400,
                        code="invalid_mcp_server",
                    )
        return tuple(deduped)

    def _bound_harnesses(self, agent: AgentDefinition) -> tuple[str, ...]:
        """Which harness(es) this agent's MCP bindings should be realized for.

        An agent pinned to one harness (``harness:`` in its frontmatter) binds only
        there. A portable agent (no pin) is realized for every harness it is
        currently enabled on, so a server bound to it follows wherever the agent
        itself is actually live.
        """
        if agent.harness:
            return (agent.harness,)
        return tuple(
            target.id
            for target in self.targets
            if (adapter := self.adapters.get(target.id)) is not None and adapter.is_enabled(agent.slug)
        )

    def set_mcp_bindings(self, slug: str, names: tuple[str, ...]) -> tuple[McpAgentBinding, ...]:
        """Bind canonical MCP servers to one agent, replacing its current set.

        For each requested server and each harness the agent is realized for
        (``_bound_harnesses``): a harness with verified per-agent MCP isolation
        (Claude Code, Codex -- see ``harness.catalog.mcp_agent_binding_capability``)
        gets the resolved server config rendered inline into that agent's own file,
        isolated from the harness's main session. Every other harness has no such
        isolation, so the server is instead enabled at the harness level (visible to
        the whole harness, not just this agent) and the binding is recorded as a
        ``harness_fallback`` -- bookkeeping only, never claiming an isolation the
        harness cannot provide.
        """
        agent = self._require_agent(slug)
        if self.mcp_store is None:
            raise MutationError("MCP server store is not configured", status=500)

        bound_harnesses = self._bound_harnesses(agent)
        bindings: list[McpAgentBinding] = []
        claude_inline: dict[str, dict[str, object]] = {}
        codex_inline: dict[str, dict[str, object]] = {}

        for name in names:
            spec = self.mcp_store.get_managed(name)
            if spec is None:
                raise MutationError(
                    f"MCP server '{name}' is unknown or not managed in harnessAM",
                    status=400,
                    code="invalid_mcp_server",
                )
            inlined = False
            for harness in bound_harnesses:
                if mcp_agent_binding_capability(harness) == "inline":
                    mapper_key = _MCP_MAPPER_BY_AGENT_HARNESS.get(harness, harness)
                    resolved = get_mapper(mapper_key).spec_to_dict(spec)
                    if harness == "codex":
                        codex_inline[name] = resolved
                    else:
                        claude_inline[name] = resolved
                    inlined = True
                else:
                    if self.mcp_mutations is not None:
                        self.mcp_mutations.enable_server(name, harness)
            bindings.append(McpAgentBinding(name=name, mode="inline" if inlined else "harness_fallback"))

        if "codex" in bound_harnesses:
            extras = dict(agent.codex_extras)
            if codex_inline:
                extras["mcp_servers"] = codex_inline
            else:
                extras.pop("mcp_servers", None)
            self.store.write_codex_extras(slug, extras)
            codex_adapter = self.adapters.get("codex")
            if codex_adapter is not None and codex_adapter.is_enabled(slug):
                # Re-render immediately: Codex's agent file is generated, not
                # symlinked, so the live copy would otherwise keep serving the
                # pre-binding config until the next unrelated enable.
                codex_adapter.enable(dataclass_replace(agent, codex_extras=extras))

        if "claude" in bound_harnesses:
            self.store.update(slug, mcp_inline=claude_inline)

        self.store.write_mcp_bindings(slug, tuple(bindings))
        return tuple(bindings)

    def project_auto_enable_bindings(
        self,
        agent_ref: str,
        attached_skills: tuple[str, ...] | list[str],
    ) -> tuple[list[tuple[str, str]], list[tuple[str, str, str]]]:
        """Return (projected_bindings, failing_harnesses) that would occur on auto-enable."""
        if self.skills_mutations is None or not attached_skills:
            return [], []

        enabled_harnesses: list[str] = []
        agent_slug = agent_ref
        if "/" in agent_ref:
            harness_id, separator, agent_slug = agent_ref.partition("/")
            for target in self.targets:
                if target.id == harness_id and target.installed and target.supports_agents:
                    enabled_harnesses.append(harness_id)
        else:
            agent = self.store.get(agent_ref)
            if agent is not None:
                for target in self.targets:
                    if not target.installed or not target.supports_agents:
                        continue
                    adapter = self.adapters.get(target.id)
                    if adapter is not None and adapter.is_enabled(agent.slug):
                        enabled_harnesses.append(target.id)

        projected: list[tuple[str, str]] = []
        failed: list[tuple[str, str, str]] = []

        for harness in enabled_harnesses:
            try:
                adapter = self.skills_mutations.read_models.require_enabled_adapter(harness)
                # Hermes runs an agent as its own Bot/Profile, so the agent's skills
                # belong in that profile's skills dir, not the default profile's.
                target = (
                    BindingTarget(harness, hermes_profile_name(agent_slug))
                    if harness == "hermes"
                    else BindingTarget(harness)
                )
            except Exception as error:  # noqa: BLE001
                for slug in attached_skills:
                    failed.append((f"shared:{slug}", harness, str(error)))
                continue

            for slug in attached_skills:
                skill_ref = f"shared:{slug}"
                if not adapter.has_binding(slug, scope=target.scope, include_discovery=False):
                    projected.append((skill_ref, str(target)))

        return projected, failed

    def auto_enable_skills_for_agent(
        self,
        agent_ref: str,
        attached_skills: tuple[str, ...] | list[str],
    ) -> tuple[list[tuple[str, str]], list[tuple[str, str, str]]]:
        """For each harness where the agent is enabled and installed, auto-enable any attached skill not currently enabled there."""
        if self.skills_mutations is None:
            return [], []

        projected, failed = self.project_auto_enable_bindings(agent_ref, attached_skills)
        auto_enabled: list[tuple[str, str]] = []

        for skill_ref, harness in projected:
            try:
                self.skills_mutations.enable_skill(skill_ref, harness)
                auto_enabled.append((skill_ref, harness))
            except Exception as error:  # noqa: BLE001
                failed.append((skill_ref, harness, str(error)))

        return auto_enabled, failed

    # -- store lifecycle ----------------------------------------------------

    def update_unmanaged(
        self,
        ref: str,
        *,
        name: str | None = None,
        description: str | None = None,
        prompt: str | None = None,
        tools: tuple[str, ...] | None = None,
        skills: tuple[str, ...] | None = None,
        color: str | None = None,
        model: str | None = None,
        effort: str | None = None,
        max_turns: str | None = None,
        isolation: str | None = None,
        disallowed_tools: tuple[str, ...] | None = None,
        background: str | None = None,
        role: str | None = None,
        harness: str | None = None,
        memory: str | None = None,
        mode: str | None = None,
        spawning: str | None = None,
        trust_project: str | None = None,
        metadata: list[tuple[str, object]] | list[dict[str, str]] | None = None,
    ) -> None:
        """Edit an unmanaged agent's file in place (``<harness>/<slug>`` ref).

        Same rendering contract as the managed path: ``name``/``description``/
        ``tools`` are structured arguments and ``metadata`` carries the ordered
        custom frontmatter keys, so nothing the user added is silently dropped.
        Rendered adapters (Codex TOML) are refused: their files have no Markdown
        frontmatter to edit — adopt first, then edit the store copy.
        """
        harness_id, separator, slug = ref.partition("/")
        if not separator or not harness_id or not slug:
            raise MutationError(f"expected an unmanaged ref of the form <harness>/<slug>: {ref}")
        if slug != Path(slug).name or slug in {".", ".."}:
            raise MutationError(f"unsafe agent ref: {ref!r}", status=404)
        adapter = self.adapters.get(harness_id)
        if adapter is None:
            raise MutationError(f"harness does not support agents: {harness_id}", status=404)
        if adapter.renders:
            raise MutationError(
                f"this agent is rendered as a native {harness_id} file; adopt it before editing"
            )
        path = adapter.binding_path(slug)
        if not path.is_file() or path.is_symlink():
            raise MutationError(f"no unmanaged agent at {path}", status=404)

        try:
            current = parse_agent_document(path.read_text(encoding="utf-8"), slug=slug, path=path)
        except Exception as error:  # noqa: BLE001 - surfaced verbatim as a 4xx/5xx body
            raise MutationError(f"cannot parse {path}: {error}") from error

        rendered = render_agent_document(
            name=name if name is not None else current.name,
            description=description if description is not None else current.description,
            prompt=prompt if prompt is not None else current.prompt,
            tools=tools if tools is not None else current.tools,
            skills=skills if skills is not None else current.skills,
            color=color if color is not None else current.color,
            model=model if model is not None else current.model,
            effort=effort if effort is not None else current.effort,
            max_turns=max_turns if max_turns is not None else current.max_turns,
            isolation=isolation if isolation is not None else current.isolation,
            disallowed_tools=(
                disallowed_tools
                if disallowed_tools is not None
                else current.disallowed_tools
            ),
            background=background if background is not None else current.background,
            role=role if role is not None else current.role,
            harness=harness if harness is not None else current.harness,
            memory=memory if memory is not None else current.memory,
            mode=mode if mode is not None else current.mode,
            spawning=spawning if spawning is not None else current.spawning,
            trust_project=trust_project if trust_project is not None else current.trust_project,
            base_metadata=current.metadata,
            extra_metadata=metadata,
        )
        atomic_write_text(path, rendered)

    def delete(self, slug: str) -> None:
        if "/" in slug:
            harness, unmanaged_slug = self._split_ref(slug)
            self._adapter(harness).remove_unmanaged(unmanaged_slug)
            self.ledger.forget(unmanaged_slug, harness)
            if self.asset_tags is not None:
                self.asset_tags.try_delete_tags_for_ref("agents", slug)
            return

        self._require_agent(slug)
        # Deletion must not be blocked by a harness that is currently disabled in
        # Settings. Resolve all targets and remove only bindings HAM owns; a real
        # file that replaced one of our links is deliberately left for review as an
        # unmanaged agent rather than being deleted behind the user's back.
        all_targets, all_adapters = self._resolve_all()
        for target in all_targets:
            if not target.supports_agents:
                continue
            adapter = all_adapters.get(target.id)
            if adapter is None:
                continue
            if adapter.is_enabled(slug) or adapter.is_dangling(slug):
                adapter.disable(slug)
                self.ledger.forget(slug, target.id)

        self.store.delete(slug)
        self.ledger.forget_slug(slug)
        if self.archive is not None:
            self.archive.set_archived("agents", slug, archived=False)
        if self.asset_tags is not None:
            self.asset_tags.try_delete_tags_for_ref("agents", slug)

    def unmanage(self, ref: str) -> dict[str, bool]:
        if "/" in ref:
            raise MutationError(
                f"only managed agents can be unmanaged; this is unmanaged ({ref})",
                status=400,
            )
        slug = ref
        agent = self.store.get(slug)
        if agent is None:
            raise MutationError(f"agent not found: {slug}", status=404)

        all_targets, all_adapters = self._resolve_all()
        enabled_targets, _ = self._resolve()
        enabled_ids = {t.id for t in enabled_targets}

        enabled_bindings: list[tuple[AgentTarget, AgentHarnessAdapter]] = []
        disabled_bindings: list[tuple[AgentTarget, AgentHarnessAdapter]] = []

        ledger_records = self.ledger.load().get(slug, {})

        for target in all_targets:
            if not target.supports_agents:
                continue
            adapter = all_adapters.get(target.id)
            if adapter is None:
                continue
            is_bound = adapter.is_enabled(slug) or (target.id in ledger_records)
            if not is_bound:
                continue
            if target.id in enabled_ids:
                enabled_bindings.append((target, adapter))
            else:
                disabled_bindings.append((target, adapter))

        if disabled_bindings:
            disabled_names = ", ".join(target.label for target, _ in disabled_bindings)
            raise MutationError(
                f"cannot stop managing while disabled harnesses still have bindings: {disabled_names}; re-enable support or clean them manually",
                status=409,
            )
        if not enabled_bindings:
            raise MutationError("turn on at least one harness before stopping management", status=400)

        content = agent.path.read_text(encoding="utf-8")
        for _target, adapter in enabled_bindings:
            path = adapter.binding_path(slug)
            if adapter.materialized:
                MaterializedBinding(path.parent).remove(keep_copy=True)
            elif adapter.renders:
                if path.exists():
                    text = path.read_text(encoding="utf-8")
                    lines = text.splitlines(keepends=True)
                    if lines and GENERATED_MARKER in lines[0]:
                        lines = lines[1:]
                    atomic_write_text(path, "".join(lines), follow_symlinks=True)
            else:
                if path.is_symlink():
                    path.unlink()
                path.parent.mkdir(parents=True, exist_ok=True)
                atomic_write_text(path, content)

        self.store.delete(slug)
        self.ledger.forget_slug(slug)
        return {"ok": True}

    # -- ledger -------------------------------------------------------------

    def _enable(self, adapter: AgentHarnessAdapter, harness: str, agent: AgentDefinition) -> None:
        lock = file_lock(self.reconcile_lock_path) if self.reconcile_lock_path else nullcontext()
        with lock:
            self._enable_locked(adapter, harness, agent)

    def _enable_locked(self, adapter: AgentHarnessAdapter, harness: str, agent: AgentDefinition) -> None:
        if self.archive and self.archive.is_archived("agents", agent.slug):
            raise MutationError("unarchive the agent before enabling it", status=409)
        if harness == "hermes" and self.hermes_root is not None:
            # Hermes consumes a Bot/Profile, not the conventional agents/*.md file.
            ensure_profile(agent, self.hermes_root)
        adapter.enable(agent)
        self.ledger.upsert(
            agent.slug,
            build_record(
                harness=harness,
                store_path=agent.path,
                rendered_path=adapter.binding_path(agent.slug) if adapter.renders else None,
            ),
        )
        # Agent skills are harness-local bindings too. Keep them in sync at the
        # same write funnel as the agent binding so direct enablement, bulk
        # harness assignment, adoption, and bootstrap all behave consistently.
        # Skill failures are intentionally non-fatal; the helper catches them
        # rather than rolling back a successfully-created agent binding.
        self.auto_enable_skills_for_agent(agent.slug, agent.skills)

    def _disable(self, adapter: AgentHarnessAdapter, harness: str, slug: str) -> None:
        adapter.disable(slug)
        self.ledger.forget(slug, harness)

    # -- helpers ------------------------------------------------------------

    def _require_agent(self, slug: str) -> AgentDefinition:
        agent = self.store.get(slug)
        if agent is None:
            raise MutationError(f"agent not found: {slug}")
        return agent

    def _adapter(self, harness: str) -> AgentHarnessAdapter:
        adapter = self.adapters.get(harness)
        if adapter is None:
            raise MutationError(f"harness does not support agents: {harness}")
        return adapter

    @staticmethod
    def _split_ref(ref: str) -> tuple[str, str]:
        harness, separator, slug = ref.partition("/")
        if not separator or not harness or not slug:
            raise MutationError(f"expected an unmanaged ref of the form <harness>/<slug>: {ref}")
        if slug != Path(slug).name or slug in {".", ".."}:
            raise MutationError(f"unsafe agent ref: {ref!r}")
        return harness, slug


__all__ = ["AgentMutationService", "BulkAdoptResult", "ConflictResolution"]
