"""Authenticated private service owned by the TAS Explorer desktop shell.

Initialization and control use inherited pipes. No credential is placed in the
process arguments, readiness message, workspace files, or application logs.
"""
from __future__ import annotations

import hmac
import base64
from hashlib import sha256
from http.cookies import CookieError, SimpleCookie
import json
import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
import re
import secrets
import sys
import threading
from urllib.parse import parse_qs

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse, HTMLResponse
from pydantic import BaseModel, ConfigDict, Field

from .explorer_launcher import LocalExplorer, listening_socket, static_directory, workspace_lock
from .explorer_workspace import LocalWorkspace

PROTOCOL_VERSION = 1
MAX_CONTROL_LINE = 16_384
COOKIE_NAME = "tas_desktop_session"


def _equal(expected: str, supplied: str) -> bool:
    return hmac.compare_digest(expected.encode("utf-8"), supplied.encode("utf-8"))


class NativeFolder(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: str = Field(pattern=r"^(archives|imports)$")
    path: str = Field(min_length=1, max_length=4096)


class DesktopExplorer:
    def __init__(self, workspace: LocalWorkspace, assets: Path, *, authority: str, token: str):
        if not re.fullmatch(r"[a-fA-F0-9]{64,128}", token):
            raise ValueError("Invalid desktop initialization credential")
        self.token = token
        self.session = secrets.token_urlsafe(32)
        self.bootstrap_used = False
        inline = re.findall(r"<script\b[^>]*>(.*?)</script\s*>", (assets / "index.html").read_text(encoding="utf-8"), re.I | re.S)
        hashes = " ".join("'sha256-" + base64.b64encode(sha256(script.encode()).digest()).decode() + "'" for script in inline)
        self.csp = (f"default-src 'self'; script-src 'self' {hashes}; script-src-attr 'none'; "
                    "style-src 'self' 'unsafe-inline'; connect-src 'self' ipc: http://ipc.localhost https://ipc.localhost; "
                    "img-src 'self' data:; object-src 'none'; base-uri 'none'; frame-src 'none'; frame-ancestors 'none'")
        workspace.desktop = True
        self.local = LocalExplorer(workspace, assets, authority=authority, desktop_paths=True)
        self.authority = authority
        self.workspace = workspace

        @self.local.api.get("/__desktop__/status")
        def status():
            with workspace.manager._lock:
                active = sum(job["status"] in {"queued", "running"} for job in workspace.manager.jobs.values())
            return {"active_imports": active, "desktop": True}

        @self.local.api.post("/__desktop__/workspace/folder")
        async def folder(body: NativeFolder, request: Request):
            if not self._bearer(dict(request.scope["headers"])):
                raise HTTPException(403, "Folder changes must come from the desktop folder chooser.")
            return workspace.set_folder(body.kind, body.path)

    def _bearer(self, headers: dict) -> bool:
        value = headers.get(b"authorization", b"").decode("latin-1")
        return value.startswith("Bearer ") and _equal(self.token, value[7:])

    def _cookie(self, headers: dict) -> bool:
        try:
            cookies = SimpleCookie()
            cookies.load(headers.get(b"cookie", b"").decode("latin-1"))
            supplied = cookies.get(COOKIE_NAME)
            return supplied is not None and _equal(self.session, supplied.value)
        except CookieError:
            return False

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.local(scope, receive, send)
        headers = dict(scope["headers"])
        host = headers.get(b"host", b"").decode("latin-1")
        origin = headers.get(b"origin")
        if host != self.authority:
            return await JSONResponse({"detail": "Invalid desktop service address"}, status_code=400)(scope, receive, send)
        if scope["path"] == "/__desktop__/session":
            query = parse_qs(scope["query_string"].decode("ascii", errors="replace"))
            supplied = query.get("token", [])
            if (scope["method"] != "GET" or self.bootstrap_used or len(supplied) != 1
                    or not _equal(self.token, supplied[0])):
                return await JSONResponse({"detail": "Desktop session could not be opened"}, status_code=403)(scope, receive, send)
            self.bootstrap_used = True
            # Commit a document on the service origin before navigating again.
            # A 303 from Tauri's asset origin can withhold a newly set Strict
            # cookie for the whole redirect chain in an embedded webview.
            script = 'window.location.replace("/");'
            digest = base64.b64encode(sha256(script.encode()).digest()).decode()
            response = HTMLResponse('<!doctype html><meta charset="utf-8"><title>Opening TAS Explorer</title>'
                                    '<p>Opening TAS Explorer… <a href="/">Continue</a></p>'
                                    f'<script>{script}</script>',
                                    headers={"cache-control": "no-store", "referrer-policy": "no-referrer",
                                             "content-security-policy": f"default-src 'none'; script-src 'sha256-{digest}'; base-uri 'none'; frame-ancestors 'none'"})
            response.set_cookie(COOKIE_NAME, self.session, httponly=True, samesite="strict", path="/")
            return await response(scope, receive, send)
        if ((origin is not None and origin.decode("latin-1") != "http://" + self.authority)
                or headers.get(b"sec-fetch-site") == b"cross-site"):
            return await JSONResponse({"detail": "Open Explorer from its desktop application"}, status_code=403)(scope, receive, send)
        if not (self._bearer(headers) or self._cookie(headers)):
            return await JSONResponse({"detail": "Desktop authorization required"}, status_code=401,
                                      headers={"cache-control": "no-store"})(scope, receive, send)
        if scope["path"] in {"/docs", "/docs/", "/redoc", "/redoc/"}:
            return await JSONResponse({"detail": "Interactive API documentation is not served inside the desktop application."}, status_code=404)(scope, receive, send)

        async def hardened(message):
            if message["type"] == "http.response.start":
                response_headers = list(message.get("headers", []))
                response_headers.append((b"content-security-policy", self.csp.encode("ascii")))
                response_headers.append((b"referrer-policy", b"no-referrer"))
                message = {**message, "headers": response_headers}
            await send(message)

        return await self.local(scope, receive, hardened)


def _event(kind: str, **fields):
    print(json.dumps({"event": kind, "protocol_version": PROTOCOL_VERSION, **fields}, separators=(",", ":")), flush=True)


def _initialization(stream) -> dict:
    line = stream.readline(MAX_CONTROL_LINE + 1)
    if not line or len(line) > MAX_CONTROL_LINE:
        raise ValueError("The desktop initialization message is missing or too large.")
    value = json.loads(line)
    if not isinstance(value, dict) or value.get("protocol_version") != PROTOCOL_VERSION:
        raise ValueError("The desktop application and service use incompatible protocols.")
    if set(value) - {"protocol_version", "token", "workspace"}:
        raise ValueError("Unsupported desktop initialization settings.")
    if not isinstance(value.get("token"), str) or not re.fullmatch(r"[a-fA-F0-9]{64,128}", value["token"]):
        raise ValueError("The desktop application supplied an invalid session credential.")
    if value.get("workspace") is not None and (not isinstance(value["workspace"], str) or not Path(value["workspace"]).expanduser().is_absolute()):
        raise ValueError("The desktop workspace must be an absolute folder location.")
    return value


def main() -> int:
    import uvicorn
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="strict")
    try:
        init = _initialization(sys.stdin)
    except (ValueError, TypeError, OSError):
        _event("error", code="invalid_init", message="Explorer could not initialize its private service. Restart the desktop application.")
        return 2
    root = Path(init.get("workspace") or Path.home() / "Documents" / "TAS Explorer").expanduser().resolve()
    state = root / "state"
    try:
        state.mkdir(parents=True, exist_ok=True)
        with workspace_lock(state / "launcher.lock") as acquired:
            if not acquired:
                _event("error", code="workspace_in_use", message="This workspace is already open in another Explorer. Close that Explorer before opening the desktop app.")
                return 2
            assets = static_directory()
            local = LocalWorkspace(root)
            # Main-manager close messages are terminal UX, not stdout protocol.
            # The shell displays its own closing state while waiting for work.
            listener = listening_socket(0)
            app = None
            handler = None
            done = threading.Event()
            try:
                authority = f"127.0.0.1:{listener.getsockname()[1]}"
                app = DesktopExplorer(local, assets, authority=authority, token=init["token"])
                local.manager._friendly_shutdown = False
                handler = RotatingFileHandler(state / "desktop-backend.log", maxBytes=2_000_000, backupCount=2, encoding="utf-8")
                handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
                config = uvicorn.Config(app, host="127.0.0.1", port=listener.getsockname()[1],
                                        access_log=False, log_level="warning", loop="asyncio", http="h11", ws="none")
                logging.getLogger("uvicorn.error").addHandler(handler)
                server = uvicorn.Server(config)

                def control():
                    # EOF also handles an unexpected shell exit. Unknown lines
                    # are treated as failed ownership, never executable input.
                    while not done.is_set():
                        line = sys.stdin.readline(MAX_CONTROL_LINE + 1)
                        if not line:
                            server.should_exit = True
                            return
                        try:
                            message = json.loads(line)
                        except ValueError:
                            server.should_exit = True
                            return
                        # Only shutdown is supported. Unrecognized control
                        # input means ownership is no longer trustworthy.
                        server.should_exit = True
                        return

                def announce():
                    while not server.started and not done.wait(.025):
                        pass
                    if server.started and not done.is_set():
                        _event("ready", url="http://" + authority)

                threading.Thread(target=control, name="tas-desktop-control", daemon=True).start()
                readiness = threading.Thread(target=announce, name="tas-desktop-ready", daemon=True)
                readiness.start()
                try:
                    server.run(sockets=[listener])
                except KeyboardInterrupt:
                    pass
                finally:
                    done.set()
                    readiness.join(timeout=1)
                return 0 if server.started else 1
            finally:
                done.set()
                listener.close()
                if app is not None:
                    app.local.api.state.explorer.close()
                if handler is not None:
                    logging.getLogger("uvicorn.error").removeHandler(handler)
                    handler.close()
    except Exception:
        # The launcher's log contains dependency/runtime diagnostics. Never
        # stringify init or exception input, which may contain the credential.
        _event("error", code="startup_failed", message="Explorer's private service could not start. Check the desktop service log or restart the app.")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
