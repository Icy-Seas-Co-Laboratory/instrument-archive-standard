"""A narrow time window must constrain the channel index before the source join."""
from contextlib import contextmanager
from pathlib import Path

from icyseas_telemetry import Archive, storage
from icyseas_telemetry.timeutil import parse_ns, format_ns


def test_narrow_sample_query_has_bounded_sql_work(tmp_path, monkeypatch):
    configuration = Path(__file__).resolve().parents[1] / 'examples/isiis_dpi/instruments.toml'
    archive = Archive.create(tmp_path / 'archive', configuration)
    start = parse_ns('2026-01-02T00:00:00Z')
    with archive.writer() as writer:
        with writer.batch():
            for i in range(10_000):
                writer.append('ctd.01.csv', f'{format_ns(start+i*50_000_000)},{2000+i%10},34,10\n')
        writer.seal()
    original_connect = storage.connect_read
    progress_calls = 0

    @contextmanager
    def bounded_connection(path):
        nonlocal progress_calls
        with original_connect(path) as db:
            def progress():
                nonlocal progress_calls
                progress_calls += 1
                # A full scan of 10,000 source/channel rows exceeds this generous
                # instruction budget; an indexed one-row range is far below it.
                return int(progress_calls > 50)
            db.set_progress_handler(progress, 1000)
            yield db

    monkeypatch.setattr(storage, 'connect_read', bounded_connection)
    instant = start + 9999*50_000_000
    rows = archive.observations('ctd.01.temperature', start=instant, end=instant+1)
    assert len(rows) == 1
    assert rows[0]['event_time_ns'] == instant
