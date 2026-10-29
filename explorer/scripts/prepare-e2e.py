"""Prepare deterministic, isolated archives for the real-API browser suite.

Run with the repository virtualenv; no production files or registry are touched.
"""
from importlib.resources import files
from pathlib import Path
import json
import shutil

from icyseas_telemetry import Archive
from icyseas_telemetry.demo import create_demo
from icyseas_telemetry.timeutil import format_ns, parse_ns

workspace = Path(__file__).resolve().parents[1] / '.e2e'
if workspace.exists():
    shutil.rmtree(workspace)
archives = workspace / 'archives'
imports = workspace / 'imports'
state = workspace / 'state'
for directory in (archives, imports, state):
    directory.mkdir(parents=True)
configuration = imports / 'instruments.toml'
configuration.write_bytes(files('icyseas_telemetry').joinpath('data/instruments.toml').read_bytes())
create_demo(archives / 'demo')
Archive.create(archives / 'empty', configuration)
large = Archive.create(archives / 'large', configuration)
large_source = workspace / 'large-ctd.csv'
large_start = parse_ns('2026-01-02T00:00:00Z')
large_source.write_text('timestamp,temperature_count,salinity,pressure\n' + ''.join(
    f'{format_ns(large_start + i * 50_000_000)},{1000 + i % 200},34.2,{10 + (i % 100) / 100}\n'
    for i in range(5000)
))
with large.writer() as writer:
    writer.ingest('ctd.01.csv', large_source, retain_original=True)
large.seal()
invalid = archives / 'invalid'
invalid.mkdir()
(invalid / 'instruments.toml').write_text('[not_valid_tas]\n')
(imports / 'ctd.csv').write_text(
    'timestamp,temperature_count,salinity,pressure\n'
    '2026-01-02T00:00:00.000000001Z,1000,34.2,10.0\n'
    '2026-01-02T00:00:00.050000001Z,1001,34.3,10.1\n'
)
(imports / 'broken.bin').write_bytes(b'not a complete binary frame')
unconfigured = imports / 'unconfigured'
unconfigured.mkdir()
(unconfigured / 'sensor.csv').write_text(
    'timestamp,temp_count\n'
    '2026-01-02T00:00:00.000000001Z,1000\n'
    '2026-01-02T00:00:00.050000001Z,1001\n'
    '2026-01-02T00:00:00.100000001Z,1002\n'
)
(unconfigured / 'numeric.csv').write_text(
    'time,value\n'
    '1767312000000000001,12.5\n'
    '1767312000050000001,12.6\n'
)
chunks = imports / 'batch' / 'cast-a'
chunks.mkdir(parents=True)
for index in range(20):
    (chunks / f'chunk-{index:02d}.csv').write_text(
        'timestamp,temp_count\n'
        f'{format_ns(large_start + index * 50_000_000 + 1)},{1000 + index}\n'
    )
nested = imports / 'batch' / 'cast-b' / 'deeper'
nested.mkdir(parents=True)
(nested / 'other.csv').write_text(
    'timestamp,salinity\n2026-01-02T00:00:00.000000001Z,34.2\n'
)
(workspace / 'fixture.json').write_text(json.dumps({'archive_root': str(archives), 'import_root': str(imports)}))
print(f'Prepared real TAS browser fixtures in {workspace}')
