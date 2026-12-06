"""Export observed GPS/computer pairs without correcting any source timestamp.

Assessment utility: run with SOURCE_ROOT OUTPUT_DIR. Requires the installed TAS
package. These are modulo-day diagnostics, not an approved UTC clock model.
"""
from __future__ import annotations

import csv
import gzip
import hashlib
import io
import json
from pathlib import Path
import re
import sys
from collections import Counter

from icyseas_telemetry.dpi_profile import iter_source_records
from icyseas_telemetry.timeutil import labview_ns

DAY_NS = 86_400_000_000_000
FROZEN_THRESHOLD_NS = 5_000_000_000  # Diagnostic threshold, not scientific acceptance.


def time_of_day_ns(text: str) -> int:
    match = re.fullmatch(r"(\d{2})(\d{2})(\d{2})(?:\.(\d{1,9}))?", text)
    if match is None:
        raise ValueError("Expected HHMMSS.fraction")
    hour, minute, second = map(int, match.groups()[:3])
    if hour >= 24 or minute >= 60 or second >= 60:
        raise ValueError("Invalid ordinary GPS time of day")
    return (hour * 3600 + minute * 60 + second) * 1_000_000_000 + int(
        (match[4] or "").ljust(9, "0")
    )


def gps_minus_system_phase_ns(system_ns: int, gps_tod_ns: int) -> int:
    return (gps_tod_ns - system_ns % DAY_NS + DAY_NS // 2) % DAY_NS - DAY_NS // 2


def main(source: Path, output: Path) -> dict:
    source, output = source.expanduser().resolve(), output.expanduser().resolve()
    if not source.is_dir():
        raise ValueError("Source directory does not exist")
    if source == output or source in output.parents or output in source.parents:
        raise ValueError("Output must be separate from the read-only source tree")
    inventory = json.loads((output / "publisher-timestamp-audit.json").read_text())
    gps_files = [item for item in inventory["files"] if "/GPS Publisher/" in item["path"]]
    counts = Counter()
    frozen_files = []
    target = output / "clock-offset-candidates.csv.gz"
    pending = target.with_suffix(target.suffix + ".pending")
    fields = ["deployment", "publisher_clock_id", "source_relative_path", "source_sha256",
              "source_line", "labview_time_text", "system_time_ns", "gps_time_of_day",
              "gps_time_of_day_ns", "gps_minus_system_time_of_day_ns",
              "gps_fix_quality", "reference_status", "same_gps_time_run_duration_ns"]
    with pending.open("wb") as raw, gzip.GzipFile(fileobj=raw, mode="wb", mtime=0) as compressed:
        with io.TextIOWrapper(compressed, encoding="utf-8", newline="") as text:
            writer = csv.DictWriter(text, fieldnames=fields)
            writer.writeheader()
            for item in gps_files:
                # One pass finds repeated-time runs; the next exports them. Keep
                # only one interval per run rather than retaining all payloads.
                runs = []
                run = None
                for record in iter_source_records(source / item["path"]):
                    if record.kind != "data" or len(record.fields) != 18 or record.fields[1] != "GPGGA":
                        continue
                    computer = labview_ns(record.fields[0])
                    gps = time_of_day_ns(record.fields[2])
                    if run is None or gps != run["gps"]:
                        run = {"first_line": record.line_number, "last_line": record.line_number,
                               "first_ns": computer, "last_ns": computer, "gps": gps}
                        runs.append(run)
                    else:
                        run.update(last_line=record.line_number, last_ns=computer)
                index = 0
                file_frozen = 0
                for record in iter_source_records(source / item["path"]):
                    if record.kind != "data" or len(record.fields) != 18 or record.fields[1] != "GPGGA":
                        continue
                    while record.line_number > runs[index]["last_line"]:
                        index += 1
                    run = runs[index]
                    duration = run["last_ns"] - run["first_ns"]
                    frozen = duration > FROZEN_THRESHOLD_NS
                    status = "frozen_reference" if frozen else "unreviewed_pair"
                    computer = labview_ns(record.fields[0])
                    gps = time_of_day_ns(record.fields[2])
                    deployment = item["path"].split("/", 1)[0]
                    writer.writerow(dict(zip(fields, [
                        deployment, deployment + ".labview_acquisition_clock_unverified",
                        item["path"], item["sha256"], record.line_number,
                        record.fields[0], computer, record.fields[2], gps,
                        gps_minus_system_phase_ns(computer, gps), record.fields[7],
                        status, duration,
                    ])))
                    counts[status] += 1
                    file_frozen += int(frozen)
                if file_frozen:
                    frozen_files.append({"path": item["path"], "frozen_reference_rows": file_frozen})
                with (source / item["path"]).open("rb") as original:
                    if hashlib.file_digest(original, "sha256").hexdigest() != item["sha256"]:
                        raise ValueError("Source changed since timestamp audit: " + item["path"])
    pending.replace(target)
    summary = {
        "kind": "unapproved_modulo_day_offset_candidates",
        "sign": "GPS minus system; add only an accepted absolute offset to system time",
        "phase_range": "[-12h, 12h); whole-day displacement is unresolved",
        "source_time_interpretation": "LabVIEW 1904 epoch converted with zero representation offset; no clock correction",
        "timestamp_storage": "CSV integer ns columns must be read as integers or strings, never binary64",
        "gps_date": "absent in GGA; no absolute GPS date was invented",
        "frozen_diagnostic_threshold_ns": FROZEN_THRESHOLD_NS,
        "reference_status": {"frozen_reference": "Repeated GPS time-of-day for more than five seconds; unsuitable as a correction reference",
                             "unreviewed_pair": "Observed pair only; latency, shared clock, date and applicability are unvalidated"},
        "counts": dict(counts), "frozen_files": frozen_files,
        "automatic_correction_applied": False,
    }
    (output / "clock-offset-candidates.json").write_text(json.dumps(summary, indent=2) + "\n")
    return summary


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit("Usage: export_offset_candidates.py SOURCE_ROOT OUTPUT_DIR")
    print(json.dumps(main(Path(sys.argv[1]), Path(sys.argv[2])), indent=2))
