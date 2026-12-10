"""The same retrieval profile drives plots, observation pages, and reusable exports."""
from __future__ import annotations

import csv
from hashlib import sha256
import io
import json
from pathlib import Path
import time

from fastapi.testclient import TestClient
import pytest

from icyseas_ias import Archive
from icyseas_ias.analysis import AnalysisProfile, profile_digest
from icyseas_ias.analysis_profiles import AnalysisProfileStore, SaveProfileRequest
from icyseas_ias.explorer_management import _archive_snapshot, create_explorer_app
from icyseas_ias.explorer_queries import CSV_FIELDS, _metadata_fingerprint
from test_query_api import CONFIG

BASE = 1767312000000000001
CHANNEL = "test.01.temperature"
STREAM = "test.01.data"


def profile(**changes):
    channel = {"display_name": "Processed temperature", "output_units": "scaled_degree_Celsius",
        "scale": 2, "offset": 10,
        "smoothing": {"method": "mean", "window_seconds": 9, "alignment": "centered", "min_samples": 1},
        "interpolation": {"method": "linear", "max_gap_seconds": 20},
        "flags": {"gross_range": {"fail": [-100, 25]}}, **changes}
    return AnalysisProfile.model_validate({"name": "Reusable temperature", "channels": {CHANNEL: channel}})


@pytest.fixture
def workspace(tmp_path):
    app = create_explorer_app(tmp_path / "archives", tmp_path / "imports", tmp_path / "state")
    configuration = tmp_path / "configuration.toml"
    # The archive's original maximum gap is deliberately shorter than the
    # reviewed analysis profile, so applying that old policy a second time is visible.
    configuration.write_text(CONFIG.replace("max_gap_seconds = 15", "max_gap_seconds = 2").replace(
        'units = "degree_Celsius"', 'units = "degree_Celsius"\nstandard_name = "sea_water_temperature"'))
    archive = Archive.create(tmp_path / "archives/data", configuration)
    with archive.writer() as writer:
        for second, value in [(0, 0), (4, 4), (10, 10)]:
            writer.append(STREAM, json.dumps({"temperature": value, "heading": 0}),
                event_time_ns=BASE + second * 10**9, acquisition_time_ns=BASE + second * 10**9 + 99)
        writer.seal()
    item = app.state.explorer.register("data")
    with TestClient(app) as client:
        yield archive, client, f"/explorer/archives/{item['id']}", tmp_path


def request(selected=None, **changes):
    return {"channels": [CHANNEL], "mode": "series", "start": str(BASE + 4 * 10**9),
        "end": str(BASE + 11 * 10**9), "step_seconds": 3,
        "analysis": (selected or profile()).model_dump(mode="json"), **changes}


def post_query(client, base, payload):
    response = client.post(base + "/query", json=payload)
    assert response.status_code == 200, response.text
    return response.json()


def pages(client, base, payload, **options):
    result, cursor = [], None
    while True:
        response = client.post(base + "/observations", json={**payload, "page_size": 1, **options, "cursor": cursor})
        assert response.status_code == 200, response.text
        page = response.json()
        result.extend(page["rows"])
        if not page["has_more"]:
            return result
        assert page["next_cursor"] != cursor
        cursor = page["next_cursor"]


def finish_export(client, base, job):
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        response = client.get(base + "/exports/" + job)
        assert response.status_code == 200, response.text
        result = response.json()
        if result["status"] in {"complete", "failed", "cancelled"}:
            return result
        time.sleep(.01)
    pytest.fail("The profiled export did not finish")


def test_profile_plot_pages_and_csv_are_identical_with_an_exportable_manifest(workspace):
    archive, client, base, _ = workspace
    selected = profile()
    payload = request(selected)
    plotted = post_query(client, base, payload)
    series = plotted["series"][0]
    rows = series["rows"]
    assert plotted["analysis_profile_digest"] == profile_digest(selected)
    assert series["units"] == "scaled_degree_Celsius"
    assert series["display_name"] == "Processed temperature"
    assert [float(row["value"]) for row in rows] == pytest.approx([14, 22, 30])
    assert [row["timestamp_ns"] for row in rows] == [str(BASE + second * 10**9) for second in [4, 7, 10]]
    assert [row["qc"] for row in rows] == [1, 1, 4]
    assert [row["source_qc"] for row in rows] == [1, 1, 1]
    assert [row["output_qc"] for row in rows] == [1, 1, 4]
    observed = pages(client, base, payload)
    for plotted_row, paged in zip(rows, observed):
        for field in ["timestamp_ns", "value", "qc", "source_qc", "output_qc", "analysis_profile_digest"]:
            assert paged[field] == plotted_row[field]
    response = client.post(base + "/exports", json=payload)
    assert response.status_code == 202, response.text
    job = finish_export(client, base, response.json()["job_id"])
    assert job["status"] == "complete", job
    downloaded = client.get(base + "/exports/" + job["job_id"] + "/download")
    manifest = client.get(base + "/exports/" + job["job_id"] + "/manifest")
    assert downloaded.status_code == manifest.status_code == 200
    exported = list(csv.DictReader(io.StringIO(downloaded.text)))
    assert [float(row["value"]) for row in exported] == pytest.approx([14, 22, 30])
    assert [row["timestamp_ns"] for row in exported] == [row["timestamp_ns"] for row in rows]
    assert [int(row["qc"]) for row in exported] == [row["qc"] for row in rows]
    assert {row["analysis_profile_digest"] for row in exported} == {profile_digest(selected)}
    assert all(json.loads(row["analysis_context"]) for row in exported)
    metadata = manifest.json()
    assert metadata["analysis_profile"] == selected.model_dump(mode="json")
    assert metadata["analysis_profile_digest"] == profile_digest(selected)
    assert metadata["csv"]["sha256"] == sha256(downloaded.content).hexdigest()
    assert metadata["csv"]["rows"] == len(exported) == 3
    assert metadata["archive"]["deployment_id"] == str(archive.config.archive.deployment_uuid)
    assert metadata["source_configurations"]


def test_profile_cache_identity_and_paging_preserve_filter_context(workspace):
    _, client, base, _ = workspace
    payload = request()
    first = post_query(client, base, payload)["series"][0]
    second = post_query(client, base, payload)["series"][0]
    assert not first["cache_hit"] and second["cache_hit"]
    modified = post_query(client, base, request(profile(offset=11)))["series"][0]
    assert not modified["cache_hit"]
    assert [row["value"] for row in modified["rows"]] == pytest.approx([15, 23, 31])
    accepted = pages(client, base, payload, qc_filter="accepted")
    assert [row["value"] for row in accepted] == pytest.approx([14, 22])
    # The filter at source time 4 includes the original source at time 0,
    # outside the requested range. A clipped window would incorrectly yield 18.
    assert first["rows"][0]["value"] == 14
    page = client.post(base + "/observations", json={**payload, "page_size": 1}).json()
    changed = client.post(base + "/observations", json={**request(profile(offset=11)),
        "page_size": 1, "cursor": page["next_cursor"]})
    assert changed.status_code == 409


def test_processed_plots_do_not_reapply_the_old_archived_gap_policy(workspace):
    _, client, base, _ = workspace
    rows = post_query(client, base, request())["series"][0]["rows"]
    assert rows[1]["value"] == 22
    assert not rows[1]["break_before"]
    assert not rows[1]["data_gap"]


def test_no_analysis_retains_original_values_flags_and_csv_columns(workspace):
    archive, client, base, _ = workspace
    plotted = post_query(client, base, {"channels": [CHANNEL], "mode": "native"})
    assert "analysis_profile_digest" not in plotted
    assert [row["value"] for row in plotted["series"][0]["rows"]] == [0, 4, 10]
    assert all("analysis_profile_digest" not in row for row in plotted["series"][0]["rows"])
    response = client.post(base + "/exports", json={"channels": [CHANNEL], "mode": "native"})
    assert response.status_code == 202
    job = finish_export(client, base, response.json()["job_id"])
    assert job["status"] == "complete", job
    downloaded = client.get(base + "/exports/" + job["job_id"] + "/download")
    reader = csv.DictReader(io.StringIO(downloaded.text))
    rows = list(reader)
    assert reader.fieldnames == CSV_FIELDS
    assert [float(row["value"]) for row in rows] == [0, 4, 10]
    assert [row["value"] for row in archive.observations(CHANNEL)] == [0, 4, 10]


def test_saving_profiles_and_windows_style_lock_updates_do_not_invalidate_science(workspace):
    archive, client, base, _ = workspace
    before = _archive_snapshot(archive.root)["fingerprint"]
    metadata = _metadata_fingerprint(archive)
    response = client.post(base + "/analysis-profiles", json={"profile": profile().model_dump(mode="json")})
    assert response.status_code == 201, response.text
    # Windows advisory lock acquisition writes its coordination byte each time.
    (archive.root / ".writer.lock").write_bytes(b"0")
    assert _archive_snapshot(archive.root)["fingerprint"] == before
    assert _metadata_fingerprint(archive) == metadata
    listed = client.get(base + "/analysis-profiles")
    assert listed.status_code == 200 and listed.json()["profiles"][0]["revision"] == response.json()["revision"]


def test_compact_snapshot_preserves_profile_revisions_byte_for_byte(workspace):
    archive, client, base, root = workspace
    response = client.post(base + "/analysis-profiles", json={"profile": profile().model_dump(mode="json")})
    assert response.status_code == 201, response.text
    original = {str(path.relative_to(archive.root)): path.read_bytes()
        for path in (archive.root / "analysis").rglob("*") if path.is_file()}
    destination = root / "portable"
    archive.compact(destination, segment_format="sqlite", retention="inline")
    copied = {str(path.relative_to(destination)): path.read_bytes()
        for path in (destination / "analysis").rglob("*") if path.is_file()}
    assert copied == original
    assert AnalysisProfileStore(Archive.open(destination)).list()[0]["revision"] == response.json()["revision"]


def test_native_pages_and_csv_retain_untimed_acquisitions_without_fabricating_time(workspace):
    archive, client, base, _ = workspace
    with archive.writer() as writer:
        writer.append(STREAM, json.dumps({"temperature": 6, "heading": 0}),
            event_time_ns=None, acquisition_time_ns=BASE + 20 * 10**9)
        writer.seal()
    payload = {"channels": [CHANNEL], "mode": "native", "analysis": profile().model_dump(mode="json")}
    observed = pages(client, base, payload)
    untimed = [row for row in observed if row["timestamp_ns"] is None]
    assert len(observed) == 4 and len(untimed) == 1
    assert untimed[0]["native_value"] == 6
    assert untimed[0].get("event_time_ns") is None
    assert untimed[0]["analysis_profile_digest"] == profile_digest(profile())
    assert untimed[0]["usable"] is False
    assert untimed[0]["reason"]
    response = client.post(base + "/exports", json=payload)
    assert response.status_code == 202, response.text
    job = finish_export(client, base, response.json()["job_id"])
    assert job["status"] == "complete", job
    downloaded = client.get(base + "/exports/" + job["job_id"] + "/download")
    exported = list(csv.DictReader(io.StringIO(downloaded.text)))
    missing_time = [row for row in exported if not row["timestamp_ns"]]
    assert len(exported) == 4 and len(missing_time) == 1
    assert float(missing_time[0]["native_value"]) == 6
    assert missing_time[0]["event_time_ns"] == ""


def test_native_analysis_preserves_duplicate_acquisitions_and_point_mode_uses_the_winner(workspace):
    archive, client, base, _ = workspace
    with archive.writer() as writer:
        for index, value in enumerate([6, 8, 9]):
            writer.append(STREAM, json.dumps({"temperature": value, "heading": 0}),
                event_time_ns=BASE + 4 * 10**9, acquisition_time_ns=BASE + (30 + index) * 10**9)
        writer.seal()
    selected = profile(scale=1, offset=0, output_units="degree_Celsius", smoothing={"method": "none"}, flags=None)
    payload = {"channels": [CHANNEL], "mode": "native", "analysis": selected.model_dump(mode="json")}
    observed = pages(client, base, payload)
    assert len(observed) == 6
    assert len({(row["segment_uuid"], row["sample_id"]) for row in observed}) == 6
    duplicated = [row for row in observed if row["timestamp_ns"] == str(BASE + 4 * 10**9)]
    assert [row["value"] for row in duplicated] == [4, 6, 8, 9]
    instant = post_query(client, base, {**payload, "mode": "at", "timestamp": str(BASE + 4 * 10**9)})
    assert instant["series"][0]["rows"][0]["value"] == 9
    response = client.post(base + "/exports", json=payload)
    assert response.status_code == 202
    job = finish_export(client, base, response.json()["job_id"])
    assert job["status"] == "complete", job
    downloaded = client.get(base + "/exports/" + job["job_id"] + "/download")
    assert len(list(csv.DictReader(io.StringIO(downloaded.text)))) == 6


def test_record_recipe_stage_order_quality_and_replay(workspace):
    from icyseas_ias.replay import replay_recipe

    archive, client, base, root = workspace
    assert client.get(base + "/transformations").status_code == 200
    # x² before a centered mean differs from squaring the smoothed raw observations.
    steps = [
        {"formula": "polynomial", "version": 1, "stage": "transform", "stream": STREAM,
         "inputs": {"value": CHANNEL}, "output": "test.before", "output_units": "degree_Celsius",
         "parameters": {"coefficients": [0, 0, 1]}, "filter_range": [0, 50]},
        {"formula": "polynomial", "version": 1, "stage": "derived", "stream": STREAM,
         "inputs": {"value": CHANNEL}, "output": "test.after", "output_units": "degree_Celsius",
         "parameters": {"coefficients": [0, 0, 1]}},
    ]
    smooth = {"smoothing": {"method": "mean", "window_seconds": 8}}
    spec = AnalysisProfile.model_validate({"name": "Stage order", "transformations": steps,
                                           "channels": {CHANNEL: smooth, "test.before": smooth}})
    payload = {"channels": ["test.before", "test.after"], "mode": "native",
               "analysis": spec.model_dump(mode="json")}
    plotted = post_query(client, base, payload)
    assert [[row["value"] for row in item["rows"]] for item in plotted["series"]] == [
        [8, 8, None], [4, 4, 100],
    ]
    assert plotted["series"][0]["rows"][-1]["reason"] == "transformed_range_filter:test.before"
    assert [row["value"] for row in pages(client, base, {**payload, "channels": ["test.after"]})] == [4, 4, 100]
    python_rows = list(archive.iter_processed(spec, mode="native", channels=payload["channels"]))
    result = client.post(base + "/exports", json=payload)
    assert result.status_code == 202, result.text
    job_id = result.json()["job_id"]
    job = finish_export(client, base, job_id)
    assert job["status"] == "complete", job
    manifest = client.get(base + "/exports/" + job_id + "/manifest").json()
    assert manifest["transformations"]["formulas"][0]["id"] == "polynomial"
    exported = client.get(base + "/exports/" + job_id + "/download").text
    assert [float(row["value"]) if row["value"] else None for row in csv.DictReader(io.StringIO(exported))] == [
        row["value"] for row in python_rows
    ]
    # Replacing the current named recipe cannot affect a pinned export.
    store = AnalysisProfileStore(archive)
    initial = store.save(SaveProfileRequest(profile=spec))
    store.save(SaveProfileRequest(profile=profile(), profile_id=initial["id"],
                                  expected_revision=initial["revision"]))
    import shutil
    copied = Archive.open(shutil.copytree(archive.root, root / "copied"))
    assert [row["value"] for row in replay_recipe(copied, manifest)] == [row["value"] for row in python_rows]
    manifest["transformations"]["formulas"][0]["digest"] = "0" * 64
    with pytest.raises(ValueError, match="implementation"):
        list(replay_recipe(archive, manifest))


def test_ctd_recipe_uses_same_record_through_duplicate_timestamps(tmp_path):
    import gsw

    conductivity, temperature, pressure = "test.01.conductivity", CHANNEL, "test.01.pressure"
    config = tmp_path / "ctd.toml"
    config.write_text(CONFIG.replace('units = "degree_Celsius"', 'units = "degree_Celsius"\nstandard_name = "sea_water_temperature"').replace('heading = "float64"', 'heading = "float64", conductivity = "float64", pressure = "float64"') + """
[[instruments.streams.channels]]
key = "test.01.conductivity"
input_field = "conductivity"
value_type = "float64"
units = "mS/cm"
[[instruments.streams.channels]]
key = "test.01.pressure"
input_field = "pressure"
value_type = "float64"
units = "dbar"
standard_name = "sea_water_pressure"
""")
    archive = Archive.create(tmp_path / "ctd", config, storage_layout="compact")
    with archive.writer() as writer:
        for index, row in enumerate([
            {"conductivity": 40, "temperature": 10, "pressure": 100},
            {"conductivity": 43, "temperature": 15, "pressure": 100},
            {"temperature": 16, "pressure": 100},
        ]):
            writer.append(STREAM, json.dumps(row), event_time_ns=BASE,
                          acquisition_time_ns=BASE + index)
        writer.seal()

    def step(formula, output, inputs, constants=None):
        return {"formula": formula, "version": 1, "stage": "derived", "stream": STREAM,
                "output": output, "inputs": inputs, "constants": constants or {}}

    sp, sa, ct, rho = "recipe.SP", "recipe.SA", "recipe.CT", "recipe.rho"
    spec = {"name": "CTD at a fixed station", "transformations": [
        step("practical_salinity", sp, {"conductivity": conductivity, "temperature": temperature, "pressure": pressure}),
        step("absolute_salinity", sa, {"practical_salinity": sp, "pressure": pressure},
             {"latitude": 45, "longitude": -130}),
        step("conservative_temperature", ct, {"absolute_salinity": sa, "temperature": temperature, "pressure": pressure}),
        step("density", rho, {"absolute_salinity": sa, "conservative_temperature": ct, "pressure": pressure}),
    ]}
    with pytest.raises(ValueError, match="sea_water_electrical_conductivity"):
        list(archive.iter_processed(spec, mode="native", channels=[rho]))
    spec["transformations"][0]["input_declarations"] = {
        "conductivity": {"quantity": "sea_water_electrical_conductivity", "evidence": "Synthetic CTD fixture"}
    }
    native = list(archive.iter_processed(spec, mode="native", channels=[rho]))
    expected = []
    for c, t in ((40, 10), (43, 15)):
        absolute = gsw.SA_from_SP(gsw.SP_from_C(c, t, 100), 100, -130, 45)
        expected.append(gsw.rho(absolute, gsw.CT_from_t(absolute, t, 100), 100))
    assert [point["value"] for point in native[:2]] == pytest.approx(expected)
    assert native[2]["value"] is None
    assert len({point["record_id"] for point in native}) == 3
    point = next(archive.iter_processed(spec, mode="at", timestamp=BASE, channels=[rho]))
    assert point["value"] is None
    assert point["source_records"][0]["record_id"] == native[2]["record_id"]


def test_derived_interpolation_respects_input_lowpass_reset(workspace):
    archive, _, _, _ = workspace
    output = "recipe.temperature"
    recipe = {"name": "Low-pass with two independent runs", "transformations": [
        {"formula": "identity", "version": 1, "stage": "derived", "stream": STREAM,
         "inputs": {"value": CHANNEL}, "output": output, "output_units": "degree_Celsius"}],
        "channels": {
            CHANNEL: {"smoothing": {"method": "lowpass", "time_constant_seconds": 2,
                                    "max_gap_seconds": 5, "warmup_seconds": 0}},
            output: {"interpolation": {"method": "linear", "max_gap_seconds": 20}},
        }}
    point = next(archive.iter_processed(recipe, mode="at", timestamp=BASE + 7 * 10**9, channels=[output]))
    assert point["value"] is None
    assert point["reason"] == "filter_run_boundary"


def test_recipe_validation_rejects_missing_units_and_cross_record_bindings(workspace):
    _, client, base, _ = workspace
    step = {"formula": "depth", "version": 1, "stage": "derived", "stream": STREAM,
            "inputs": {"pressure": CHANNEL}, "constants": {"latitude": 45}, "output": "recipe.depth"}
    endpoint = base + "/transformations/validate"
    profile = {"name": "Invalid pressure binding", "transformations": [step]}
    response = client.post(endpoint, json=profile)
    assert response.status_code == 422
    assert "pressure requires quantity sea_water_pressure" in response.text
    step.update(stream="other.stream")
    response = client.post(endpoint, json=profile)
    assert response.status_code == 422
    assert "earlier output of other.stream" in response.text


def test_recipe_rejects_in_situ_temperature_on_conservative_temperature_port(workspace):
    _, client, base, _ = workspace
    wrong = {"name": "Wrong temperature quantity", "transformations": [
        {"formula": "density", "version": 1, "stage": "derived", "stream": STREAM,
         "output": "recipe.density", "inputs": {"conservative_temperature": CHANNEL},
         "constants": {"absolute_salinity": 35, "pressure": 100}}]}
    response = client.post(base + "/transformations/validate", json=wrong)
    assert response.status_code == 422
    assert "requires quantity sea_water_conservative_temperature, got sea_water_temperature" in response.text


def test_raw_display_reduction_and_csv_use_the_same_values(workspace):
    archive, client, base, _ = workspace
    with archive.writer() as writer:
        for offset in range(64):
            value = 5000 if offset == 27 else -100 if offset == 31 else 10
            writer.append(STREAM, json.dumps({"temperature": value, "heading": 0}),
                          event_time_ns=BASE + (100 + offset) * 10**9)
        writer.seal()
    recipe = AnalysisProfile.model_validate({"name": "Constant output", "channels": {
        CHANNEL: {"scale": 0, "output_units": "degree_Celsius"}}})
    payload = {"channels": [CHANNEL], "mode": "native", "max_points": 12,
               "analysis": recipe.model_dump(mode="json")}
    processed = post_query(client, base, {**payload, "display_values": "processed"})
    assert all(row["display_value"] == 0 for row in processed["series"][0]["rows"])
    raw = {**payload, "display_values": "raw"}
    result = post_query(client, base, raw)
    display = [row["display_value"] for row in result["series"][0]["rows"]]
    assert min(display) == -100 and max(display) == 5000
    response = client.post(base + "/exports", json=raw)
    job_id = response.json()["job_id"]
    assert finish_export(client, base, job_id)["status"] == "complete"
    exported = list(csv.DictReader(io.StringIO(client.get(base + "/exports/" + job_id + "/download").text)))
    peak = next(row for row in exported if float(row["display_value"]) == 5000)
    assert float(peak["archive_policy_value"]) == 5000
    assert float(peak["value"]) == 0
    assert peak["display_basis"] == "stored_raw"
