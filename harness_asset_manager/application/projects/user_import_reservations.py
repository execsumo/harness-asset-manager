"""Read User binding names without reconciliation or a family inventory scan."""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from pathlib import Path

from harness_asset_manager.application.agents.ledger import AgentBindingLedger
from harness_asset_manager.application.skills.store import SkillStore
from harness_asset_manager.application.slash_commands.sync_state import (
    SlashCommandSyncStateStore,
)
from harness_asset_manager.errors import MutationError
from harness_asset_manager.harness import (
    AgentFileBindingProfile,
    CommandFileBindingProfile,
    FileTreeBindingProfile,
    HarnessKernelService,
)

from .discovery import AssetFamily, _fold, _read_file, _ScanBudget
from .registry import open_directory
from .transfers import UserAsset, _unique_object

_MAX_STATE = 8 * 1024 * 1024
_MAX_BINDING_ENTRIES = 100_000
_FAMILIES: tuple[AssetFamily, ...] = ("skills", "agents", "slash_commands")


def _entries(directory: Path, budget: list[int]) -> Iterator[tuple[Path, os.DirEntry[str]]]:
    """The User harnesses permit redirected discovery roots. Inspect links as metadata."""
    physical = directory.resolve(strict=False)
    try:
        with open_directory(physical) as fd, os.scandir(fd) as entries:
            for entry in entries:
                budget[0] -= 1
                if budget[0] < 0:
                    raise ValueError("Too many User binding entries.")
                yield physical, entry
    except FileNotFoundError:
        return


def _state(path: Path) -> dict[str, object] | None:
    try:
        with open_directory(path.parent) as fd:
            content = _read_file(fd, path.name, path.name, _MAX_STATE, _ScanBudget()).content
    except FileNotFoundError:
        return None
    result = json.loads(content, object_pairs_hook=_unique_object)
    if not isinstance(result, dict):
        raise ValueError("Invalid User binding state.")
    return result


def _key(path: Path) -> tuple[str, ...]:
    return tuple(_fold(part) for part in path.parts)


def _aliases(path: Path, canonical: Path) -> bool:
    target = _key(path.resolve(strict=False))
    return target[:len(canonical.parts)] == _key(canonical)


class UserBindingReservations:
    """Cover live outputs (including disabled harnesses) and durable binding intent."""

    def __init__(
        self, kernel: HarnessKernelService, skills: SkillStore, agents: AgentBindingLedger,
        commands: SlashCommandSyncStateStore,
    ) -> None:
        self._kernel = kernel
        self._skills = skills
        self._agents = agents
        self._commands = commands

    def check(
        self, destination: UserAsset, canonical: Path, receipt: Path, declared_skill_name: str | None,
    ) -> None:
        names = {_fold(destination.slug)}
        if declared_skill_name:
            names.add(_fold(declared_skill_name))
        try:
            locations = {family: set(self._locations(family)) for family in _FAMILIES}
            unsafe_output = any(
                _key(path)[:len(root.parts)] == _key(root)
                for outputs in locations.values()
                for root, _, _ in outputs
                for path in (canonical, receipt)
            )
            budget = [_MAX_BINDING_ENTRIES]
            reserved = self._recorded(destination, names) or any(
                self._at_root(root, categorized, suffixes, canonical, names, budget)
                for root, categorized, suffixes in locations[destination.family]
            )
        except (MutationError, OSError, ValueError, RuntimeError):
            raise MutationError("User binding reservations could not be verified.", 503) from None
        if unsafe_output:
            raise MutationError("User import destinations overlap a live harness root.", 422)
        if reserved:
            raise MutationError("A User binding reserves this asset name.", 409, code="collision")

    def _recorded(self, destination: UserAsset, names: set[str]) -> bool:
        if destination.family == "skills":
            payload = _state(self._skills.manifest_path)
            if payload is None:
                return False
            entries = payload.get("entries")
            if not isinstance(entries, list):
                raise ValueError("Invalid skill manifest.")
            for entry in entries:
                if not isinstance(entry, dict) or not isinstance(entry.get("packageDir"), str):
                    raise ValueError("Invalid skill manifest entry.")
                # A record for the destination folder belongs to this package even
                # when the folder and every binding path are absent.
                if _fold(entry["packageDir"]) == _fold(destination.slug):
                    return True
                declared = entry.get("declaredName")
                if isinstance(declared, str) and _fold(declared) in names and entry.get("enabledHarnesses"):
                    return True
            return False

        if destination.family == "agents":
            payload = _state(self._agents.path)
            records = payload.get("agents") if payload is not None else {}
        else:
            payload = _state(self._commands.path)
            # Older command ledgers stored name keys at the top level.
            records = payload.get("commands", payload) if payload is not None else {}
        if not isinstance(records, dict):
            raise ValueError("Invalid User binding ledger.")
        # The inventory loaders discard unusable records. Their keys still reserve
        # a name for import, even if their target is absent or no longer recognized.
        return any(_fold(name) in names for name in records)

    def _locations(self, family: AssetFamily) -> Iterator[tuple[Path, bool, tuple[str, ...]]]:
        context = self._kernel.context
        for binding in self._kernel.bindings_for_family(family):
            profile = binding.profile
            if isinstance(profile, AgentFileBindingProfile):
                suffix = ".md" if profile.render_format == "markdown" else ".toml"
                roots = ((profile.resolve_output_dir(context), False, (suffix,)),)
            elif isinstance(profile, CommandFileBindingProfile):
                roots = ((profile.resolve_output_dir(context), False, (".md",)),)
            elif isinstance(profile, FileTreeBindingProfile):
                discovered = profile.discovery_roots
                if profile.dynamic_roots_resolver is not None:
                    discovered += profile.dynamic_roots_resolver(context)
                categorized = profile.layout == "categorized"
                roots = (
                    (profile.resolve_managed_root(context), categorized, ()),
                    *((root.path_resolver(context), categorized, ()) for root in discovered),
                )
            else:
                raise ValueError("Unrecognized User binding profile.")

            for root, categorized, suffixes in roots:
                yield root.resolve(strict=False), categorized, suffixes

    @staticmethod
    def _at_root(
        root: Path, categorized: bool, suffixes: tuple[str, ...], canonical: Path,
        names: set[str], budget: list[int],
    ) -> bool:
        if _key(root) == _key(canonical.parent) or _aliases(root, canonical):
            return True
        expected = {name + suffix for name in names for suffix in suffixes} if suffixes else names
        for physical, entry in _entries(root, budget):
            path = physical / entry.name
            if entry.is_symlink() and _aliases(path, canonical):
                return True
            if not categorized:
                if _fold(entry.name) in expected:
                    return True
            elif not entry.name.startswith(".") and entry.is_dir():
                if UserBindingReservations._at_root(path, False, suffixes, canonical, names, budget):
                    return True
        return False
