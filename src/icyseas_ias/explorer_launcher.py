"""One-process, loopback-only Explorer with packaged browser assets."""
from __future__ import annotations

from contextlib import contextmanager
import errno
import json
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
import re
import socket
import sys
import threading
import time
from urllib.parse import urlsplit
from urllib.request import urlopen
from uuid import uuid4
import webbrowser

from fastapi.responses import FileResponse, JSONResponse
from starlette.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from .explorer_management import create_explorer_app, _save
from .explorer_workspace import LocalWorkspace, default_workspace


def static_directory() -> Path:
    directory = Path(__file__).parent / "explorer_static"
    if not (directory / "index.html").is_file():
        raise ValueError("Explorer's browser app is not built. From the repository, run "
                         "'npm --prefix explorer ci' and 'npm --prefix explorer run build:local', "
                         "or use the Open IAS Explorer launcher to set it up.")
    return directory


class LocalExplorer:
    """Keep the local UI and API on one origin, without an HTTP proxy."""

    def __init__(self, workspace: LocalWorkspace, assets: Path, *, authority: str, desktop_paths: bool = False):
        self.workspace = workspace
        self.authority = authority
        self.desktop_paths = desktop_paths
        self.api = create_explorer_app(workspace.archive_root, workspace.import_root,
                                       workspace.state_root, workspace=workspace)
        self.assets = assets
        self.static = StaticFiles(directory=assets)

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.api(scope, receive, send)
        headers = {name.lower(): value.decode("latin-1") for name, value in scope["headers"]}
        if headers.get(b"host") != self.authority:
            return await JSONResponse({"detail": "Use the local Explorer address printed by the launcher."}, status_code=400)(scope, receive, send)
        origin = headers.get(b"origin")
        if (origin is not None and origin != f"http://{self.authority}") or headers.get(b"sec-fetch-site") == "cross-site":
            return await JSONResponse({"detail": "Open Explorer directly from its local launcher."}, status_code=403)(scope, receive, send)
        path = scope["path"]
        if path.startswith(("/api/ias/", "/api/tas/")):
            suffix = path[len("/api/ias/"):]
            if not re.fullmatch(r"(?:archives|candidates|jobs|configurations|publishers|workspace)(?:/[^?#%]*)?", suffix) or any(part in {".", ".."} for part in suffix.split("/")):
                return await JSONResponse({"detail": "Unknown Explorer API route"}, status_code=404)(scope, receive, send)
            scope = {**scope, "path": "/explorer/" + suffix, "raw_path": ("/explorer/" + suffix).encode()}
        elif path.startswith(("/explorer/", "/docs", "/openapi.json", "/redoc")) or (self.desktop_paths and path.startswith("/__desktop__/")):
            # The original management API stays reachable on this same guarded
            # origin for diagnostics and existing command-line clients.
            pass
        else:
            if scope["method"] not in {"GET", "HEAD"}:
                return await JSONResponse({"detail": "Method not allowed"}, status_code=405)(scope, receive, send)
            if path in {"/", "/ingestion", "/help"} or re.fullmatch(r"/archives/[A-Za-z0-9_-]+(?:/settings)?/?", path):
                return await FileResponse(self.assets / "index.html", headers={"cache-control": "no-cache"})(scope, receive, send)
            try:
                return await self.static(scope, receive, send)
            except StarletteHTTPException as exc:
                return await JSONResponse({"detail": exc.detail}, status_code=exc.status_code)(scope, receive, send)

        self.workspace.active_requests += 1
        try:
            await self._api_request(scope, receive, send)
        finally:
            self.workspace.active_requests -= 1

    async def _api_request(self, scope, receive, send):
        # Match the Node proxy's bounded request bodies, counting actual bytes
        # even when Content-Length is absent or incorrect. Only requests are
        # buffered; responses and CSV exports continue streaming.
        if scope["method"] in {"POST", "PATCH"}:
            limit = 1048576 if scope["path"].startswith("/explorer/configurations") or scope["path"] == "/explorer/jobs" else 65536
            body = bytearray()
            while True:
                message = await receive()
                if message["type"] == "http.disconnect":
                    return
                body.extend(message.get("body", b""))
                if len(body) > limit:
                    return await JSONResponse({"detail": "Request is too large"}, status_code=413)(scope, receive, send)
                if not message.get("more_body", False):
                    break
            delivered = False
            original_receive = receive

            async def replay():
                nonlocal delivered
                if not delivered:
                    delivered = True
                    return {"type": "http.request", "body": bytes(body), "more_body": False}
                return await original_receive()

            receive = replay
        await self.api(scope, receive, send)


@contextmanager
def workspace_lock(path: Path):
    """Advisory ownership survives abrupt exit without stale PID guessing."""
    file = path.open("a+b")
    acquired = False
    try:
        if sys.platform == "win32":
            import msvcrt
            file.seek(0, 2)
            if not file.tell():
                file.write(b"\0")
                file.flush()
            file.seek(0)
            try:
                msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
                acquired = True
            except OSError:
                pass
        else:
            import fcntl
            try:
                fcntl.flock(file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                acquired = True
            except BlockingIOError:
                pass
        yield acquired
    finally:
        # Closing releases the advisory lock; do not unlink its inode while
        # another launcher may already have it open.
        file.close()


def listening_socket(port: int | None) -> socket.socket:
    if port is not None and not 0 <= port <= 65535:
        raise ValueError("Port must be between 0 and 65535.")
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        try:
            listener.bind(("127.0.0.1", 5573 if port is None else port))
        except OSError as exc:
            if port is not None or exc.errno != errno.EADDRINUSE:
                raise ValueError(f"Explorer could not use port {port or 5573}. Choose another with --port 0.") from exc
            listener.bind(("127.0.0.1", 0))
        listener.listen(128)
        listener.set_inheritable(True)
        return listener
    except BaseException:
        listener.close()
        raise


def existing_instance(path: Path, *, timeout: float = 8.0) -> dict:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            state = json.loads(path.read_text())
            url = urlsplit(state["url"])
            if url.scheme != "http" or url.hostname != "127.0.0.1" or not url.port or url.path or url.username or url.password:
                raise ValueError("Invalid local launcher address")
            with urlopen(state["url"] + "/api/ias/workspace/health", timeout=0.5) as response:
                health = json.load(response)
            if health.get("application") == "IAS Explorer" and health.get("instance_id") == state["instance_id"]:
                with urlopen(state["url"] + "/api/ias/workspace", timeout=0.5) as response:
                    state.update({key: value for key, value in json.load(response).items()
                                  if key in {"archive_root", "import_root"}})
                return state
        except (OSError, ValueError, KeyError):
            time.sleep(0.1)
    raise ValueError("Explorer is already starting or stopping in this workspace. Wait a moment and launch it again.")


def launch_explorer(*, workspace: Path | None = None, archive_root: Path | None = None,
                    import_root: Path | None = None, port: int | None = None, browser: bool = True) -> int:
    import uvicorn

    root = (workspace or default_workspace()).expanduser().resolve()
    state_root = root / "state"
    state_root.mkdir(parents=True, exist_ok=True)
    session = state_root / "launcher.json"
    with workspace_lock(state_root / "launcher.lock") as acquired:
        if not acquired:
            previous = existing_instance(session)
            for key, value in (("archive_root", archive_root), ("import_root", import_root)):
                if value is not None and str(value.expanduser().resolve()) != previous[key]:
                    raise ValueError("Explorer is already open with different folders. Change them in Explorer or stop it before relaunching.")
            print(f"IAS Explorer is already open: {previous['url']}", flush=True)
            if browser:
                webbrowser.open(previous["url"])
            return 0
        assets = static_directory()
        listener = listening_socket(port)
        local = None
        api = None
        handler = None
        try:
            local = LocalWorkspace(root, archive_root, import_root)
            local.instance_id = uuid4().hex
            authority = f"127.0.0.1:{listener.getsockname()[1]}"
            url = "http://" + authority
            api = LocalExplorer(local, assets, authority=authority)
            log = logging.getLogger("ias.explorer")
            log.setLevel(logging.INFO)
            handler = RotatingFileHandler(state_root / "explorer.log", maxBytes=2_000_000, backupCount=2, encoding="utf-8")
            handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
            log.addHandler(handler)
            config = uvicorn.Config(api, host="127.0.0.1", port=listener.getsockname()[1], access_log=False, log_level="warning")
            logging.getLogger("uvicorn.error").addHandler(handler)
            server = uvicorn.Server(config)
            stopped = threading.Event()

            def ready():
                while not server.started and not stopped.wait(0.05):
                    pass
                if not server.started or stopped.is_set():
                    return
                _save(session, {"url": url, "instance_id": local.instance_id,
                                "archive_root": str(local.archive_root), "import_root": str(local.import_root)})
                log.info("Explorer ready at %s; archive folder %s; source folder %s", url, local.archive_root, local.import_root)
                print(f"\nIAS Explorer is ready: {url}\nWorkspace: {root}\n"
                      "Keep this window open while using Explorer. Press Ctrl+C to stop.\n"
                      f"Launch log: {state_root / 'explorer.log'}\n", flush=True)
                if browser:
                    try:
                        if not webbrowser.open(url):
                            print(f"Open {url} in your browser.", flush=True)
                    except webbrowser.Error:
                        print(f"Open {url} in your browser.", flush=True)

            thread = threading.Thread(target=ready, name="ias-open-browser", daemon=True)
            thread.start()
            try:
                server.run(sockets=[listener])
            except KeyboardInterrupt:
                pass
            finally:
                stopped.set()
                thread.join(timeout=1)
                session.unlink(missing_ok=True)
            return 0 if server.started else 1
        finally:
            listener.close()
            if api is not None:
                # Idempotent, also covers a server failing before lifespan starts.
                api.api.state.explorer.close()
            if handler is not None:
                logging.getLogger("ias.explorer").removeHandler(handler)
                logging.getLogger("uvicorn.error").removeHandler(handler)
                handler.close()
