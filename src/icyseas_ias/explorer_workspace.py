"""Local workspace information, sample data, and explicit native folder choices."""
from __future__ import annotations

from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict
from typing import Literal

from .explorer_management import _save


def default_workspace() -> Path:
    """Prefer the IAS workspace, reusing an existing TAS workspace in place.

    Renaming the application must never orphan its remembered archive roots or
    move potentially large user data. An explicit --workspace always wins.
    """
    documents = Path.home() / "Documents"
    current = documents / "IAS Explorer"
    legacy = documents / "TAS Explorer"
    return current if current.exists() or not legacy.is_dir() else legacy


class FolderChoice(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["archives", "imports"]


def folder_picker_available() -> bool:
    if sys.platform == "darwin":
        return bool(shutil.which("osascript"))
    if sys.platform == "win32":
        return bool(shutil.which("powershell"))
    return bool(os.environ.get("DISPLAY") and shutil.which("zenity"))


def choose_folder(kind: str) -> Path | None:
    """Run only fixed native-dialog programs; file paths never become code."""
    title = "Choose a folder containing IAS archives" if kind == "archives" else "Choose a folder containing source data"
    if sys.platform == "darwin":
        command = ["osascript", "-e", f'POSIX path of (choose folder with prompt "{title}")']
    elif sys.platform == "win32":
        command = ["powershell", "-NoProfile", "-STA", "-Command",
                   "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
                   "Add-Type -AssemblyName System.Windows.Forms; "
                   "$dialog = New-Object System.Windows.Forms.FolderBrowserDialog; "
                   f"$dialog.Description = '{title}'; "
                   "if ($dialog.ShowDialog() -eq 'OK') { Write-Output $dialog.SelectedPath } else { exit 1 }"]
    else:
        command = ["zenity", "--file-selection", "--directory", "--title", title]
    result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", timeout=300)
    if result.returncode:
        if "(-128)" in result.stderr or (sys.platform != "darwin" and result.returncode == 1):
            return None
        raise ValueError("The folder chooser could not open. Use ias open --archive-root or --import-root instead.")
    value = result.stdout.strip()
    if not value:
        return None
    return selected_folder(kind, value)


def selected_folder(kind: str, value: str | Path) -> Path:
    """Validate a native choice without following aliases into another tree."""
    path = Path(value)
    if not path.is_absolute():
        raise ValueError("Choose an absolute folder location.")
    path = path.absolute()
    if not path.is_dir() or any(parent.is_symlink() for parent in (path, *path.parents)):
        raise ValueError("Choose an existing folder without symbolic links.")
    # Selecting a single archive is a natural action. Its parent is the catalog
    # root, so the existing containment and discovery rules remain authoritative.
    if kind == "archives" and (path / "instruments.toml").is_file():
        path = path.parent
    return path.resolve()


class LocalWorkspace:
    """Remember explicit roots while keeping each archive catalog independent."""

    def __init__(self, workspace: Path, archive_root: Path | None = None, import_root: Path | None = None):
        self.root = workspace.expanduser().resolve()
        self.state_root = self.root / "state"
        self.state_root.mkdir(parents=True, exist_ok=True)
        self.settings_file = self.state_root / "workspace.json"
        saved = json.loads(self.settings_file.read_text()) if self.settings_file.exists() else {}
        self.archive_root = Path(archive_root or saved.get("archive_root") or self.root / "archives").expanduser().resolve()
        self.import_root = Path(import_root or saved.get("import_root") or self.root / "imports").expanduser().resolve()
        for path in (self.archive_root, self.import_root):
            path.mkdir(parents=True, exist_ok=True)
        self.active_requests = 0
        self._choosing = threading.Lock()
        self.instance_id = ""
        self.desktop = False

    def attach(self, manager):
        self.manager = manager
        manager._friendly_shutdown = True
        self._catalog(self.archive_root)
        self._remember()

    def _catalog(self, root: Path):
        manager = self.manager
        namespace = self.state_root / "catalogs" / sha256(str(root).encode()).hexdigest()
        namespace.mkdir(parents=True, exist_ok=True)
        registry_file, inspections_file = namespace / "archives.json", namespace / "inspections.json"
        # Read before changing live state; malformed saved state cannot leave a
        # partially switched catalog or reinterpret labels under another root.
        registry = json.loads(registry_file.read_text()) if registry_file.exists() else {}
        inspections = json.loads(inspections_file.read_text()) if inspections_file.exists() else {}
        jobs_root = namespace / "jobs"
        jobs_root.mkdir(exist_ok=True)
        jobs = manager._read_jobs(jobs_root)
        with manager._lock:
            manager.archive_root = root
            manager.registry_file, manager.inspections_file = registry_file, inspections_file
            manager.registry, manager._inspections = registry, inspections
            manager.jobs_root, manager.jobs = jobs_root, jobs
            manager._validation_completed.clear()
        self.archive_root = root

    def _remember(self):
        _save(self.settings_file, {"archive_root": str(self.archive_root), "import_root": str(self.import_root)})

    def idle(self) -> bool:
        with self.manager._lock:
            return not any(job["status"] in {"queued", "running"} for job in self.manager.jobs.values())

    def info(self):
        return {"archive_root": str(self.archive_root), "import_root": str(self.import_root),
                "state_root": str(self.state_root), "local_launcher": True,
                "can_choose_folders": self.desktop or folder_picker_available(), "can_change_roots": self.idle(),
                "desktop": self.desktop}

    def set_folder(self, kind: str, value: str | Path):
        if kind not in {"archives", "imports"}:
            raise ValueError("Choose either archives or imports.")
        path = selected_folder(kind, value)
        # This method runs on the server loop, without an await. New requests
        # cannot start midway through switching live catalog roots.
        if self.active_requests > 1 or not self.idle():
            raise HTTPException(409, "Another operation is using this workspace. Let it finish, then choose the folder again.")
        old_archive, old_import = self.archive_root, self.import_root
        try:
            if kind == "archives":
                self._catalog(path)
            else:
                self.import_root = self.manager.import_root = path
            self._remember()
        except OSError:
            if kind == "archives":
                self._catalog(old_archive)
            self.import_root = self.manager.import_root = old_import
            raise
        return {**self.info(), "cancelled": False}

    async def select(self, kind):
        import anyio
        if not folder_picker_available():
            raise HTTPException(409, "A native folder chooser is unavailable. Restart with --archive-root or --import-root.")
        if not self._choosing.acquire(blocking=False):
            raise HTTPException(409, "A folder chooser is already open. Complete or cancel it first.")
        try:
            if not self.idle():
                raise HTTPException(409, "Wait for the current import to finish before changing folders.")
            try:
                path = await anyio.to_thread.run_sync(choose_folder, kind)
            except subprocess.TimeoutExpired:
                raise HTTPException(408, "The folder chooser timed out. Try again.")
            if path is None:
                return {**self.info(), "cancelled": True}
            return self.set_folder(kind, path)
        finally:
            self._choosing.release()


def create_workspace_router(manager, local: LocalWorkspace | None = None):
    router = APIRouter(prefix="/explorer/workspace", tags=["Workspace"])
    demo_lock = threading.Lock()

    @router.get("")
    def info():
        if local:
            return local.info()
        return {"archive_root": str(manager.archive_root), "import_root": str(manager.import_root),
                "state_root": str(manager.state_root), "local_launcher": False,
                "can_choose_folders": False, "can_change_roots": False}

    @router.get("/health")
    def health():
        return {"application": "IAS Explorer", "instance_id": local.instance_id if local else None}

    @router.post("/choose-folder")
    async def select(body: FolderChoice):
        if not local:
            raise HTTPException(409, "Folder selection is available when Explorer is launched with ias open.")
        return await local.select(body.kind)

    @router.post("/demo", status_code=201)
    def demo():
        from .demo import create_demo
        with demo_lock, manager._lock:
            state = manager.state_root / "sample-archives.json"
            saved = json.loads(state.read_text()) if state.exists() else {}
            key = str(manager.archive_root)
            if key in saved and (manager.archive_root / saved[key]).is_dir():
                return manager.register(saved[key])
            name, index = "sample-data", 1
            reserved = {job["name"] for job in manager.jobs.values()}
            while (manager.archive_root / name).exists() or name in reserved:
                index += 1
                name = f"sample-data-{index}"
            create_demo(manager.archive_root / name)
            summary = manager.register(name)
            saved[key] = name
            _save(state, saved)
            return summary

    return router
