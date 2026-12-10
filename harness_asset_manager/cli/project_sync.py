"""Review and apply project transfers through the running local HAM server."""

from __future__ import annotations

import argparse
import json
import sys
from http.client import HTTPConnection, HTTPException
from typing import Any

from harness_asset_manager.api.guards import is_loopback_host
from harness_asset_manager.api.schemas.projects import (
    ApplyResult,
    AssetLocator,
    AssetPreview,
    ProjectRegistryResponse,
    ProjectScope,
    UserScope,
)
from harness_asset_manager.runtime.process import is_owned_runtime_process
from harness_asset_manager.runtime.state import load_runtime_state

from .support import CliError, add_confirmation_flag, confirm


def register(subparsers: Any) -> None:
    parser = subparsers.add_parser("projects", help="Review and sync assets with registered projects.")
    group = parser.add_subparsers(dest="project_action", required=True)
    listing = group.add_parser("list", help="List registered projects and their IDs.")
    listing.add_argument("--state-dir", help="Use the managed server for an isolated app instance.")
    for action, help_text in (
        ("install", "Install a User asset into a project."),
        ("sync", "Update a pinned project asset from its connected source."),
        ("adopt", "Copy a project asset into a new User asset."),
        ("restore", "Restore a project asset to its current pin."),
    ):
        sub = group.add_parser(action, help=help_text)
        sub.add_argument("project", help="Registered project name or ID.")
        sub.add_argument("family", choices=("skills", "agents", "slash-commands"))
        sub.add_argument("slug", help="Slug of the source asset (or project copy for sync and restore).")
        sub.add_argument("--state-dir", help="Use the managed server for an isolated app instance.")
        sub.add_argument("--harness", choices=("claude", "codex"), default="claude")
        if action in {"install", "adopt"}:
            sub.add_argument("--as", dest="destination_slug", help="Use a different destination slug.")
        sub.add_argument("--apply", action="store_true", help="Apply after preview and confirmation. Default: preview only.")
        add_confirmation_flag(sub)


class _LocalApi:
    def __init__(self, host: str, port: int) -> None:
        # Connect directly; do not use proxies, redirects, or a token for local routes.
        self.host = host
        self.port = port

    def call(self, path: str, body: dict[str, Any] | None = None) -> Any:
        connection = HTTPConnection(self.host, self.port, timeout=30)
        try:
            connection.request("GET" if body is None else "POST", path,
                               None if body is None else json.dumps(body),
                               {"Content-Type": "application/json"})
            response = connection.getresponse()
            payload = json.loads(response.read())
            if response.status >= 300:
                message = payload.get("error") if isinstance(payload, dict) else None
                raise CliError(str(message or f"Project API returned HTTP {response.status}."))
            return payload
        except (OSError, HTTPException, ValueError) as error:
            raise CliError("Could not read a response from the local HAM server.") from error
        finally:
            connection.close()


def _run(args: argparse.Namespace, api: _LocalApi) -> int:
    registry = ProjectRegistryResponse.model_validate(api.call("/api/projects"))
    action = args.project_action
    if action == "list":
        print(registry.model_dump_json(indent=2))
        return 0
    exact = [p for p in registry.projects if str(p.id) == args.project]
    projects = exact or [p for p in registry.projects if p.name.casefold() == args.project.casefold()]
    if len(projects) != 1:
        raise CliError("Project name was not found or is ambiguous. Use a project ID from `ham projects list`.")
    project = projects[0]
    family = args.family.replace("-", "_")
    if args.harness not in project.enabledHarnesses or not any(
        target.family == family and target.harness == args.harness for target in registry.targets
    ):
        raise CliError("That family and harness are not enabled for this project.")
    target = AssetLocator(scope=ProjectScope(kind="project", projectId=project.id),
                          harness=args.harness, family=family, slug=args.slug)
    user = target.model_copy(update={"scope": UserScope(kind="user")})
    resource = f"/api/projects/{project.id}"
    target_json = target.model_dump(mode="json")
    if action == "install":
        destination = target if args.destination_slug is None else AssetLocator.model_validate({**target_json, "slug": args.destination_slug})
        captured = api.call(f"{resource}/capture", {"source": user.model_dump(mode="json")})
        body = {"operation": "install", "source": user.model_dump(mode="json"),
                "revision": captured["revision"], "selectionToken": captured["selectionToken"]}
    elif action == "adopt":
        destination = user if args.destination_slug is None else AssetLocator.model_validate({
            **user.model_dump(mode="json"), "slug": args.destination_slug,
        })
        resource += "/import-to-user"
        body = {"operation": "import_to_user", "source": target_json}
    else:
        destination = target
        body = {"operation": "resync" if action == "restore" else "update"}
        if action == "sync":
            check = api.call(f"{resource}/check-updates", {"target": target_json})
            if check.get("sourceStatus") != "update_available":
                print(json.dumps(check, indent=2))
                if check.get("sourceStatus") != "current":
                    raise CliError("No connected source update is available. Check or reconnect the source in HAM.")
                return 0
            body.update(revision=check["availableRevision"], selectionToken=check["selectionToken"])
    body["destination"] = destination.model_dump(mode="json")
    reviewed = AssetPreview.model_validate(api.call(f"{resource}/preview", body))
    if (reviewed.operation != body["operation"] or reviewed.destination != destination
            or ("revision" in body and body["revision"] != reviewed.pin.revision)):
        raise CliError("The preview does not match the requested change.")
    print(reviewed.model_dump_json(exclude={"token"}, indent=2))
    if not args.apply or reviewed.effect == "no_change":
        return 0
    confirm(f"{reviewed.effect} files at {reviewed.destinationPath}", assume_yes=args.yes)
    apply: dict[str, Any] = {"token": reviewed.token}
    if action == "adopt":
        apply.update(confirmed=True, source=target_json, destination=body["destination"])
    else:
        apply["confirmReplacement"] = reviewed.effect == "replace"
    applied = ApplyResult.model_validate(api.call(f"{resource}/apply", apply))
    if not any(item.locator == destination and item.resultingDigest == reviewed.pin.installedDigest for item in applied.affected):
        raise CliError("HAM did not confirm the reviewed destination. Check it before retrying.")
    print(applied.model_dump_json(indent=2))
    return 0


def run(args: argparse.Namespace, env: dict[str, str]) -> int:
    try:
        state = load_runtime_state(env)
        if state is None or not is_owned_runtime_process(state) or not is_loopback_host(state.host):
            raise CliError("Start a managed local server with `ham start` first (use the same --state-dir).")
        return _run(args, _LocalApi(state.host, state.port))
    except (CliError, ValueError, KeyError, TypeError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    except (BrokenPipeError, KeyboardInterrupt):
        return 130
