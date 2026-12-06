"""Read-only localhost HTTP interface for the same query service as Python."""

from __future__ import annotations

import base64
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, JsonValue

from .query import MAX_RESULTS, QueryService, UnknownChannelError


class ChannelMetadata(BaseModel):
    model_config = ConfigDict(extra="allow")
    key: str
    units: str | None
    instrument_key: str
    stream_key: str


class ArchiveMetadata(BaseModel):
    archive: dict[str, JsonValue]
    instruments: list[dict[str, JsonValue]]
    channels: list[ChannelMetadata]


class SourceReference(BaseModel):
    segment_uuid: str | None = None
    record_id: int | None = None
    sample_id: int | None = None
    config_digest: str | None = None
    calibration_revision: str | None = None


class EvaluatedValue(BaseModel):
    channel: str
    value: JsonValue
    units: str | None
    timestamp_ns: int
    source_timestamps_ns: list[int]
    source_records: list[SourceReference]
    method: str
    status: Literal["observed", "interpolated", "held", "stale", "unavailable"]
    qc: Literal[1, 2, 3, 4, 9] | None
    usable: bool
    reason: str | None
    age_seconds: float | None
    data_gap: bool = False


class Observation(BaseModel):
    model_config = ConfigDict(extra="allow")
    sample_id: int
    record_id: int
    channel_key: str
    event_time_ns: int | None
    receive_time_ns: int | None
    value: JsonValue
    qc: Literal[1, 2, 3, 4, 9]
    qc_results: dict[str, Any]
    config_digest: str
    segment_uuid: str
    units: str | None


class Record(BaseModel):
    model_config = ConfigDict(extra="allow")
    record_id: int
    event_time_ns: int | None
    receive_time_ns: int | None
    native_payload: str = Field(description="Original source bytes encoded as standard RFC 4648 Base64.")
    native_payload_encoding: Literal["base64"]


class SeriesPoint(BaseModel):
    timestamp_ns: int
    values: list[EvaluatedValue]


def create_app(root: str | Path) -> FastAPI:
    """Construct an app; no writer, request state, or external database is used."""
    archive = QueryService.open(root)
    app = FastAPI(title="Icy Seas Instrument Archive Standard", version="0.2.0",
                  description="Read-only IAS archive. All intervals include start and exclude end. "
                  "Timestamp query parameters require ISO 8601 with an explicit UTC offset. "
                  "Binary and text native payloads are returned as Base64 source bytes.")

    @app.exception_handler(UnknownChannelError)
    async def unknown_channel(_request: Request, exc: UnknownChannelError) -> JSONResponse:
        return JSONResponse(status_code=404, content={"detail": str(exc)})

    @app.exception_handler(ValueError)
    async def invalid_query(_request: Request, exc: ValueError) -> JSONResponse:
        return JSONResponse(status_code=422, content={"detail": str(exc)})

    @app.get("/v1/archive", response_model=ArchiveMetadata)
    def archive_metadata() -> dict[str, Any]:
        return archive.archive_info()

    @app.get("/v1/channels", response_model=list[ChannelMetadata])
    def channels() -> list[dict[str, Any]]:
        return archive.channels()

    @app.get("/v1/channels/{channel_key}/latest", response_model=EvaluatedValue)
    def latest(channel_key: str, as_of: str | None = Query(None, description="ISO 8601 UTC offset required; defaults to current UTC.")) -> dict[str, Any]:
        return archive.latest(channel_key, as_of=as_of)

    @app.get("/v1/records", response_model=list[Record])
    def records(stream: str | None = None, start: str | None = None, end: str | None = None,
                time_basis: Literal["event", "receive"] = "event",
                limit: int = Query(1000, ge=1, le=MAX_RESULTS), offset: int = Query(0, ge=0)) -> list[dict[str, Any]]:
        rows = archive.records(stream=stream, start=start, end=end, time_basis=time_basis, limit=limit, offset=offset)
        return [{**row, "native_payload": base64.b64encode(row["native_payload"]).decode("ascii"),
                 "native_payload_encoding": "base64"} for row in rows]

    @app.get("/v1/observations", response_model=list[Observation])
    def observations(channel: str, start: str | None = None, end: str | None = None,
                     time_basis: Literal["event", "receive"] = "event",
                     limit: int = Query(1000, ge=1, le=MAX_RESULTS), offset: int = Query(0, ge=0)) -> list[dict[str, Any]]:
        return archive.observations(channel, start=start, end=end, time_basis=time_basis, limit=limit, offset=offset)

    @app.get("/v1/at", response_model=list[EvaluatedValue])
    def at(timestamp: str, channels: list[str] | None = Query(None, description="Repeat channels= for multiple channel keys; defaults to all channels.")) -> list[dict[str, Any]]:
        return archive.at(timestamp, channels=channels)

    @app.get("/v1/series", response_model=list[SeriesPoint])
    def series(start: str, end: str, step_seconds: float = Query(1.0, gt=0),
               channels: list[str] | None = Query(None)) -> list[dict[str, Any]]:
        return archive.series(start, end, step_seconds=step_seconds, channels=channels)

    return app
