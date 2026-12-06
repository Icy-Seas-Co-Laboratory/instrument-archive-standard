"""Portable retrieval profiles preserve source data and reject ambiguous edits."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import shutil
from uuid import uuid4

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
import pytest

from icyseas_telemetry import Archive
from icyseas_telemetry.analysis import AnalysisProfile, ENGINE_VERSION, iter_analysis, profile_digest
from icyseas_telemetry.analysis_profiles import (
    AnalysisProfileStore, SaveProfileRequest, create_analysis_profile_router,
)
from icyseas_telemetry.explorer_management import ExplorerManager

EXAMPLE = Path(__file__).resolve().parents[1] / "examples/isiis_dpi/instruments.toml"
CHANNEL = "ctd.01.temperature"


@pytest.fixture
def managed(tmp_path):
    manager = ExplorerManager(tmp_path / "archives", tmp_path / "imports", tmp_path / "state")
    archive = Archive.create(manager.archive_root / "original", EXAMPLE)
    registered = manager.register("original")
    yield manager, archive, registered["id"]
    manager.close()


def profile(name="Reusable CTD", **settings):
    return AnalysisProfile.model_validate({"name": name, "channels": {CHANNEL: {
        "display_name": "Water temperature", "output_units": "degree_Celsius", **settings}}})


def scientific_bytes(root):
    return {str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in root.rglob("*") if path.is_file()
            and "analysis" not in path.relative_to(root).parts and path.name != ".writer.lock"}


def recorded_profile(archive, engine_version="tas-analysis-1"):
    """Write a historical fixture using its original canonical digest format."""
    definition = profile().model_dump(mode="json")
    payload = json.dumps({"engine": engine_version, "profile": definition},
                         sort_keys=True, separators=(",", ":"), allow_nan=False)
    revision = hashlib.sha256(payload.encode()).hexdigest()
    item = {"id": uuid4().hex, "revision": revision, "engine_version": engine_version,
            "created_at": "2026-11-01T00:00:00+00:00", "profile": definition,
            "source_archive": {"deployment_id": str(archive.config.archive.deployment_uuid)}}
    folder = archive.root / "analysis/profiles" / item["id"]
    folder.mkdir(parents=True)
    path = folder / (revision + ".json")
    path.write_text(json.dumps(item, indent=2) + "\n")
    (folder / "latest.json").write_text(json.dumps({"id": item["id"], "revision": revision}))
    return item, path


def test_prior_engine_profiles_remain_readable_and_execute_with_current_engine(managed):
    _, archive, _ = managed
    item, path = recorded_profile(archive)
    before = path.read_bytes()
    store = AnalysisProfileStore(archive)
    assert store.revision(item["id"], item["revision"]) == item
    assert store.latest(item["id"]) == item
    assert store.list() == [item]
    assert profile_digest(item["profile"], engine_version="tas-analysis-1") == item["revision"]
    assert profile_digest(item["profile"]) != item["revision"]
    result = next(iter_analysis(archive, CHANNEL, profile=item["profile"], mode="at", timestamp=0,
                                start=None, end=None))
    assert result["analysis_engine_version"] == ENGINE_VERSION == "tas-analysis-2"
    assert result["analysis_profile_digest"] == profile_digest(item["profile"])
    assert path.read_bytes() == before


def test_resaving_prior_engine_profile_publishes_current_revision_with_cas(managed):
    _, archive, _ = managed
    item, path = recorded_profile(archive)
    before = path.read_bytes()
    scientific_before = scientific_bytes(archive.root)
    store = AnalysisProfileStore(archive)
    upgraded = store.save(SaveProfileRequest(profile=profile(), profile_id=item["id"],
                                            expected_revision=item["revision"]))
    assert upgraded["engine_version"] == ENGINE_VERSION
    assert upgraded["revision"] == profile_digest(profile()) != item["revision"]
    assert upgraded["profile"] == item["profile"]
    assert path.read_bytes() == before
    assert store.revision(item["id"], item["revision"]) == item
    assert store.list() == [upgraded]
    with pytest.raises(HTTPException) as conflict:
        store.save(SaveProfileRequest(profile=profile("Stale edit"), profile_id=item["id"],
                                      expected_revision=item["revision"]))
    assert conflict.value.status_code == 409
    assert scientific_bytes(archive.root) == scientific_before


def test_unknown_future_engine_and_tampered_historical_profiles_are_rejected(managed):
    _, archive, _ = managed
    future, _ = recorded_profile(archive, "tas-analysis-999")
    store = AnalysisProfileStore(archive)
    with pytest.raises(ValueError, match="engine version"):
        store.revision(future["id"], future["revision"])
    old, path = recorded_profile(archive)
    changed = {**old, "profile": {**old["profile"], "name": "Tampered definition"}}
    path.write_text(json.dumps(changed))
    with pytest.raises(ValueError, match="digest"):
        store.revision(old["id"], old["revision"])


def test_create_list_and_revisions_are_portable_without_changing_scientific_bytes(managed, tmp_path):
    _, archive, _ = managed
    before = scientific_bytes(archive.root)
    store = AnalysisProfileStore(archive)
    assert store.list() == []
    first = store.save(SaveProfileRequest(profile=profile()))
    first_path = archive.root / "analysis/profiles" / first["id"] / (first["revision"] + ".json")
    first_bytes = first_path.read_bytes()
    second = store.save(SaveProfileRequest(profile=profile("Reviewed CTD", interpolation={
        "method": "nearest", "max_distance_seconds": 10}), profile_id=first["id"], expected_revision=first["revision"]))
    assert second["revision"] != first["revision"]
    assert first_path.read_bytes() == first_bytes
    assert store.latest(first["id"]) == second
    assert store.revision(first["id"], first["revision"]) == first
    assert store.list() == [second]
    assert scientific_bytes(archive.root) == before
    copied = tmp_path / "copied"
    shutil.copytree(archive.root, copied)
    assert AnalysisProfileStore(Archive.open(copied)).list() == [second]
    assert second["revision"] == profile_digest(profile("Reviewed CTD", interpolation={
        "method": "nearest", "max_distance_seconds": 10}))


def test_updates_require_expected_revision_and_do_not_overwrite_a_concurrent_edit(managed):
    _, archive, _ = managed
    store = AnalysisProfileStore(archive)
    first = store.save(SaveProfileRequest(profile=profile()))
    with pytest.raises(HTTPException) as missing:
        store.save(SaveProfileRequest(profile=profile("Unconditional"), profile_id=first["id"]))
    assert missing.value.status_code == 409
    second = store.save(SaveProfileRequest(profile=profile("First editor"), profile_id=first["id"], expected_revision=first["revision"]))
    with pytest.raises(HTTPException) as conflict:
        store.save(SaveProfileRequest(profile=profile("Second editor"), profile_id=first["id"], expected_revision=first["revision"]))
    assert conflict.value.status_code == 409
    assert store.latest(first["id"]) == second
    same = store.save(SaveProfileRequest(profile=profile("First editor"), profile_id=first["id"], expected_revision=second["revision"]))
    assert same == second


def test_corrupt_content_and_revision_pointers_are_not_trusted(managed):
    _, archive, _ = managed
    store = AnalysisProfileStore(archive)
    item = store.save(SaveProfileRequest(profile=profile()))
    directory = archive.root / "analysis/profiles" / item["id"]
    path = directory / (item["revision"] + ".json")
    changed = json.loads(path.read_text())
    changed["profile"]["channels"][CHANNEL]["scale"] = 2
    path.write_text(json.dumps(changed))
    with pytest.raises(ValueError, match="digest"):
        store.latest(item["id"])
    (directory / "latest.json").write_text(json.dumps({"id": item["id"], "revision": "../../instruments.toml"}))
    with pytest.raises(ValueError, match="revision identifier"):
        store.latest(item["id"])


@pytest.mark.parametrize("identifier", ["../outside", "/absolute", "a\\b", ".", "", "f" * 31])
def test_profile_paths_are_identifiers_not_filesystem_paths(managed, identifier):
    _, archive, _ = managed
    with pytest.raises(ValueError, match="identifier"):
        AnalysisProfileStore(archive).latest(identifier)


def test_symlink_profile_directory_cannot_redirect_a_save(managed, tmp_path):
    _, archive, _ = managed
    outside = tmp_path / "outside"
    outside.mkdir()
    (archive.root / "analysis").symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError, match="symbolic links"):
        AnalysisProfileStore(archive).save(SaveProfileRequest(profile=profile()))
    assert not list(outside.iterdir())


def test_active_writer_prevents_profile_publication(managed):
    _, archive, _ = managed
    with archive.writer():
        with pytest.raises(HTTPException) as busy:
            AnalysisProfileStore(archive).save(SaveProfileRequest(profile=profile()))
    assert busy.value.status_code == 409
    assert AnalysisProfileStore(archive).list() == []


def test_unknown_channel_cannot_be_silently_saved(managed):
    _, archive, _ = managed
    unknown = AnalysisProfile.model_validate({"name": "Unknown", "channels": {"missing.channel": {}}})
    with pytest.raises(ValueError):
        AnalysisProfileStore(archive).save(SaveProfileRequest(profile=unknown))
    assert AnalysisProfileStore(archive).list() == []


def test_profile_api_round_trip_and_actionable_read_only_error(managed, monkeypatch):
    manager, archive, archive_id = managed
    app = FastAPI()

    @app.exception_handler(ValueError)
    async def invalid(_request: Request, error: ValueError):
        return JSONResponse(status_code=422, content={"detail": str(error)})

    app.include_router(create_analysis_profile_router(manager))
    base = f"/explorer/archives/{archive_id}/analysis-profiles"
    with TestClient(app) as client:
        assert client.get(base).json() == {"profiles": []}
        response = client.post(base, json={"profile": profile().model_dump(mode="json")})
        assert response.status_code == 201, response.text
        item = response.json()
        assert client.get(base).json() == {"profiles": [item]}
        assert client.get(f"{base}/{item['id']}/revisions/{item['revision']}").json() == item
        assert client.post(base, json={"profile": profile("Changed").model_dump(mode="json"),
            "profile_id": item["id"], "expected_revision": "0" * 64}).status_code == 409
        assert client.get(f"{base}/{item['id']}/revisions/{'0' * 64}").status_code == 404
        monkeypatch.setattr(AnalysisProfileStore, "save", lambda *_: (_ for _ in ()).throw(PermissionError("read-only")))
        denied = client.post(base, json={"profile": profile().model_dump(mode="json")})
        assert denied.status_code == 403
        assert "read-only" in denied.json()["detail"]
