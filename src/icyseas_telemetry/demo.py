"""Deterministic test data for seven instrument installations, six instrument types."""
from __future__ import annotations

from importlib.resources import files
import json
import math
from pathlib import Path
import struct
import tempfile

from .archive import Archive
from .timeutil import format_ns, parse_ns


def nmea(body: str) -> bytes:
    checksum = 0
    for character in body:
        checksum ^= ord(character)
    return f"${body}*{checksum:02X}\r\n".encode("ascii")


def create_demo(output: str | Path) -> Archive:
    """Create and seal a 12-second archive; source bytes are reproducible."""
    with tempfile.TemporaryDirectory(prefix="tas-synthetic-") as temp:
        directory = Path(temp)
        configuration = directory / "instruments.toml"
        configuration.write_bytes(files("icyseas_telemetry").joinpath("data/instruments.toml").read_bytes())
        archive = Archive.create(output, configuration)
        start = parse_ns("2026-01-02T00:00:00Z")
        with archive.writer() as writer:
            for device in (1, 2):
                rows = ["timestamp,temperature_count,salinity,pressure\n"]
                for i in range(240):
                    if 100 <= i < 130:  # 1.5-second gap: linear bridging must fail.
                        continue
                    t = start + i * 50_000_000
                    if i == 50:
                        t -= 50_000_000  # duplicate; never overwrites.
                    if i == 70:
                        t -= 150_000_000  # late observation.
                    count = 1000 + i if device == 1 else 900 + i
                    if 140 <= i < 155:
                        count = 1150  # flatline window.
                    if i == 30:
                        count = 9000  # gross range + rate failure.
                    if i == 80:
                        count += 100  # rate failure without gross range failure.
                    text = "NA" if i == 90 else str(count)
                    rows.append(f"{format_ns(t)},{text},{34 + i * .0001:.4f},{10 + i * .01:.2f}\n")
                source = directory / f"ctd-{device}.csv"
                source.write_text("".join(rows))
                writer.ingest(f"ctd.0{device}.csv", source, retain_original=True)
            source = directory / "fluorometer.csv"
            source.write_text("timestamp,count_1,count_2,count_3\n" + "".join(
                f"{format_ns(start + i * 1_000_000_000)},{100 + i},{200 + i},{300 + i}\n" for i in range(12)))
            writer.ingest("fluorometer.01.csv", source, retain_original=True)
            source = directory / "acs.bin"
            source.write_bytes(b"".join(struct.pack("<q62f", start + i * 100_000_000,
                *(i + band / 100 for band in range(62))) for i in range(120)))
            writer.ingest("acs.01.binary", source, retain_original=True)
            source = directory / "flight.csv"
            source.write_text("timestamp,flow,heading,roll,pitch,yaw\n" + "".join(
                f"{format_ns(start + i * 200_000_000)},2.5,{(359 + 2*i) % 360},{math.sin(i):.5f},0,{(359 + 2*i) % 360}\n" for i in range(60)))
            writer.ingest("flight.01.csv", source, retain_original=True)
            source = directory / "navigation.nmea"
            payloads = [nmea("GNGGA,235958.00,4807.038,N,01131.000,E,1,08,0.9,10.0,M,0,M,,"),
                        nmea("GNRMC,235959.00,A,4807.038,N,01131.000,E,2.0,359.0,010126,,,A"),
                        nmea("GPGGA,000000.00,4807.038,N,01131.000,E,1,08,0.9,10.0,M,0,M,,")]
            for i in range(1, 12):
                payloads.append(nmea(f"GNRMC,0000{i:02d}.00,A,4807.038,N,01131.000,E,2.0,{i}.0,020126,,,A"))
            payloads.append(nmea("GNRMC,000012.00,V,4807.038,N,01131.000,E,2.0,1.0,020126,,,N"))
            payloads.append(b"$GPRMC,000013.00,A,4807.038,N,01131.000,E,2.0,1.0,020126,,,A*00\r\n")
            source.write_bytes(b"".join(payloads))
            writer.ingest("gps.01.nmea", source, retain_original=True)
            source = directory / "system.jsonl"
            source.write_text("".join(json.dumps({"timestamp": format_ns(start + i * 1_000_000_000),
                "event": {"message": f"synthetic acquisition {i}", "level": "info"}}) + "\n" for i in (0, 3, 6, 9)) + "{malformed log\n")
            writer.ingest("system.01.jsonl", source, retain_original=True)
            # A live envelope follows exactly the historical pipeline. This
            # receive timestamp is deliberately distinct from device event time.
            writer.append("system.01.jsonl", json.dumps({"timestamp": format_ns(start + 12_000_000_000),
                "event": {"message": "live envelope", "level": "info"}}),
                receive_time_ns=start + 12_050_000_000, provenance={"transport": "demo-live"})
            writer.seal()
    return archive
