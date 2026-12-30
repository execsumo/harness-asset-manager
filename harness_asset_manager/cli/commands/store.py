"""``harnessam store …`` — inspect, move, switch, or reset the canonical store directory."""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import TYPE_CHECKING

from harness_asset_manager.application.settings.presenters import storage_payload
from harness_asset_manager.application.settings.store_location import (
    StoreRelocationResult,
)
from harness_asset_manager.errors import MutationError

from ..output import print_fields, print_json
from ..support import add_confirmation_flag, confirm

if TYPE_CHECKING:
    from harness_asset_manager.application import BackendContainer


def register(subparsers, common: argparse.ArgumentParser) -> None:
    parser = subparsers.add_parser("store", help="Inspect, move, switch, or reset the store location.")
    group = parser.add_subparsers(dest="store_command", required=True)

    show = group.add_parser("show", parents=[common], help="Show active store directory and configuration.")
    show.set_defaults(handler=show_store)

    move = group.add_parser(
        "move",
        parents=[common],
        help="Move portable store assets to a new directory and repoint live symlinks.",
    )
    move.add_argument("path", help="Destination directory (for example ~/hq/harness).")
    add_confirmation_flag(move)
    move.set_defaults(handler=move_store_command)

    setup = group.add_parser(
        "setup",
        parents=[common],
        help="Choose where assets live: move into an empty folder, or adopt an existing store.",
    )
    setup.add_argument("path", help="Store directory (for example ~/hq/harness).")
    setup.set_defaults(handler=setup_store_command)

    use = group.add_parser(
        "use",
        parents=[common],
        help="Switch to an existing (for example synced) store directory without copying files.",
    )
    use.add_argument("path", help="Store directory to use (for example ~/hq/harness).")
    use.add_argument(
        "--create",
        action="store_true",
        help="Create the directory if it does not exist yet.",
    )
    use.set_defaults(handler=use_store_command)

    reset = group.add_parser(
        "reset",
        parents=[common],
        help="Reset the active store location back to the default directory.",
    )
    reset.add_argument(
        "--move",
        action="store_true",
        help="Move portable store assets back into the default directory instead of only clearing the pointer.",
    )
    add_confirmation_flag(reset)
    reset.set_defaults(handler=reset_store_command)


def show_store(container: "BackendContainer", args: argparse.Namespace) -> int:
    info = container.store_location.inspect()
    storage = storage_payload(
        container.paths,
        platform=container.harness_kernel.context.platform,
    )
    if args.json_output:
        print_json(storage)
        return 0
    fields: list[tuple[str, object]] = [
        ("store dir", str(info.store_dir)),
        ("default dir", str(info.default_store_dir)),
        ("store source", info.store_source),
        ("store config", str(info.store_config_path)),
        ("custom store", "yes" if info.is_custom else "no"),
        ("can change", "yes" if info.can_change else "no"),
    ]
    if info.change_disabled_reason:
        fields.append(("locked reason", info.change_disabled_reason))
    print_fields(fields)
    return 0


def move_store_command(container: "BackendContainer", args: argparse.Namespace) -> int:
    info = container.store_location.inspect()
    if not info.can_change:
        raise MutationError(
            info.change_disabled_reason or "store location cannot be changed",
            status=409,
            code="store_location_locked",
        )
    confirm(f"move store to {args.path}", assume_yes=bool(getattr(args, "yes", False)))
    result = container.store_location.move_store(args.path, cwd=Path.cwd())
    return _emit_relocation_result(container, result, json_output=bool(args.json_output))


def setup_store_command(container: "BackendContainer", args: argparse.Namespace) -> int:
    result = container.store_location.setup_store(args.path, cwd=Path.cwd())
    return _emit_relocation_result(container, result, json_output=bool(args.json_output))


def use_store_command(container: "BackendContainer", args: argparse.Namespace) -> int:
    result = container.store_location.use_store(
        args.path,
        create=bool(getattr(args, "create", False)),
        cwd=Path.cwd(),
    )
    return _emit_relocation_result(container, result, json_output=bool(args.json_output))


def reset_store_command(container: "BackendContainer", args: argparse.Namespace) -> int:
    info = container.store_location.inspect()
    if not info.can_change:
        raise MutationError(
            info.change_disabled_reason or "store location cannot be changed",
            status=409,
            code="store_location_locked",
        )
    move = bool(getattr(args, "move", False))
    if not info.is_custom:
        result = StoreRelocationResult(
            mode="move" if move else "use",
            previous_store_dir=info.store_dir,
            store_dir=info.default_store_dir,
            is_custom=False,
        )
        if args.json_output:
            print_json(_build_relocation_payload(result, container))
        else:
            print(f"Store is already at the default location: {info.default_store_dir}")
        return 0

    if move:
        confirm(
            f"move store back to default location {info.default_store_dir}",
            assume_yes=bool(getattr(args, "yes", False)),
        )
        result = container.store_location.move_store(info.default_store_dir)
    else:
        result = container.store_location.use_store(info.default_store_dir)
    return _emit_relocation_result(container, result, json_output=bool(args.json_output))


def _build_relocation_payload(
    result: StoreRelocationResult,
    container: "BackendContainer",
) -> dict[str, object]:
    storage = storage_payload(
        container.paths,
        platform=container.harness_kernel.context.platform,
    )
    bootstrap_linkable_count = len(container.bootstrap_planner.plan().linkable)
    return {
        "ok": True,
        "mode": result.mode,
        "previousStoreDir": str(result.previous_store_dir),
        "storeDir": str(result.store_dir),
        "repointedLinks": result.repointed_links,
        "failedLinks": [
            {"linkPath": item.link_path, "error": item.error}
            for item in result.failed_links
        ],
        "warnings": list(result.warnings),
        "bootstrapLinkableCount": bootstrap_linkable_count,
        "storage": storage,
    }


def _emit_relocation_result(
    container: "BackendContainer",
    result: StoreRelocationResult,
    *,
    json_output: bool,
) -> int:
    new_container = container.rebuild()
    try:
        payload = _build_relocation_payload(result, new_container)
    finally:
        try:
            new_container.skills_marketplace_catalog.close()
        except Exception:
            pass

    if json_output:
        print_json(payload)
        return 1 if result.failed_links else 0

    verb = "moved store" if result.mode == "move" else "switched store"
    print(f"{verb}: {result.previous_store_dir} -> {result.store_dir}")
    if result.mode == "move":
        print(f"repointed symlinks: {result.repointed_links}")
    for failed in result.failed_links:
        print(f"failed link: {failed.link_path} ({failed.error})")
    for warning in result.warnings:
        print(f"warning: {warning}")
    linkable = payload["bootstrapLinkableCount"]
    if isinstance(linkable, int) and linkable > 0:
        print(
            f"Found {linkable} recorded binding(s) in this store. "
            "Run 'ham bootstrap --dry-run' to review or 'ham bootstrap' to apply."
        )
    return 1 if result.failed_links else 0
