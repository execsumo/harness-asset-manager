from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import time
from dataclasses import asdict, replace
from pathlib import Path
from typing import TYPE_CHECKING, Callable

from harness_asset_manager import __version__
from harness_asset_manager.application.projects.write_settings import (
    PROJECT_WRITE_FLAGS,
    ProjectWriteOptions,
    read_project_write_settings,
    update_project_write_settings,
)
from harness_asset_manager.env_names import STORE_DIR_ENV, legacy_name
from harness_asset_manager.errors import MutationError
from harness_asset_manager.paths import resolve_app_paths
from harness_asset_manager.platform_context import _isolate_state_dir_environment
from harness_asset_manager.runtime.browser import maybe_open_browser
from harness_asset_manager.runtime.process import (
    is_owned_runtime_process,
    terminate_process,
)
from harness_asset_manager.runtime.startup import (
    startup_timeout_seconds,
    wait_for_health,
)
from harness_asset_manager.runtime.state import (
    MANAGED_PROJECT_WRITES_ENV,
    RuntimeLaunchOptions,
    RuntimeState,
    clear_runtime_state,
    load_runtime_state,
    runtime_log_path,
    write_runtime_state,
)

from . import commands, project_sync
from .support import CliError, asset_flags

if TYPE_CHECKING:
    from harness_asset_manager.application import BackendContainer

AssetHandler = Callable[["BackendContainer", argparse.Namespace], int]

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8000
RUNTIME_COMMANDS = {"serve", "start", "stop", "status", "token", "update", "project-writes", "projects"}
COMMANDS = RUNTIME_COMMANDS | commands.GROUP_NAMES


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ham",
        description=(
            "Run the local harness-asset-manager app, or manage harness assets headlessly "
            "from the command line."
        ),
    )
    parser.add_argument("--version", action="version", version=f"harness-asset-manager {__version__}")
    subparsers = parser.add_subparsers(dest="command")

    serve_parser = subparsers.add_parser("serve", help="Run the app server in the foreground.")
    add_server_options(serve_parser)

    start_parser = subparsers.add_parser("start", help="Launch one managed background app instance.")
    add_server_options(start_parser)

    writes_parser = subparsers.add_parser("project-writes", help="Show or change device-local project write opt-ins.")
    writes_parser.add_argument("--state-dir", help="Use the settings for an isolated app instance.")
    writes_parser.add_argument("--store-dir", help="Check separation from this portable store directory.")
    add_project_write_options(writes_parser)
    project_sync.register(subparsers)

    stop_parser = subparsers.add_parser("stop", help="Stop the managed background app instance.")
    stop_parser.add_argument("--state-dir", help="Isolate this run in one directory (config, data, state) so nothing else is touched.")

    status_parser = subparsers.add_parser("status", help="Show status for the managed background instance.")
    status_parser.add_argument("--state-dir", help="Isolate this run in one directory (config, data, state) so nothing else is touched.")

    token_parser = subparsers.add_parser("token", help="Print or rotate the API bearer token.")
    token_parser.add_argument("--rotate", action="store_true", help="Rotate the API bearer token and print the new token.")
    token_parser.add_argument("--state-dir", help="Isolate this run in one directory (config, data, state) so nothing else is touched.")

    update_parser = subparsers.add_parser("update", help="Check for or install a new harness-asset-manager release.")
    update_parser.add_argument(
        "--check",
        action="store_true",
        help="Check whether a newer release is available without installing.",
    )
    update_parser.add_argument(
        "--version",
        dest="target_version",
        default=None,
        help="Install a specific release version (for example 0.6.0 or v0.6.0).",
    )
    update_parser.add_argument(
        "--force",
        action="store_true",
        help="Reinstall even if already on the target version.",
    )
    update_parser.add_argument(
        "--restart",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Restart a running background daemon after updating (default: on).",
    )
    update_parser.add_argument(
        "--json",
        action="store_true",
        dest="json_output",
        help="Emit the update result as JSON.",
    )
    update_parser.add_argument(
        "--state-dir",
        help="Isolate runtime state lookup when restarting a running daemon.",
    )
    update_parser.add_argument(
        "--install-dir",
        help="Override standalone install root (default: ~/.local/lib/harness-asset-manager).",
    )
    update_parser.add_argument(
        "--bin-dir",
        help="Override standalone symlink directory (default: ~/.local/bin).",
    )

    common = asset_flags()


    commands.register(subparsers, common)

    return parser


def add_server_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--host", default=DEFAULT_HOST)
    parser.add_argument("--port", default=DEFAULT_PORT, type=int)
    parser.add_argument(
        "--frontend-dist",
        default=None,
        help="Override the frontend build directory for this launch.",
    )
    parser.add_argument(
        "--open-browser",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Open the browser automatically after startup.",
    )
    parser.add_argument(
        "--trusted-host",
        action="append",
        default=[],
        dest="trusted_hosts",
        help=(
            "Trust an additional Host/Origin header value (e.g. a Tailscale or reverse proxy "
            "hostname). Can be passed multiple times. Set once instead of passing it on every "
            "launch via the HARNESS_ASSET_MANAGER_TRUSTED_HOSTS environment variable "
            "(comma-separated)."
        ),
    )
    parser.add_argument(
        "--allow-remote",
        action="store_true",
        help=(
            "Permit binding a non-loopback --host. WARNING: disables Host and Origin request guards completely. "
            "For reverse proxies or Tailscale Serve, use --trusted-host instead."
        ),
    )
    parser.add_argument("--state-dir", help="Isolate this run in one directory (config, data, state) so nothing else is touched.")
    parser.add_argument("--store-dir", help="Override the portable store directory for this launch.")
    add_project_write_options(parser)
    parser.add_argument("--socket-fd", type=int, help=argparse.SUPPRESS)
    parser.add_argument(
        "--tailnet",
        action=argparse.BooleanOptionalAction,
        default=True,
        help=(
            "Auto-publish this app over the tailnet via `tailscale serve` when the tailscale "
            "CLI and daemon are available (best-effort; does nothing if either is absent, and "
            "is torn down again on shutdown). Disable with --no-tailnet."
        ),
    )
    parser.add_argument(
        "--tailnet-port",
        type=int,
        default=None,
        help="HTTPS port to publish on the tailnet. Defaults to $HAM_TAILNET_PORT or 7443.",
    )
    parser.add_argument(
        "--hermes-compat",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Auto-install the Hermes compatibility sidecar on startup (best-effort). Disable with --no-hermes-compat.",
    )


def add_project_write_options(parser: argparse.ArgumentParser) -> None:
    for key, flag in PROJECT_WRITE_FLAGS.items():
        group = parser.add_mutually_exclusive_group()
        group.add_argument(f"--enable-{flag}", dest=key, action="store_true", help=f"Opt in to local {flag.replace('-', ' ')}.")
        group.add_argument(f"--disable-{flag}", dest=key, action="store_false", help=f"Opt out of local {flag.replace('-', ' ')}.")
        parser.set_defaults(**{key: None})


def project_write_overrides(args: argparse.Namespace) -> dict[str, bool]:
    return {
        key: value for key in PROJECT_WRITE_FLAGS
        if (value := getattr(args, key, None)) is not None
    }


def project_writes_command(args: argparse.Namespace) -> int:
    try:
        paths = resolve_app_paths(runtime_env(args.state_dir, args.store_dir))
        overrides = project_write_overrides(args)
        options = (
            update_project_write_settings(paths, overrides) if overrides else read_project_write_settings(paths)
        )
    except (CliError, MutationError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    print(json.dumps(asdict(options), indent=2))
    if overrides:
        print("Saved on this device. Changes take effect on the next fresh server launch.", file=sys.stderr)
    return 0


def launch_project_writes(
    args: argparse.Namespace, env: dict[str, str], prior: ProjectWriteOptions | None = None,
) -> ProjectWriteOptions:
    managed_payload = env.pop(MANAGED_PROJECT_WRITES_ENV, None)
    try:
        if managed_payload is not None:
            prior = ProjectWriteOptions.from_payload(json.loads(managed_payload))
        if prior is None:
            prior = read_project_write_settings(resolve_app_paths(env))
    except (MutationError, ValueError) as error:
        print(f"note: {error} Using disabled project write defaults.", file=sys.stderr)
        prior = ProjectWriteOptions()
    return replace(prior, **project_write_overrides(args))


def normalize_argv(argv: list[str] | None) -> list[str]:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        return ["serve"]
    first = args[0]
    if first in COMMANDS or first in {"-h", "--help", "--version"}:
        return args
    return ["serve", *args]


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(normalize_argv(argv))
    handler = getattr(args, "handler", None)
    if handler is not None:
        return run_asset_command(handler, args)
    if args.command == "start":
        return start_command(args)
    if args.command == "stop":
        return stop_command(args)
    if args.command == "status":
        return status_command(args)
    if args.command == "token":
        return token_command(args)
    if args.command == "update":
        return update_command(args)
    if args.command == "project-writes":
        return project_writes_command(args)
    if args.command == "projects":
        return project_sync.run(args, runtime_env(args.state_dir))
    return serve_command(args)


def run_asset_command(handler: AssetHandler, args: argparse.Namespace) -> int:
    """Run one asset command against a freshly built backend container.

    The container is built here rather than in each handler so every command gets the
    same store migrations, harness resolution and ``--state-dir`` handling the server
    gets. Stores serialize their own writes with ``flock``, so this is safe to run
    while the app is serving; the server's read models carry a one-second TTL and pick
    the change up on their next request.
    """
    from harness_asset_manager.application import build_backend_container
    from harness_asset_manager.errors import MarketplaceUpstreamError, MutationError

    try:
        env = runtime_env(getattr(args, "state_dir", None), getattr(args, "store_dir", None))
        # `store` commands are how a missing store gets repaired.
        container = build_backend_container(
            env, allow_missing_store=getattr(args, "command", None) == "store"
        )
    except (CliError, MutationError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    try:
        return handler(container, args)
    except (CliError, MutationError, MarketplaceUpstreamError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    except (BrokenPipeError, KeyboardInterrupt):
        # `harnessam skills list | head` and Ctrl-C are both ordinary, not crashes.
        return 130
    finally:
        # Marketplace metadata refreshes run on a thread pool; without this the process
        # waits on them at exit even though nothing is going to read the result.
        try:
            container.skills_marketplace_catalog.close()
        except Exception:  # pragma: no cover - shutdown is best-effort
            pass


def guard_remote_host(args: argparse.Namespace) -> int | None:
    """Refuse non-loopback binds unless the operator opted in with --allow-remote."""
    from harness_asset_manager.api.guards import is_loopback_host

    if is_loopback_host(args.host):
        return None
    if not args.allow_remote:
        print(
            f"error: refusing to bind non-loopback host {args.host!r}.\n"
            "The harness-asset-manager API can mutate local files. "
            "Pass --allow-remote only on a network you trust, or use --trusted-host behind a reverse proxy or Tailscale Serve.",
            file=sys.stderr,
        )
        return 2
    print(
        f"WARNING: serving the harness-asset-manager API on {args.host!r} with request guards disabled; "
        "remote access requires the bearer token or Tailscale identity.",
        file=sys.stderr,
    )
    return None


def serve_command(args: argparse.Namespace) -> int:
    from harness_asset_manager.application import build_backend_container
    from harness_asset_manager.runtime.server import serve_foreground
    from harness_asset_manager.runtime.token import resolve_api_token

    refusal = guard_remote_host(args)
    if refusal is not None:
        return refusal
    try:
        env = runtime_env(args.state_dir, getattr(args, "store_dir", None))
        container = build_backend_container(env)
    except (CliError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    token = resolve_api_token(container.paths, env)
    writes = launch_project_writes(args, env)
    prebound_socket = socket.socket(fileno=args.socket_fd) if args.socket_fd is not None else None
    return serve_foreground(
        container,
        host=args.host,
        port=args.port,
        frontend_dist=args.frontend_dist,
        open_browser=args.open_browser,
        allow_remote=args.allow_remote,
        trusted_hosts=resolved_trusted_hosts(args, env),
        prebound_socket=prebound_socket,
        api_token=token,
        tailnet=args.tailnet,
        tailnet_port=resolved_tailnet_port(args, env),
        hermes_compat=args.hermes_compat,
        enable_project_transfers=writes.enable_project_transfers,
        enable_project_user_imports=writes.enable_project_user_imports,
        enable_project_preference_copies=writes.enable_project_preference_copies,
    )


def start_command(args: argparse.Namespace) -> int:
    from harness_asset_manager.api.guards import is_loopback_host
    from harness_asset_manager.runtime.server import bind_socket

    refusal = guard_remote_host(args)
    if refusal is not None:
        return refusal
    try:
        env = runtime_env(args.state_dir, getattr(args, "store_dir", None))
        existing = load_runtime_state(env)
    except (CliError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    replacing = existing is not None and is_owned_runtime_process(existing)
    if existing is not None and replacing:
        if not runtime_executable_changed(existing):
            print(f"harness-asset-manager is already running at {existing.base_url} (pid {existing.pid})")
            if project_write_overrides(args):
                print("Project write launch options require a fresh server launch.", file=sys.stderr)
            maybe_open_browser(existing.base_url, enabled=args.open_browser)
            return 0
        print(
            "Detected an older harness-asset-manager process; restarting it to use the installed version.",
            flush=True,
        )
        terminate_process(existing.pid)
    if existing is not None:
        clear_runtime_state(env)

    prior = existing if replacing else None
    paths = resolve_app_paths(env)
    from harness_asset_manager.application.container import (
        StoreUnavailableError,
        store_is_missing,
    )

    if store_is_missing(paths):
        print(f"error: {StoreUnavailableError(paths.data_dir)}", file=sys.stderr)
        return 1
    launch = prior.launch if prior is not None else None
    if launch is None:
        launch = RuntimeLaunchOptions(
            project_writes=launch_project_writes(args, env, ProjectWriteOptions() if prior else None),
            allow_remote=not is_loopback_host(prior.host) if prior else args.allow_remote,
            trusted_hosts=resolved_trusted_hosts(args, env),
            frontend_dist=str(Path(args.frontend_dist).absolute()) if args.frontend_dist else None,
            store_dir=str(paths.data_dir) if paths.store_source == "env" else None,
            tailnet=args.tailnet,
            tailnet_port=resolved_tailnet_port(args, env),
            hermes_compat=args.hermes_compat,
        )
    else:
        launch = replace(launch, project_writes=launch_project_writes(args, env, launch.project_writes))
    host = prior.host if prior else args.host
    socket_handle, actual_host, port = bind_socket(host, prior.port if prior else args.port)
    url = f"http://{actual_host}:{port}"
    log_path = runtime_log_path(env)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    command = self_command(
        "serve",
        "--host",
        host,
        "--port",
        str(port),
        "--socket-fd",
        str(socket_handle.fileno()),
        "--no-open-browser",
        *state_dir_args(args.state_dir),
        *launch.arguments(),
    )
    try:
        with log_path.open("ab") as log_file:
            process = subprocess.Popen(
                command,
                stdout=log_file,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                cwd=os.getcwd(),
                env=env,
                pass_fds=(socket_handle.fileno(),),
                start_new_session=True,
            )
    finally:
        socket_handle.close()
    timeout_seconds = startup_timeout_seconds()
    if not wait_for_health(url, timeout_seconds=timeout_seconds):
        terminate_process(process.pid)
        print(
            f"harness-asset-manager failed to start within {timeout_seconds:.0f} seconds. See log: {log_path}",
            file=sys.stderr,
        )
        return 1

    try:
        write_runtime_state(
            RuntimeState(
                pid=process.pid,
                host=host,
                port=port,
                base_url=url,
                version=__version__,
                executable=sys.executable,
                started_at=time.time(),
                launch=launch,
            ),
            env,
        )
    except (OSError, ValueError) as error:
        terminate_process(process.pid)
        print(f"error: could not record managed launch state: {error}", file=sys.stderr)
        return 1
    print(f"harness-asset-manager started at {url} (pid {process.pid})")
    maybe_open_browser(url, enabled=args.open_browser)
    return 0


def runtime_executable_changed(state: RuntimeState) -> bool:
    """Return whether this launcher differs from the process recorded in runtime state.

    Homebrew installs each version in a versioned Cellar directory. An upgrade can
    therefore replace the launcher while an older daemon keeps running from the old
    directory. Comparing resolved paths lets ``start`` hand off to the new bundle
    without requiring a manual ``stop`` first. For source runs, both versions use
    the same interpreter path, so normal repeated starts remain no-ops.
    """
    if not state.executable:
        return False
    try:
        return os.path.realpath(state.executable) != os.path.realpath(sys.executable)
    except OSError:
        return state.executable != sys.executable


def stop_command(args: argparse.Namespace) -> int:
    env = runtime_env(args.state_dir)
    state = load_runtime_state(env)
    if state is None:
        print("harness-asset-manager is not running.")
        return 0
    if not is_owned_runtime_process(state):
        clear_runtime_state(env)
        print("No managed harness-asset-manager background instance is running.")
        return 0
    terminate_process(state.pid)
    clear_runtime_state(env)
    print(f"Stopped harness-asset-manager at {state.base_url} (pid {state.pid})")
    return 0


def status_command(args: argparse.Namespace) -> int:
    env = runtime_env(args.state_dir)
    state = load_runtime_state(env)
    if state is None:
        print("harness-asset-manager is not running.")
        return 0
    if not is_owned_runtime_process(state):
        clear_runtime_state(env)
        print("harness-asset-manager is not running.")
        return 0
    print(f"harness-asset-manager is running at {state.base_url} (pid {state.pid})")
    return 0


def token_command(args: argparse.Namespace) -> int:
    from harness_asset_manager.paths import resolve_app_paths
    from harness_asset_manager.runtime.token import resolve_api_token, rotate_api_token

    env = runtime_env(args.state_dir)
    paths = resolve_app_paths(env)
    if getattr(args, "rotate", False):
        token = rotate_api_token(paths)
    else:
        token = resolve_api_token(paths, env)
    print(token)
    return 0


def update_command(args: argparse.Namespace) -> int:
    from harness_asset_manager.runtime.updater import UpdateError, perform_update

    try:
        result = perform_update(
            target_version=getattr(args, "target_version", None),
            check_only=bool(getattr(args, "check", False)),
            force=bool(getattr(args, "force", False)),
            restart=bool(getattr(args, "restart", True)),
            state_dir=getattr(args, "state_dir", None),
            install_dir=getattr(args, "install_dir", None),
            bin_dir=getattr(args, "bin_dir", None),
            argv0=sys.argv[0] if sys.argv else None,
        )
    except (CliError, UpdateError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1

    if getattr(args, "json_output", False):
        print(json.dumps(result.to_dict(), indent=2))
        return 0

    print(result.message)
    if result.updated and result.install_dir:
        print(f"installed: {result.install_dir}")
    if result.symlinks:
        print(f"symlinks: {', '.join(result.symlinks)}")
    if result.restarted:
        print("daemon restarted")
    return 0


def runtime_env(state_dir: str | None, store_dir: str | None = None) -> dict[str, str]:
    if state_dir and store_dir:
        raise CliError("cannot pass both --state-dir and --store-dir")
    env = dict(os.environ)
    if state_dir:
        env = _isolate_state_dir_environment(env, state_dir)
    elif store_dir:
        env[STORE_DIR_ENV] = store_dir
        env.pop(legacy_name(STORE_DIR_ENV), None)
    return env


def self_command(*args: str) -> list[str]:
    if getattr(sys, "frozen", False):
        return [sys.executable, *args]
    return [sys.executable, "-m", "harness_asset_manager", *args]


def resolved_trusted_hosts(args: argparse.Namespace, env: dict[str, str]) -> tuple[str, ...]:
    """CLI ``--trusted-host`` flags plus ``HARNESS_ASSET_MANAGER_TRUSTED_HOSTS``, deduplicated.

    The env var lets an operator set the tailnet/proxy hostname once (shell profile,
    launchd, systemd) instead of passing --trusted-host on every launch. CLI flags take
    no priority over it; both sources are simply merged.
    """
    from harness_asset_manager.env_names import TRUSTED_HOSTS_ENV, env_get

    env_value = env_get(env, TRUSTED_HOSTS_ENV, "") or ""
    env_hosts = [host.strip() for host in env_value.split(",") if host.strip()]
    cli_hosts = list(getattr(args, "trusted_hosts", ()) or ())
    seen: set[str] = set()
    merged: list[str] = []
    for host in (*env_hosts, *cli_hosts):
        if host not in seen:
            seen.add(host)
            merged.append(host)
    if merged:
        return tuple(merged)

    # Nothing explicit was configured. Best-effort auto-detect this device's own
    # Tailscale hostname so a tailnet launch needs no flag and no env var at all;
    # explicit configuration above always wins and skips this entirely.
    from harness_asset_manager.runtime.tailscale import detect_tailnet_dns_name

    detected = detect_tailnet_dns_name()
    if detected:
        print(
            f"note: auto-trusting this device's Tailscale hostname {detected!r} for Host/Origin. "
            "Override with --trusted-host or HARNESS_ASSET_MANAGER_TRUSTED_HOSTS.",
            file=sys.stderr,
        )
        return (detected,)
    return ()


def resolved_tailnet_port(args: argparse.Namespace, env: dict[str, str]) -> int:
    """``--tailnet-port``, else ``$HAM_TAILNET_PORT``, else 7443.

    ``HAM_TAILNET_PORT`` matches ``scripts/serve-tailnet.sh``'s own env var so the two
    stay interchangeable — it names a host-level front-door port, not app config, so it
    deliberately lives outside the ``HARNESS_ASSET_MANAGER_*`` namespace.
    """
    explicit = getattr(args, "tailnet_port", None)
    if explicit is not None:
        return int(explicit)
    try:
        return int(env.get("HAM_TAILNET_PORT", "7443"))
    except ValueError:
        return 7443


def state_dir_args(state_dir: str | None) -> list[str]:
    if not state_dir:
        return []
    return ["--state-dir", state_dir]
