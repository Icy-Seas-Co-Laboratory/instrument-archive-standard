"""Manual quality decisions are exact, portable, reversible, and acquisition preserving."""
from __future__ import annotations

import errno
import hashlib
import json
from pathlib import Path
import random
import shutil

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from pydantic import ValidationError
import pytest

from icyseas_telemetry import Archive
from icyseas_telemetry.explorer_management import ExplorerManager
from icyseas_telemetry.manual_flags import (
    EMPTY_REVISION, FlagRequest, ManualFlagSnapshot, ManualFlagStore, RetractRequest,
    create_manual_flag_router, latest_revision, load_manual_flags,
)
from icyseas_telemetry.timeutil import MAX_NS, parse_ns

EXAMPLE = Path(__file__).resolve().parents[1] / "examples/isiis_dpi/instruments.toml"
CHANNEL = "ctd.01.temperature"
HIDDEN_CHANNEL = "ctd.01.pressure"


@pytest.fixture
def managed(tmp_path):
    manager = ExplorerManager(tmp_path / "archives", tmp_path / "imports", tmp_path / "state")
    archive = Archive.create(manager.archive_root / "original", EXAMPLE)
    registered = manager.register("original")
    yield manager, archive, registered["id"]
    manager.close()


def request(revision=EMPTY_REVISION, **changes):
    return FlagRequest.model_validate({"start": "2022-07-22T02:07:18.470000001Z",
        "end": "2022-07-22T03:07:18.470000002Z", "channels": [CHANNEL, HIDDEN_CHANNEL],
        "flag": 4, "reason": "Sensor fouled during deployment", "reviewer": "A. Scientist",
        "expected_revision": revision, **changes})


def source_digest(root):
    return {str(path.relative_to(root)): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in root.rglob("*") if path.is_file()
            and "analysis" not in path.relative_to(root).parts and path.name != ".writer.lock"}


def test_revisions_history_retraction_and_copy_preserve_acquisitions(managed, tmp_path):
    _, archive, _ = managed
    original = source_digest(archive.root)
    store = ManualFlagStore(archive)
    assert store.snapshot() == {"revision": EMPTY_REVISION, "flags": []}
    first = store.save(request())
    first_path = archive.root / "analysis/manual-flags" / (first["revision"] + ".json")
    first_bytes = first_path.read_bytes()
    item = first["flag"]
    assert item["start_ns"] == str(parse_ns("2022-07-22T02:07:18.470000001Z"))
    assert item["channels"] == sorted([CHANNEL, HIDDEN_CHANNEL])
    second = store.save(request(first["revision"], flag=3, reason="Reviewed fouling boundaries"), item["id"])
    third = store.retract(item["id"], RetractRequest(expected_revision=second["revision"],
        reason="Inspection confirmed a clean sensor", reviewer="B. Scientist"))
    assert first_path.read_bytes() == first_bytes
    assert third["flag"]["active"] is False
    assert third["flag"]["reason"] == second["flag"]["reason"]
    assert third["flag"]["created_at"] == first["flag"]["created_at"]
    assert not load_manual_flags(archive.root).has_flags
    assert load_manual_flags(archive.root, first["revision"]).flags == first["flags"]
    assert load_manual_flags(archive.root, EMPTY_REVISION).flags == []
    history = store.history(item["id"])["history"]
    assert [event["operation"] for event in history] == ["create", "revise", "retract"]
    assert history[0]["before"] is None
    assert history[-1]["reason"] == "Inspection confirmed a clean sensor"
    assert history[-1]["before"] == second["flag"]
    assert history[-1]["after"] == third["flag"]
    assert source_digest(archive.root) == original
    copied = tmp_path / "portable"
    shutil.copytree(archive.root, copied)
    assert ManualFlagStore(Archive.open(copied)).snapshot() == store.snapshot()
    assert ManualFlagStore(Archive.open(copied)).history(item["id"]) == store.history(item["id"])
    # Revising a retracted interval is an explicit, audited undo.
    undone = store.save(request(third["revision"]), item["id"])
    assert undone["flag"]["active"] is True


def test_nanosecond_boundaries_overlap_and_hidden_channels(managed):
    _, archive, _ = managed
    store = ManualFlagStore(archive)
    one = store.save(request(start="100", end="200"))
    two = store.save(request(one["revision"], start=150, end=250, flag=3, channels=[CHANNEL]))
    snapshot = load_manual_flags(archive.root)
    assert snapshot.has_flags
    assert snapshot.matching(CHANNEL, 99) == []
    assert snapshot.matching(CHANNEL, 100) == [one["flag"]]
    assert len(snapshot.matching(CHANNEL, 199)) == 2
    assert snapshot.matching(CHANNEL, 200) == [two["flag"]]
    assert snapshot.matching(HIDDEN_CHANNEL, 199) == [one["flag"]]
    assert snapshot.matching(HIDDEN_CHANNEL, 200) == []
    assert snapshot.overlapping(CHANNEL, 50, 100) == []
    assert snapshot.overlapping(CHANNEL, 250, 300) == []
    assert len(snapshot.overlapping(CHANNEL, 199, 201)) == 2
    assert snapshot.overlapping(CHANNEL, 250, 250) == []
    snapshot.flags[0]["channels"].clear()
    found = snapshot.matching(HIDDEN_CHANNEL, 100)
    found[0]["reason"] = "Modified outside snapshot"
    assert snapshot.matching(HIDDEN_CHANNEL, 100) == [one["flag"]]


def test_interval_index_matches_brute_force_for_nested_disjoint_and_overlapping_flags():
    rng = random.Random(831)
    records = [{"id": f"{number:032x}", "start_ns": str(start), "end_ns": str(start + rng.randrange(1, 200)),
                "channels": [CHANNEL], "flag": 3, "active": number % 11 != 0}
               for number, start in enumerate(rng.randrange(-500, 500) for _ in range(2000))]
    snapshot = ManualFlagSnapshot("0" * 64, records)
    for _ in range(120):
        start = rng.randrange(-600, 700)
        end = start + rng.randrange(1, 150)
        expected = sorted(row["id"] for row in records if row["active"]
                          and int(row["start_ns"]) <= start < int(row["end_ns"]))
        assert [row["id"] for row in snapshot.matching(CHANNEL, start)] == expected
        expected = sorted(row["id"] for row in records if row["active"]
                          and int(row["start_ns"]) < end and int(row["end_ns"]) > start)
        assert [row["id"] for row in snapshot.overlapping(CHANNEL, start, end)] == expected


@pytest.mark.parametrize("qc,expected", [(1, 3), (2, 3), (3, 3), (4, 4), (9, 9)])
def test_overlay_preserves_source_and_never_weakens_existing_output_qc(managed, qc, expected):
    _, archive, _ = managed
    saved = ManualFlagStore(archive).save(request(start=100, end=200, flag=3))
    snapshot = load_manual_flags(archive.root)
    source = {"event_time_ns": 150, "qc": qc, "qc_results": {"range": {"flag": qc}}, "usable": True}
    result = snapshot.apply(source, CHANNEL)
    assert result["qc"] == expected
    assert result["manual_qc"] == 3
    assert result["original_qc"] == qc
    assert result["original_qc_results"] == {"range": {"flag": qc}}
    assert result["manual_flags"] == saved["flags"]
    assert result["manual_flags_revision"] == saved["revision"]
    result["qc_results"]["range"]["flag"] = 9
    assert source["qc_results"]["range"]["flag"] == qc
    processed = {"timestamp_ns": 150, "qc": 9, "original_qc": 1,
                 "qc_results": {}, "original_qc_results": {"range": {"flag": 1}}}
    annotated = snapshot.apply(processed, CHANNEL, timefield="timestamp_ns")
    assert annotated["qc"] == 9
    assert annotated["original_qc"] == 1
    assert annotated["original_qc_results"] == processed["original_qc_results"]
    assert snapshot.apply({"event_time_ns": 200, "qc": 1}, CHANNEL) == {"event_time_ns": 200, "qc": 1}
    assert ManualFlagSnapshot().apply(source, CHANNEL) == source


def test_cas_writer_conflicts_unknown_channels_and_missing_identifiers(managed):
    _, archive, _ = managed
    store = ManualFlagStore(archive)
    with archive.writer():
        with pytest.raises(HTTPException) as busy:
            store.save(request())
        assert busy.value.status_code == 409
    assert store.snapshot()["revision"] == EMPTY_REVISION
    first = store.save(request())
    with pytest.raises(HTTPException) as stale:
        store.save(request())
    assert stale.value.status_code == 409
    assert store.snapshot()["revision"] == first["revision"]
    with pytest.raises(ValueError, match="Unknown.*channels"):
        store.save(request(first["revision"], channels=["does.not.exist"]))
    with pytest.raises(HTTPException) as missing:
        store.save(request(first["revision"]), "0" * 32)
    assert missing.value.status_code == 404
    with pytest.raises(HTTPException) as missing:
        load_manual_flags(archive.root, "0" * 64)
    assert missing.value.status_code == 404
    with pytest.raises(ValueError, match="identifier"):
        store.history("../../outside")
    with pytest.raises(ValueError, match="identity"):
        load_manual_flags(archive.root, "../../outside")


@pytest.mark.parametrize("changes", [
    {"start": "2022-07-22T02:07:18"}, {"start": 100.1}, {"start": True},
    {"start": "200", "end": "200"}, {"start": 201, "end": 200},
    {"reason": "   "}, {"flag": 2}, {"flag": 3.0}, {"channels": []},
    {"channels": [CHANNEL, CHANNEL]}, {"start": str(MAX_NS + 1)},
])
def test_request_validation_rejects_ambiguous_or_invalid_scientific_decisions(changes):
    with pytest.raises((ValueError, ValidationError)):
        request(**changes)


def test_offsets_and_maximum_exclusive_end_are_exact():
    stamp = request(start="2022-07-22T04:07:18.470000001+02:00")
    assert parse_ns(stamp.start) == parse_ns("2022-07-22T02:07:18.470000001Z")
    assert request(start=str(MAX_NS), end=str(MAX_NS + 1)).end == str(MAX_NS + 1)


def test_corruption_invalidates_cached_revision_and_invalid_head_is_rejected(managed):
    _, archive, _ = managed
    saved = ManualFlagStore(archive).save(request())
    snapshot = load_manual_flags(archive.root)
    assert load_manual_flags(archive.root) is snapshot
    folder = archive.root / "analysis/manual-flags"
    path = folder / (saved["revision"] + ".json")
    changed = json.loads(path.read_text())
    changed["flags"][0]["reason"] = "Tampered metadata"
    path.write_text(json.dumps(changed))
    with pytest.raises(ValueError, match="digest"):
        load_manual_flags(archive.root)
    (folder / "head.json").write_text(json.dumps({"revision": "../../instruments.toml"}))
    with pytest.raises(ValueError, match="pointer"):
        latest_revision(archive.root)


@pytest.mark.parametrize("component", ["analysis", "head", "revision", "writer"])
def test_symbolic_links_cannot_redirect_reads_or_writes(managed, tmp_path, component):
    _, archive, _ = managed
    outside = tmp_path / "outside"
    outside.mkdir()
    if component == "analysis":
        (archive.root / "analysis").symlink_to(outside, target_is_directory=True)
    elif component == "writer":
        (archive.root / ".writer.lock").symlink_to(outside / "lock")
    else:
        saved = ManualFlagStore(archive).save(request())
        folder = archive.root / "analysis/manual-flags"
        path = folder / ("head.json" if component == "head" else saved["revision"] + ".json")
        path.unlink()
        path.symlink_to(outside / "content.json")
    with pytest.raises(ValueError, match="symbolic link"):
        if component in {"analysis", "writer"}:
            ManualFlagStore(archive).save(request())
        else:
            load_manual_flags(archive.root)
    assert not list(outside.iterdir())


def test_api_round_trip_conflicts_history_and_read_only_error(managed, monkeypatch):
    manager, _, archive_id = managed
    app = FastAPI()

    @app.exception_handler(ValueError)
    async def invalid(_request: Request, error: ValueError):
        return JSONResponse(status_code=422, content={"detail": str(error)})

    app.include_router(create_manual_flag_router(manager))
    base = f"/explorer/archives/{archive_id}/manual-flags"
    with TestClient(app) as client:
        assert client.get(base).json() == {"revision": EMPTY_REVISION, "flags": []}
        response = client.post(base, json=request().model_dump())
        assert response.status_code == 201, response.text
        first = response.json()
        assert client.get(base).json() == {"revision": first["revision"], "flags": first["flags"]}
        assert client.post(base, json=request().model_dump()).status_code == 409
        revised = client.patch(f"{base}/{first['flag']['id']}", json=request(first["revision"], flag=3).model_dump())
        assert revised.status_code == 200, revised.text
        retracted = client.post(f"{base}/{first['flag']['id']}/retract", json={
            "expected_revision": revised.json()["revision"], "reason": "Review complete"})
        assert retracted.status_code == 200, retracted.text
        history = client.get(f"{base}/{first['flag']['id']}/history")
        assert [item["operation"] for item in history.json()["history"]] == ["create", "revise", "retract"]
        assert client.post(base, json=request(retracted.json()["revision"], channels=["unknown"]).model_dump()).status_code == 422
        assert client.get(f"{base}/{'0' * 32}/history").status_code == 404
        monkeypatch.setattr(ManualFlagStore, "save", lambda *_: (_ for _ in ()).throw(PermissionError(errno.EACCES, "read-only")))
        denied = client.post(base, json=request(retracted.json()["revision"]).model_dump())
        assert denied.status_code == 403
        assert "read-only" in denied.json()["detail"]
