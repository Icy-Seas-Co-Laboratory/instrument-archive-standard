"""Measured, lossless storage comparisons on one identical archive population.

Run against a read-only baseline. Every generated file is beneath --output.
Fresh-process reads do not imply a cold operating-system page cache.
"""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import itertools
import os
import platform
import resource
import shutil
import sqlite3
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Callable

from . import storage
from .config import load_config
from .query import QueryService

SECOND = 1_000_000_000


def _write_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + '.writing')
    temporary.write_text(json.dumps(value, indent=2, allow_nan=False) + '\n')
    os.replace(temporary, path)


def tree_bytes(path: Path) -> int:
    return sum(item.stat().st_size for item in path.rglob('*') if item.is_file())


def _copy_authority(source: Path, destination: Path) -> None:
    destination.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source / 'instruments.toml', destination / 'instruments.toml')
    if (source / 'revisions').is_dir():
        shutil.copytree(source / 'revisions', destination / 'revisions', dirs_exist_ok=True)


def choose_population(baseline: Path, duration_seconds: int = 1800) -> dict:
    """Choose one common real coverage interval, never synthesize timestamps."""
    if duration_seconds <= 0:
        raise ValueError('duration_seconds must be positive')
    with storage.connect_read(baseline / 'catalog.sqlite') as db:
        bounds = list(db.execute('SELECT stream_key,min(min_event_time_ns) lo,max(max_event_time_ns) hi FROM segments GROUP BY stream_key'))
        entries = [dict(row) for row in db.execute('SELECT * FROM segments ORDER BY stream_key,min_event_time_ns,path')]
    timed = [row for row in bounds if row['lo'] is not None]
    if not timed:
        raise ValueError('The baseline has no event-time observations')
    start = max(row['lo'] for row in timed)
    available_end = min(row['hi'] for row in timed) + 1
    if start >= available_end:
        raise ValueError('The streams have no common event-time coverage')
    end = min(start + duration_seconds * SECOND, available_end)
    segments = [row for row in entries if row['min_event_time_ns'] is not None and row['max_event_time_ns'] >= start and row['min_event_time_ns'] < end]
    return {'start_ns': start, 'end_ns': end, 'duration_seconds': (end - start) / SECOND,
            'requested_duration_seconds': duration_seconds, 'streams': [row['stream_key'] for row in timed],
            'segments': segments, 'retention_mode': 'inline_native_payload',
            'preservation': 'Every selected original event, native payload bytes, identity, acquisition order, typed native/materialized values, individual QC results, and immutable configuration revisions. Full source files outside this selected population are not duplicated.',
            'limitation': 'This is a representative event population, not a reconstruction of complete original source files; source headers and unselected source records are outside this population.'}


def _slice_segment(source: Path, destination: Path, start: int, end: int) -> int:
    """Preserve the original baseline schema and identifiers in a new database."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    with storage.connect_read(source) as original:
        tables = [row['sql'] for row in original.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
        indexes = [row['sql'] for row in original.execute("SELECT sql FROM sqlite_master WHERE type='index' AND sql IS NOT NULL ORDER BY name")]
    with contextlib.closing(sqlite3.connect(destination)) as db:
        db.execute('PRAGMA journal_mode=DELETE')
        db.execute('ATTACH DATABASE ? AS original', (source.resolve().as_uri() + '?mode=ro',))
        for statement in tables:
            db.execute(statement)
        with db:
            db.execute('INSERT INTO segment_meta SELECT * FROM original.segment_meta')
            db.execute('INSERT INTO records SELECT * FROM original.records WHERE event_time_ns>=? AND event_time_ns<?', (start, end))
            db.execute('INSERT INTO samples SELECT s.* FROM original.samples s JOIN records r USING(record_id)')
            db.execute('INSERT INTO qc_results SELECT q.* FROM original.qc_results q JOIN samples s USING(sample_id)')
        for statement in indexes:
            db.execute(statement)
        db.commit()
        count = db.execute('SELECT count(*) FROM records').fetchone()[0]
        assert db.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
    return count


def _measure(action: Callable) -> tuple[object, dict]:
    """Measure wall/CPU and sampled RSS, including native-library allocations."""
    import psutil
    process = psutil.Process()
    initial = process.memory_info().rss
    peak = initial
    stop = threading.Event()
    def sample():
        nonlocal peak
        while not stop.wait(0.01):
            peak = max(peak, process.memory_info().rss)
    thread = threading.Thread(target=sample, daemon=True)
    thread.start()
    wall, cpu = time.perf_counter(), time.process_time()
    try:
        result = action()
    finally:
        seconds = time.perf_counter() - wall
        cpu_seconds = time.process_time() - cpu
        peak = max(peak, process.memory_info().rss)
        stop.set()
        thread.join()
    # macOS ru_maxrss is bytes; Linux reports KiB.
    high_water = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    if sys.platform != 'darwin':
        high_water *= 1024
    return result, {'wall_seconds': seconds, 'cpu_seconds': cpu_seconds,
                    'rss_initial_bytes': initial, 'rss_sampled_peak_bytes': peak,
                    'rss_sampled_peak_increment_bytes': max(0, peak - initial),
                    'process_lifetime_peak_rss_bytes': high_water,
                    'rss_sampling_interval_seconds': 0.01}


def _build_variant(task: dict) -> dict:
    baseline, destination = Path(task['baseline']), Path(task['destination'])
    mode = task['mode']
    _copy_authority(baseline, destination)
    details = []
    if mode == 'A':
        population = task['population']
        def build():
            count = 0
            for segment in population['segments']:
                target = destination / segment['path']
                count += _slice_segment(baseline / segment['path'], target, population['start_ns'], population['end_ns'])
            return count
    elif mode == 'B':
        from .compact import migrate_segment
        config = load_config(baseline / 'instruments.toml')
        def build():
            for path in sorted((baseline / 'streams').glob('*/*.sqlite')):
                target = destination / path.relative_to(baseline)
                target.parent.mkdir(parents=True, exist_ok=True)
                details.append(migrate_segment(path, target, config, batch_size=1000))
    elif mode == 'C':
        import zstandard
        def build():
            compressor = zstandard.ZstdCompressor(level=task.get('compression_level', 6))
            for path in sorted((baseline / 'streams').glob('*/*.sqlite')):
                target = destination / (str(path.relative_to(baseline)) + '.zst')
                target.parent.mkdir(parents=True, exist_ok=True)
                with path.open('rb') as reader, target.open('wb') as writer:
                    compressor.copy_stream(reader, writer)
            shutil.copy2(baseline / 'catalog.sqlite', destination / 'catalog.sqlite')
    elif mode == 'D':
        from .columnar import seal_parquet
        def build():
            for path in sorted((baseline / 'streams').glob('*/*.sqlite')):
                target = destination / path.relative_to(baseline).with_suffix('.parquet')
                target.parent.mkdir(parents=True, exist_ok=True)
                with storage.connect_read(path) as db:
                    count, low, high = db.execute('SELECT count(*),min(event_time_ns),max(event_time_ns) FROM records').fetchone()
                duration = max(1, high - low) / SECOND
                rows = max(1, round(count / duration * task['row_group_seconds']))
                detail = seal_parquet(path, target, row_group_size=rows, compression_level=task['compression_level'])
                details.append({'file': str(target.relative_to(destination)), 'row_group_rows': rows,
                                'target_row_group_seconds': task['row_group_seconds'], 'sealing': detail})
    else:
        raise ValueError(f'Unknown benchmark mode {mode}')
    result, metrics = _measure(build)
    finalization = None
    if mode != 'C':
        _, finalization = _measure(lambda: storage.rebuild_index(destination))
    return {'mode': mode, 'conversion': metrics, 'finalization': finalization,
            'bytes': tree_bytes(destination), 'details': details,
            'records_from_baseline': result if mode == 'A' else None,
            'compression_level': task.get('compression_level'),
            'row_group_seconds': task.get('row_group_seconds')}


def _canonical(value):
    if isinstance(value, bytes):
        return {'binary_length': len(value), 'binary_sha256': hashlib.sha256(value).hexdigest()}
    if isinstance(value, dict):
        return {key: _canonical(item) for key, item in sorted(value.items())}
    if isinstance(value, (list, tuple)):
        return [_canonical(item) for item in value]
    return value


def _fingerprint(rows) -> dict:
    digest = hashlib.sha256()
    count = 0
    for row in rows:
        data = json.dumps(_canonical(row), sort_keys=True, separators=(',', ':'), allow_nan=False).encode()
        digest.update(len(data).to_bytes(8, 'little'))
        digest.update(data)
        count += 1
    return {'rows': count, 'sha256': digest.hexdigest()}


def _timed_fingerprint(iterator) -> dict:
    """Keep verification hashing outside the measured retrieval intervals."""
    iterator = iter(iterator)
    retrieval_seconds = 0.0
    def rows():
        nonlocal retrieval_seconds
        while True:
            began = time.perf_counter()
            batch = list(itertools.islice(iterator, 1000))
            retrieval_seconds += time.perf_counter() - began
            if not batch:
                break
            yield from batch
    result = _fingerprint(rows())
    result['retrieval_wall_seconds'] = retrieval_seconds
    return result


def _pages(fetch):
    offset = 0
    while True:
        rows = fetch(limit=10_000, offset=offset)
        yield from rows
        if len(rows) < 10_000:
            break
        offset += len(rows)


def _normalized_records(root: Path, path: Path):
    for row in storage.iter_segment_records(root, path):
        row = dict(row)
        for key in ('source_timestamp', 'source_provenance', 'diagnostics'):
            if isinstance(row.get(key), str):
                row[key] = json.loads(row[key])
        yield row


def _logical_equivalence(root: Path, population: dict) -> dict:
    """Stream every logical record and encoded observation without pagination."""
    segments = {}
    for path in storage.segment_paths(root):
        with storage.segment_connection(path) as db:
            metadata = dict(db.execute('SELECT * FROM segment_meta').fetchone())
        segments[metadata['segment_uuid']] = {
            'metadata': metadata,
            'records': _fingerprint(_normalized_records(root, path)),
            'samples': _fingerprint(storage.iter_segment_samples(root, path)),
        }
    revisions = {path.name: storage.digest_file(path) for path in (root / 'revisions').glob('*.toml')}
    return {'segments': segments, 'configuration_sha256': storage.digest_file(root / 'instruments.toml'),
            'revision_sha256': revisions}


def _decompress_archive(source: Path, destination: Path) -> None:
    import zstandard
    _copy_authority(source, destination)
    shutil.copy2(source / 'catalog.sqlite', destination / 'catalog.sqlite')
    decompressor = zstandard.ZstdDecompressor()
    for path in sorted((source / 'streams').glob('*/*.sqlite.zst')):
        target = destination / str(path.relative_to(source)).removesuffix('.zst')
        target.parent.mkdir(parents=True, exist_ok=True)
        with path.open('rb') as reader, target.open('wb') as writer:
            decompressor.copy_stream(reader, writer)
        with storage.connect_read(target) as db:
            if db.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                raise ValueError(f'Decompression failed SQLite integrity check: {path.name}')


def _run_access(task: dict) -> dict:
    source = Path(task['archive'])
    population = task['population']
    definition = load_config(source / 'instruments.toml')
    channels = [next((channel.key for channel in stream.channels if channel.physical), stream.channels[0].key)
                for stream in definition.streams().values() if stream.key in population['streams']]
    channel = next((key for key in channels if key.endswith('.temperature')), channels[0])
    stream = next(item.key for item in definition.streams().values() if any(ch.key == channel for ch in item.channels))
    start, end = population['start_ns'], population['end_ns']
    instant = start + (end - start) // 2 + 123_456_789
    operations = task.get('operations', ['latest', 'window_1s', 'window_60s', 'window_1800s', 'synchronized', 'sequential_stream'])
    results = {}
    with tempfile.TemporaryDirectory(prefix='tas-benchmark-read-') as temporary:
        root = source
        decompression = None
        if task['mode'] == 'C':
            root = (Path(temporary) / 'materialized').resolve()
            _, decompression = _measure(lambda: _decompress_archive(source, root))
        materialized_bytes = tree_bytes(root) if task['mode'] == 'C' else 0
        service = QueryService(root)
        def execute(operation):
            if operation == 'latest':
                return service.latest(channel, as_of=end - 1)
            if operation == 'synchronized':
                return service.at(instant, channels)
            if operation == 'sequential_stream':
                return _timed_fingerprint(row for path in storage.segment_paths(root)
                                    if storage.segment_info(root, path)['stream_key'] == stream
                                    for row in _normalized_records(root, path))
            seconds = int(operation.split('_')[1].removesuffix('s'))
            right = min(end, start + seconds * SECOND)
            return _timed_fingerprint(_pages(lambda **paging: service.observations(channel, start=start, end=right, **paging)))
        for operation in operations:
            first_result, first = _measure(lambda: execute(operation))
            first['retrieval_wall_seconds'] = first_result.pop('retrieval_wall_seconds', first['wall_seconds']) if isinstance(first_result, dict) else first['wall_seconds']
            warm_metrics = []
            for _ in range(task.get('repeats', 3)):
                value, metric = _measure(lambda: execute(operation))
                metric['retrieval_wall_seconds'] = value.pop('retrieval_wall_seconds', metric['wall_seconds']) if isinstance(value, dict) else metric['wall_seconds']
                if _canonical(value) != _canonical(first_result):
                    raise AssertionError(f'Nondeterministic operation {operation}')
                warm_metrics.append(metric)
            results[operation] = {'fresh_connection_first': first, 'warm_repeated': warm_metrics,
                                  'warm_median_seconds': statistics.median(item['retrieval_wall_seconds'] for item in warm_metrics),
                                  'result': _canonical(first_result)}
        equivalence = None
        if task.get('equivalence'):
            equivalence, equivalent_metrics = _measure(lambda: _logical_equivalence(root, population))
        else:
            equivalent_metrics = None
    return {'operations': results, 'decompression': decompression, 'temporary_materialization_bytes': materialized_bytes, 'logical_equivalence': equivalence,
            'equivalence_metrics': equivalent_metrics, 'representative_channel': channel,
            'synchronized_channels': channels,
            'representative_channel_definition': definition.channels()[channel].model_dump(mode='json'),
            'read_cache_caveat': 'SQLite connections are reopened by the public API; repeats share process, configuration caches and uncontrolled OS page cache. First reads are not guaranteed cold. retrieval_wall_seconds excludes output verification hashing; wall_seconds includes this bounded consumer hashing. C first use additionally requires the separately measured full decompression; repeats use its temporary materialization.'}


def _streaming_signature(root: Path) -> dict:
    """Check all native payloads/counts and representative scientific reads."""
    config = load_config(root / 'instruments.toml')
    service = QueryService(root)
    result = {}
    for path in storage.segment_paths(root):
        info = storage.segment_info(root, path)
        stream = info['stream_key']
        item = result.setdefault(stream, {'records': 0, 'payload_sha256': hashlib.sha256(),
                                          'sample_count': 0, 'minimum_time': None, 'maximum_time': None})
        for row in storage.iter_segment_records(root, path):
            payload = row['native_payload']
            item['payload_sha256'].update(len(payload).to_bytes(8, 'little'))
            item['payload_sha256'].update(payload)
            item['records'] += 1
            timestamp = row['event_time_ns']
            if timestamp is not None:
                item['minimum_time'] = timestamp if item['minimum_time'] is None else min(item['minimum_time'], timestamp)
                item['maximum_time'] = timestamp if item['maximum_time'] is None else max(item['maximum_time'], timestamp)
        item['sample_count'] += info['sample_count']
    fields = ('channel_key', 'event_time_ns', 'value_type', 'native_type', 'value', 'native_value',
              'qc', 'qc_results', 'qc_evaluation_state', 'calibration_revision', 'units', 'native_units')
    for stream, item in result.items():
        item['payload_sha256'] = item['payload_sha256'].hexdigest()
        probes = {}
        for channel in config.streams()[stream].channels:
            values = []
            for instant in (item['minimum_time'], item['maximum_time']):
                if instant is not None:
                    for row in service.observations(channel.key, start=instant, end=instant + 1, limit=100):
                        values.append({key: row.get(key) for key in fields})
            probes[channel.key] = _fingerprint(values)
        item['first_last_scientific_observations'] = probes
    return result


def _run_stream_ingest(task: dict) -> dict:
    from .archive import Archive
    source, destination = Path(task['population']).resolve(), Path(task['destination']).resolve()
    archive, setup = _measure(lambda: Archive.create(destination, source / 'instruments.toml', storage_layout=task['layout']))
    writer, writer_setup = _measure(lambda: archive.writer())
    count = 0
    try:
        def append_population():
            nonlocal count
            for path in storage.segment_paths(source):
                info = storage.segment_info(source, path)
                iterator = iter(storage.iter_segment_records(source, path))
                while batch := list(itertools.islice(iterator, 1000)):
                    with writer.batch():
                        for row in batch:
                            writer.append(info['stream_key'], row['native_payload'],
                                          event_time_ns=row['event_time_ns'], receive_time_ns=row['receive_time_ns'],
                                          source_timestamp=json.loads(row['source_timestamp']) if row['source_timestamp'] else None,
                                          source_sequence=row['source_sequence'], timestamp_basis=row['timestamp_basis'],
                                          timestamp_uncertainty_ns=row['timestamp_uncertainty_ns'],
                                          provenance=json.loads(row['source_provenance']))
                            count += 1
            return count
        _, ingest = _measure(append_population)
        bytes_before_sealing = tree_bytes(destination)
        _, sealing = _measure(writer.seal)
    finally:
        writer.close()
    verification, verification_metrics = _measure(lambda: _streaming_signature(destination))
    return {'layout': task['layout'], 'records': count, 'archive_setup': setup,
            'writer_setup': writer_setup, 'streaming_ingestion': ingest,
            'records_per_second': count / ingest['wall_seconds'], 'batch_records': 1000,
            'sealing': sealing, 'bytes_before_sealing_including_wal': bytes_before_sealing,
            'bytes_after_sealing': tree_bytes(destination),
            'verification': verification, 'verification_metrics': verification_metrics,
            'method': 'Actual ArchiveWriter.append parsing/calibration pipeline; same native payloads, original event/receive timestamps and source provenance; fresh acquisition wall times and local IDs. Append timing includes bounded source-population reads, batching and catalog updates, excludes setup/sealing/verification. Inline payload retention; no duplicate full source copies.'}


def benchmark_streaming_ingestion(population: Path, output: Path) -> dict:
    """Benchmark real live append pipelines separately from migration/sealing."""
    population, output = Path(population).resolve(), Path(output).resolve()
    if output == population or population in output.parents:
        raise ValueError('Streaming benchmark output must be outside its preserved input')
    if output.exists() and any(output.iterdir()):
        raise FileExistsError('Use a new empty streaming benchmark output directory')
    output.mkdir(parents=True, exist_ok=True)
    expected = _streaming_signature(population)
    results = {}
    for layout in ('legacy', 'compact'):
        task = {'action': 'stream_ingest', 'population': str(population),
                'destination': str(output / layout), 'layout': layout}
        measurement = _subprocess(task, output / 'tasks' / (layout + '.ingest.json'))
        measurement['equivalent_population_and_scientific_probes'] = measurement['verification'] == expected
        if measurement['verification'] != expected:
            _write_json(output / 'verification_failure.json', {'expected': expected, 'actual': measurement['verification'], 'layout': layout})
            raise AssertionError(f'Streaming {layout} did not reproduce source population')
        results[layout] = measurement
    result = {'variants': results, 'all_verified': True,
              'host_isolation': 'Other local work and OS caches are uncontrolled; these are measured workstation results, not isolated throughput limits.'}
    _write_json(output / 'streaming_ingestion.json', result)
    combined = population.parent / 'benchmarks.json'
    if combined.is_file():
        benchmarks = json.loads(combined.read_text())
        benchmarks['streaming_ingestion'] = result
        _write_json(combined, benchmarks)
    return result


def _worker(task: dict) -> dict:
    if task['action'] == 'build':
        return _build_variant(task)
    if task['action'] == 'access':
        return _run_access(task)
    if task['action'] == 'stream_ingest':
        return _run_stream_ingest(task)
    raise ValueError('Unknown benchmark worker action')


def _subprocess(task: dict, task_file: Path) -> dict:
    _write_json(task_file, task)
    result_file = task_file.with_suffix('.result.json')
    command = [sys.executable, '-m', 'icyseas_telemetry.storage_benchmark', '--worker', str(task_file), '--result', str(result_file)]
    result = subprocess.run(command, text=True, capture_output=True)
    if result.returncode:
        raise RuntimeError(f'Benchmark worker failed: {task_file.name}\n{result.stderr[-6000:]}')
    return json.loads(result_file.read_text())


def benchmark_storage(baseline: Path, output: Path, *, duration_seconds: int = 1800,
                      row_group_seconds=(60, 300, 1800), compression_levels=(3, 6), repeats: int = 3, resume: bool = False, build_only: bool = False) -> dict:
    """Build all candidates, measure actual access, and verify decoded equality."""
    if repeats < 1:
        raise ValueError('repeats must be positive')
    baseline, output = Path(baseline).resolve(), Path(output).resolve()
    if output == baseline or baseline in output.parents:
        raise ValueError('Benchmark output must be outside the preserved baseline')
    if resume and output.exists() and any(output.iterdir()) and not (output / 'population.json').is_file():
        raise ValueError("Resume requires this benchmark’s existing population.json marker")
    if output.exists() and any(output.iterdir()) and not resume:
        raise FileExistsError('Use a new empty benchmark output directory, or explicitly --resume this benchmark')
    output.mkdir(parents=True, exist_ok=True)
    population = choose_population(baseline, duration_seconds)
    population_path = output / 'population.json'
    if resume and population_path.exists() and json.loads(population_path.read_text()) != population:
        raise ValueError('Resume population differs from the saved benchmark')
    _write_json(population_path, population)
    candidates = [('A_current_sqlite', 'A', {}), ('B_compact_sqlite', 'B', {}), ('C_compact_sqlite_zstd6', 'C', {'compression_level': 6})]
    candidates += [(f'D_parquet_zstd{level}_{seconds}s', 'D', {'compression_level': level, 'row_group_seconds': seconds})
                   for level in compression_levels for seconds in row_group_seconds]
    measurements = {}
    for name, mode, options in candidates:
        source = baseline if mode == 'A' else output / ('A_current_sqlite' if mode == 'B' else 'B_compact_sqlite')
        task = {'action': 'build', 'mode': mode, 'baseline': str(source), 'destination': str(output / name), 'population': population, **options}
        task_file = output / 'tasks' / (name + '.build.json')
        result_file = task_file.with_suffix('.result.json')
        if resume and result_file.exists():
            measurements[name] = json.loads(result_file.read_text())
        else:
            if resume and (output / name).exists():
                shutil.rmtree(output / name)  # Only this named, generated candidate.
            measurements[name] = _subprocess(task, task_file)
        _write_json(output / 'measurements.partial.json', measurements)
    if build_only:
        return {'selected_records': measurements['A_current_sqlite']['records_from_baseline'], 'variants': measurements, 'all_equivalent': None}
    reference = None
    reference_queries = None
    for name, mode, options in candidates:
        task = {'action': 'access', 'mode': mode, 'archive': str(output / name), 'population': population, 'repeats': repeats, 'equivalence': True}
        access = _subprocess(task, output / 'tasks' / (name + '.access.json'))
        measurements[name]['access'] = access
        logical = access['logical_equivalence']
        query_results = {key: value['result'] for key, value in access['operations'].items()}
        if reference is None:
            reference = logical
            reference_queries = query_results
        measurements[name]['query_equivalent_to_A'] = query_results == reference_queries
        measurements[name]['equivalent_to_A'] = logical == reference and query_results == reference_queries
        if logical != reference or query_results != reference_queries:
            _write_json(output / 'equivalence_failure.json', {'reference': reference, 'candidate': logical, 'name': name, 'reference_queries': reference_queries, 'candidate_queries': query_results})
            raise AssertionError(f'{name} is not logically equivalent to A')
        _write_json(output / 'measurements.partial.json', measurements)
    raw_payload = 0
    selected_records = 0
    selected_observations = 0
    for path in (output / 'A_current_sqlite' / 'streams').glob('*/*.sqlite'):
        with storage.connect_read(path) as db:
            count, length = db.execute('SELECT count(*),coalesce(sum(length(native_payload)),0) FROM records').fetchone()
            selected_observations += db.execute('SELECT count(*) FROM samples').fetchone()[0]
            selected_records += count
            raw_payload += length
    for value in measurements.values():
        value['expansion_ratio_to_selected_native_payload'] = value['bytes'] / raw_payload if raw_payload else None
        value['conversion_records_per_second'] = selected_records / value['conversion']['wall_seconds']
        value['bytes_per_event'] = value['bytes'] / selected_records
        value['bytes_per_observation'] = value['bytes'] / selected_observations
    import psutil
    import pyarrow
    import zstandard
    environment = {'python': sys.version, 'platform': platform.platform(), 'machine': platform.machine(),
                   'sqlite': sqlite3.sqlite_version, 'pyarrow': pyarrow.__version__,
                   'zstandard': zstandard.__version__, 'psutil': psutil.__version__,
                   'logical_cpus': os.cpu_count(), 'physical_memory_bytes': psutil.virtual_memory().total,
                   'load_average_at_completion': list(os.getloadavg()) if hasattr(os, 'getloadavg') else None,
                   'host_isolation': 'Not isolated: other local work and OS page caches may affect timings.'}
    result = {'environment': environment, 'population': population, 'selected_records': selected_records, 'selected_native_payload_bytes': raw_payload, 'selected_observations': selected_observations,
              'baseline_root': str(baseline), 'variants': measurements,
              'all_equivalent': all(value['equivalent_to_A'] for value in measurements.values()),
              'method': 'Fresh subprocess per variant build/read; public Python query API. Conversion timings describe conversion from already decoded baseline, not instrument parsing or live calibration throughput. Compressed SQLite read cost includes separately reported materialization. OS caches are uncontrolled; no cold disk claim. All candidates retain inline selected native payloads and do not duplicate full source files.'}
    _write_json(output / 'benchmarks.json', result)
    return result


def remeasure_access(output: Path, *, repeats: int = 3) -> dict:
    """Repeat all query timings after reader-only changes; preserve full proofs.

    Candidate files must remain unchanged. The earlier complete logical checks
    are retained explicitly; query outputs are compared again in this run.
    """
    output = Path(output).resolve()
    if repeats < 1:
        raise ValueError('repeats must be positive')
    result = json.loads((output / 'benchmarks.json').read_text())
    if not result.get('all_equivalent'):
        raise ValueError('Access-only runs require an earlier complete equivalence pass')
    reference_queries = None
    for name, variant in result['variants'].items():
        task = {'action': 'access', 'mode': variant['mode'], 'archive': str(output / name),
                'population': result['population'], 'repeats': repeats, 'equivalence': False}
        previous = variant['access']
        access = _subprocess(task, output / 'tasks' / (name + '.access.json'))
        query_results = {key: item['result'] for key, item in access['operations'].items()}
        if reference_queries is None:
            reference_queries = query_results
        if query_results != reference_queries:
            _write_json(output / 'query_remeasurement_failure.json', {'name': name, 'reference': reference_queries, 'actual': query_results})
            raise AssertionError(f'{name} query outputs differ from A after remeasurement')
        access['logical_equivalence'] = previous['logical_equivalence']
        access['equivalence_metrics'] = previous['equivalence_metrics']
        access['equivalence_proof_reused'] = True
        access['equivalence_note'] = 'Earlier complete logical record/sample proof retained after reader-only code changes; all required query results rechecked in this timing run. Candidate files were not rebuilt.'
        variant['access'] = access
        variant['query_equivalent_to_A'] = True
        _write_json(output / 'access_remeasurement.partial.json', result)
    modules = ('storage.py', 'compact.py', 'columnar.py', 'query.py', 'interpolation.py', 'qc.py')
    result['reader_code_sha256'] = {name: storage.digest_file(Path(__file__).parent / name) for name in modules}
    result['access_remeasurement'] = {'repeats': repeats, 'all_query_outputs_equivalent': True,
                                    'candidate_rebuild': False, 'prior_full_logical_proof_reused': True}
    _write_json(output / 'benchmarks.json', result)
    return result


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--baseline', type=Path)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--streaming-from', type=Path, help='Replay this representative archive through legacy and compact live writers')
    parser.add_argument('--duration-seconds', type=int, default=1800)
    parser.add_argument('--repeats', type=int, default=3)
    parser.add_argument('--resume', action='store_true')
    parser.add_argument('--build-only', action='store_true')
    parser.add_argument('--access-only', action='store_true', help='Repeat query timings using the existing full equivalence proof; do not rebuild candidates')
    parser.add_argument('--worker', type=Path, help=argparse.SUPPRESS)
    parser.add_argument('--result', type=Path, help=argparse.SUPPRESS)
    arguments = parser.parse_args(argv)
    if arguments.worker:
        _write_json(arguments.result, _worker(json.loads(arguments.worker.read_text())))
        return
    if arguments.access_only:
        if arguments.output is None:
            parser.error('--output is required')
        result = remeasure_access(arguments.output, repeats=arguments.repeats)
        print(json.dumps({'all_query_outputs_equivalent': True, 'variants': len(result['variants'])}))
        return
    if arguments.streaming_from:
        if arguments.output is None:
            parser.error('--output is required')
        result = benchmark_streaming_ingestion(arguments.streaming_from, arguments.output)
        print(json.dumps({'all_verified': result['all_verified'], 'layouts': list(result['variants'])}))
        return
    if arguments.baseline is None or arguments.output is None:
        parser.error('--baseline and --output are required')
    result = benchmark_storage(arguments.baseline, arguments.output, duration_seconds=arguments.duration_seconds, repeats=arguments.repeats, resume=arguments.resume, build_only=arguments.build_only)
    print(json.dumps({'selected_records': result['selected_records'], 'variants': len(result['variants']), 'all_equivalent': result['all_equivalent']}))


if __name__ == '__main__':
    main()
