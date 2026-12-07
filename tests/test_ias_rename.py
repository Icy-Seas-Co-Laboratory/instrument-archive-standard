"""The IAS rename preserves existing automation and scientific archive identity."""
from importlib import import_module
from pathlib import Path
import json
import subprocess
import sys
import tomllib

import pytest

from icyseas_ias import Archive, __version__
from icyseas_ias.explorer_workspace import LocalWorkspace, default_workspace


@pytest.mark.parametrize('name', ['archive', 'query', 'config', 'analysis', 'manual_flags', 'cli'])
def test_legacy_import_is_same_module_and_class(name):
    current = import_module('icyseas_ias.' + name)
    previous = import_module('icyseas_telemetry.' + name)
    assert previous is current
    assert previous.__spec__.name == "icyseas_ias." + name
    assert previous.__package__ == "icyseas_ias"
    from icyseas_telemetry import Archive as PreviousArchive
    assert PreviousArchive is Archive


@pytest.mark.parametrize('package', ['icyseas_ias', 'icyseas_telemetry'])
def test_python_module_cli_reports_ias(package):
    result = subprocess.run([sys.executable, '-m', package, '--version'], check=True,
                            capture_output=True, text=True)
    assert result.stdout.strip() == f'IAS {__version__}'
    assert not result.stderr


def test_installed_entrypoints_have_same_backend():
    root = Path(__file__).resolve().parents[1]
    project = tomllib.loads((root / 'pyproject.toml').read_text())['project']
    assert project['name'] == 'icyseas-ias'
    assert project['version'] == __version__
    assert project['scripts']['ias'] == project['scripts']['tas'] == 'icyseas_ias.cli:main'


def test_workspace_selection_reuses_legacy_settings_without_moving_files(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, 'home', classmethod(lambda cls: tmp_path))
    current = tmp_path / 'Documents/IAS Explorer'
    legacy = tmp_path / 'Documents/TAS Explorer'
    assert default_workspace() == current
    workspace = LocalWorkspace(legacy)
    workspace.settings_file.write_text(json.dumps({"archive_root": str(tmp_path / "cruise archives"), "import_root": str(tmp_path / "recovered logs")}))
    settings = workspace.settings_file.read_bytes()
    assert default_workspace() == legacy
    restored = LocalWorkspace(default_workspace())
    assert restored.settings_file.read_bytes() == settings
    assert restored.archive_root == tmp_path / "cruise archives"
    assert restored.import_root == tmp_path / "recovered logs"
    assert not current.exists()
    current.mkdir()
    assert default_workspace() == current
    assert legacy.is_dir()


def test_format_and_processing_identifiers_are_unchanged():
    from icyseas_ias.analysis import ENGINE_VERSION
    from icyseas_ias.config import ArchiveMetadata
    from icyseas_ias.manual_flags import MANUAL_FLAGS_VERSION
    assert ArchiveMetadata.model_fields['format'].default == 'icyseas-tas'
    assert ENGINE_VERSION == 'tas-analysis-2'
    assert MANUAL_FLAGS_VERSION == 'tas-manual-flags-1'
