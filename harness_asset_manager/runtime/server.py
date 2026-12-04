from __future__ import annotations

import socket
import time
from dataclasses import dataclass
from pathlib import Path
from threading import Thread
from typing import TYPE_CHECKING

from harness_asset_manager.application import BackendContainer

from .assets import resolve_frontend_dist
from .browser import maybe_open_browser

if TYPE_CHECKING:
    import uvicorn


@dataclass
class ServerHandle:
    server: uvicorn.Server
    thread: Thread
    base_url: str
    socket_handle: socket.socket
    api_token: str

    def stop(self) -> None:
        self.server.should_exit = True
        self.thread.join(timeout=5)
        self.socket_handle.close()


def choose_port(host: str, preferred_port: int) -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((host, preferred_port))
        except OSError:
            sock.bind((host, 0))
        return int(sock.getsockname()[1])


def bind_socket(host: str, port: int) -> tuple[socket.socket, str, int]:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.bind((host, port))
    except OSError:
        if port != 0:
            sock.bind((host, 0))
        else:
            sock.close()
            raise
    sock.listen(2048)
    actual_host, actual_port = sock.getsockname()[:2]
    return sock, str(actual_host), int(actual_port)


def _uvicorn():
    import uvicorn

    return uvicorn


def _create_app():
    from harness_asset_manager.api.app import create_app

    return create_app


def serve_foreground(
    container: BackendContainer,
    *,
    host: str = "127.0.0.1",
    port: int = 8000,
    frontend_dist: str | Path | None = None,
    open_browser: bool = True,
    allow_remote: bool = False,
    trusted_hosts: tuple[str, ...] = (),
    prebound_socket: socket.socket | None = None,
    api_token: str | None = None,
    tailnet: bool = True,
    tailnet_port: int = 7443,
    hermes_compat: bool = True,
    enable_project_transfers: bool = False,
    enable_project_user_imports: bool = False,
    enable_project_preference_copies: bool = False,
) -> int:
    resolved_frontend = resolve_frontend_dist(frontend_dist)
    create_app = _create_app()
    app = create_app(
        container,
        frontend_dist=resolved_frontend,
        allow_remote=allow_remote,
        trusted_hosts=trusted_hosts,
        api_token=api_token,
        enable_project_transfers=enable_project_transfers,
        enable_project_user_imports=enable_project_user_imports,
        enable_project_preference_copies=enable_project_preference_copies,
    )
    if prebound_socket is None:
        sock, actual_host, actual_port = bind_socket(host, port)
    else:
        sock = prebound_socket
        actual_host, actual_port = sock.getsockname()[:2]
        actual_host = str(actual_host)
        actual_port = int(actual_port)
    url = f"http://{actual_host}:{actual_port}"
    print(url, flush=True)
    maybe_open_browser(url, enabled=open_browser)

    tailnet_applied = False
    if tailnet:
        from .tailscale import apply_tailnet_serve

        tailnet_applied = apply_tailnet_serve(https_port=tailnet_port, backend_port=actual_port)
        if tailnet_applied:
            print(
                f"note: published on the tailnet at https://<this device>:{tailnet_port} "
                "(tailscale serve). Disable with --no-tailnet.",
                flush=True,
            )

    if hermes_compat:
        from .hermes_compat import apply_hermes_compat

        apply_hermes_compat(container.hermes_root)

    try:
        uvicorn = _uvicorn()
        config = uvicorn.Config(app, fd=sock.fileno(), log_level="info", access_log=False)
        server = uvicorn.Server(config)
        server.run()
        return 0
    finally:
        if tailnet_applied:
            from .tailscale import disable_tailnet_serve

            disable_tailnet_serve(https_port=tailnet_port)
        sock.close()


def serve_in_thread(
    container: BackendContainer,
    *,
    host: str = "127.0.0.1",
    port: int = 0,
    frontend_dist: str | Path | None = None,
    allow_remote: bool = False,
    trusted_hosts: tuple[str, ...] = (),
    api_token: str | None = None,
) -> ServerHandle:
    resolved_frontend = resolve_frontend_dist(frontend_dist)
    create_app = _create_app()
    app = create_app(
        container,
        frontend_dist=resolved_frontend,
        allow_remote=allow_remote,
        trusted_hosts=trusted_hosts,
        api_token=api_token,
    )
    resolved_token = getattr(app.state, "api_token", "")
    sock, actual_host, actual_port = bind_socket(host, port)
    uvicorn = _uvicorn()
    config = uvicorn.Config(
        app,
        fd=sock.fileno(),
        log_level="warning",
        access_log=False,
    )
    server = uvicorn.Server(config=config)
    thread = Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 5
    while not server.started and thread.is_alive() and time.time() < deadline:
        time.sleep(0.01)
    if not server.started:
        server.should_exit = True
        thread.join(timeout=5)
        sock.close()
        raise RuntimeError("uvicorn server failed to start")
    return ServerHandle(
        server=server,
        thread=thread,
        base_url=f"http://{actual_host}:{actual_port}",
        socket_handle=sock,
        api_token=resolved_token,
    )
