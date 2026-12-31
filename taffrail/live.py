"""Taffrail web app: live MapLibre map fed by SSE, plus position ingest.

Serves:
  GET  /                -> static MapLibre page
  GET  /track           -> Server-Sent Events stream of the latest position
  GET  /api/positions   -> initial position window for the track line
  GET  /api/waypoints   -> current stations from STATIONS_URL
  GET  /tiles/basemap.pmtiles -> offline basemap (Range requests), if BASEMAP_DIR has one
  GET  /api/eta         -> distance / time to go / ETA to a station, a point, or the predicted next station
  GET  /api/eta/stations -> the same for every station, nearest first
  GET  /eta             -> static page listing time to go
  GET  /about           -> static page explaining the site
  GET  /health          -> health check (from api.router)
  POST /positions/batch -> token-gated ingest (from api.router)

With COLLECT=1 (`taffrail --collect`) it also runs the NMEA collector in
a background thread, so one process reads, logs, forwards, and serves the map.
"""

from __future__ import annotations

import asyncio
import csv
import html
import json
import logging
import math
import os
import threading
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from io import StringIO
from pathlib import Path
from typing import Any

import requests
from fastapi import FastAPI, HTTPException, Query
from fastapi.responses import FileResponse, HTMLResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from .api import router as ingest_router
from .db import get_engine, latest_positions, track_positions
from .eta import (
    bearing_deg,
    distance_nm,
    mean_sog,
    next_fix_time,
    predict_next,
    time_to_go,
    vmg,
)

LOG = logging.getLogger(__name__)

LIVE_DIR = Path(__file__).parent / "static"
LIVE_REFRESH_SECONDS = float(os.getenv("LIVE_REFRESH_SECONDS", "10"))
# The map flags the feed stale when the newest fix is older than this. Fixes
# arrive once per averaging window (AVERAGE_SECONDS: 10 s on the collector,
# 60 s on the Pico) and are stamped at its midpoint, so 3 min avoids false
# alarms from a gap of a few windows.
STALE_AFTER_SECONDS = float(os.getenv("STALE_AFTER_SECONDS", "180"))
# Station list (CSV; README "Stations"), e.g. the NES-LTER API's
# https://nes-lter-api.whoi.edu/api/stations/file.csv. Unset: no stations.
STATIONS_URL = os.getenv("STATIONS_URL", "")
# Last fetched station list, served when STATIONS_URL is unreachable.
STATIONS_CACHE_PATH = os.getenv("STATIONS_CACHE_PATH", "data/stations.json")
WAYPOINTS_RETRY_SECONDS = 600
# Optional offline basemap (Protomaps PMTiles extract) for a ship with no
# internet; see README "Offline basemap". Absent on Railway.
BASEMAP_DIR = os.getenv("BASEMAP_DIR", "data/tiles")
BASEMAP_FILE = "basemap.pmtiles"
# /api/eta defaults when a client names no target or speed.
ETA_DEFAULT_TARGET = os.getenv("ETA_DEFAULT_TARGET", "auto")  # "auto" or a station id
ETA_PLANNED_SPEED_KN = os.getenv("ETA_PLANNED_SPEED_KN")  # unset: use recent mean SOG
ETA_SOG_MINUTES = float(os.getenv("ETA_SOG_MINUTES", "1"))
# Site settings for the pages: the name in the browser tab, and where the map
# opens before the first fix ("lon,lat"; the default is a world view).
TRACKER_TITLE = os.getenv("TRACKER_TITLE", "Taffrail")
MAP_CENTER = os.getenv("MAP_CENTER", "0,20")
MAP_ZOOM = os.getenv("MAP_ZOOM", "2")
DEFAULT_MAP_VIEW = (0.0, 20.0, 2.0)


@asynccontextmanager
async def lifespan(_: FastAPI):
    # Fail loudly at startup if DB config is wrong.
    get_engine()
    if os.getenv("COLLECT", "").lower() in ("1", "true", "yes"):
        # Imported lazily: a server-only deployment never needs the collector.
        from .collector import collect_forever, source_config

        # Checked here, not only in the thread: an exception there would leave the
        # map up (and /health 200) with no collector, and systemd would never notice.
        source_config()
        LOG.info("COLLECT is set; starting NMEA collector thread")
        # Daemon thread: it blocks on socket/serial reads and simply ends with the process.
        threading.Thread(target=collect_forever, name="collector", daemon=True).start()
    yield


app = FastAPI(title=TRACKER_TITLE, lifespan=lifespan)
app.include_router(ingest_router)


def _compact_position(row: dict) -> dict:
    t = row.get("display_time")
    return {
        "t": t.isoformat() if t is not None else None,
        "lat": row.get("latitude"),
        "lon": row.get("longitude"),
        "sog": row.get("speed_knots"),
        "cog": row.get("course_deg"),
    }


def _heading(row: dict, prev: dict | None) -> float | None:
    """COG when present, otherwise the direction of travel between the last two fixes."""
    if row.get("course_deg") is not None:
        return float(row["course_deg"])
    if prev is None:
        return None
    return bearing_deg(
        prev["latitude"], prev["longitude"], row["latitude"], row["longitude"]
    )


async def _position_stream() -> AsyncIterator[str]:
    """Yield the latest position (and calculated heading) every LIVE_REFRESH_SECONDS."""
    while True:
        rows = await asyncio.to_thread(latest_positions, 2)
        row = rows[0] if rows else None
        if row:
            payload = {
                **_compact_position(row),
                "heading": _heading(row, rows[1] if len(rows) > 1 else None),
                "stale_after": STALE_AFTER_SECONDS,
            }
            yield f"data: {json.dumps(payload)}\n\n"
        else:
            # SSE comment: keeps the connection alive while the table is empty.
            yield ": waiting for first position\n\n"
        await asyncio.sleep(LIVE_REFRESH_SECONDS)


def _float_or_none(value: str | None) -> float | None:
    """CSV cell to float; empty and "NaN" cells become None."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(number) else number


_waypoints: list[dict[str, Any]] | None = None  # last successful remote fetch
_waypoints_retry_at = 0.0  # monotonic time before which the remote isn't retried
_waypoints_lock = threading.Lock()


def load_waypoints() -> list[dict[str, Any]]:
    """Current stations from STATIONS_URL: fetched once, saved to STATIONS_CACHE_PATH.

    Offline (a ship at sea), falls back to the last saved copy, or [] if
    there is none, and retries the remote only every WAYPOINTS_RETRY_SECONDS
    so requests don't each wait out the fetch timeout. With STATIONS_URL unset
    (e.g. an env file written before it existed) the saved copy is still served.
    """
    global _waypoints, _waypoints_retry_at
    if not STATIONS_URL:
        return _read_station_cache()
    with _waypoints_lock:
        if _waypoints is not None:
            return _waypoints
        if time.monotonic() < _waypoints_retry_at:
            return _read_station_cache()
        try:
            stations = _fetch_waypoints()
        except Exception as exc:
            _waypoints_retry_at = time.monotonic() + WAYPOINTS_RETRY_SECONDS
            LOG.warning(
                "Station list fetch failed (%s); using %s", exc, STATIONS_CACHE_PATH
            )
            return _read_station_cache()
        _waypoints = stations
        _write_station_cache(stations)
        return stations


def reset_waypoints() -> None:
    """Forget the fetched station list and retry backoff (tests, reloads)."""
    global _waypoints, _waypoints_retry_at
    with _waypoints_lock:
        _waypoints = None
        _waypoints_retry_at = 0.0


def _read_station_cache() -> list[dict[str, Any]]:
    try:
        return json.loads(Path(STATIONS_CACHE_PATH).read_text())
    except (OSError, ValueError):
        return []


def _write_station_cache(stations: list[dict[str, Any]]) -> None:
    path = Path(STATIONS_CACHE_PATH)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(stations))
        tmp.replace(path)  # atomic: a power cut never leaves a half-written file
    except OSError as exc:
        LOG.warning("Could not save station list to %s: %s", path, exc)


def _fetch_waypoints() -> list[dict[str, Any]]:
    response = requests.get(STATIONS_URL, timeout=15)
    response.raise_for_status()
    stations = []
    for row in csv.DictReader(StringIO(response.text)):
        lat = _float_or_none(row.get("decimalLatitude"))
        lon = _float_or_none(row.get("decimalLongitude"))
        # endDate (NES-LTER): "current" or the date a station was retired.
        # Without the column every row counts as current.
        end = (row.get("endDate") or "current").strip().lower()
        if end != "current" or lat is None or lon is None:
            continue
        stations.append(
            {
                # Strip: the source has IDs with trailing spaces ("MVCO  "),
                # which break ?station= lookups.
                "station": row["station"].strip(),
                "name": (row.get("stationfullname") or row["station"]).strip(),
                "lat": lat,
                "lon": lon,
                "depth_m": _float_or_none(row.get("depth_m")),
            }
        )
    return sorted(stations, key=lambda w: (w["name"], w["station"]))


def _local_basemap() -> Path | None:
    path = Path(BASEMAP_DIR) / BASEMAP_FILE
    return path if path.is_file() else None


def _map_view() -> tuple[float, float, float]:
    """(lon, lat, zoom) from MAP_CENTER/MAP_ZOOM; a bad value warns and uses the world view."""
    try:
        lon, lat = (float(v) for v in MAP_CENTER.split(","))
        zoom = float(MAP_ZOOM)
    except ValueError:
        LOG.warning(
            "Bad MAP_CENTER=%r or MAP_ZOOM=%r; using a world view", MAP_CENTER, MAP_ZOOM
        )
        return DEFAULT_MAP_VIEW
    if not (-180 <= lon <= 180 and -90 <= lat <= 90 and 0 <= zoom <= 22):
        LOG.warning(
            "MAP_CENTER=%r or MAP_ZOOM=%r out of range; using a world view",
            MAP_CENTER,
            MAP_ZOOM,
        )
        return DEFAULT_MAP_VIEW
    return lon, lat, zoom


def _page(name: str) -> HTMLResponse:
    """A static page with the site settings filled in: TRACKER_TITLE in its
    <title>, and data attributes on <html> that the page's script reads."""
    text = (LIVE_DIR / name).read_text(encoding="utf-8")
    lon, lat, zoom = _map_view()
    attrs = f' data-map-center="{lon},{lat}" data-map-zoom="{zoom}"'
    if _local_basemap():
        # Tells the map to offer (and default to) the offline basemap.
        attrs += " data-local-basemap"
    text = text.replace('<html lang="en">', f'<html lang="en"{attrs}>', 1)
    text = text.replace("<title>Taffrail", "<title>" + html.escape(TRACKER_TITLE), 1)
    return HTMLResponse(text)


@app.get("/")
def index() -> HTMLResponse:
    return _page("index.html")


@app.get(f"/tiles/{BASEMAP_FILE}")
def basemap_tiles() -> FileResponse:
    """The PMTiles archive; FileResponse serves the Range requests pmtiles.js makes."""
    path = _local_basemap()
    if path is None:
        raise HTTPException(status_code=404, detail="No offline basemap installed")
    return FileResponse(path, media_type="application/octet-stream")


app.mount("/vendor", StaticFiles(directory=LIVE_DIR / "vendor"), name="vendor")


@app.get("/api/waypoints")
def waypoints() -> list[dict[str, Any]]:
    """Current stations; [] when STATIONS_URL is unset or unreachable."""
    try:
        return load_waypoints()
    except Exception:
        return []


@app.get("/track")
def track() -> StreamingResponse:
    return StreamingResponse(
        _position_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.get("/api/positions")
def positions(
    window_hours: float = Query(6.0, ge=0.01, le=720.0),
    max_points: int = Query(1000, ge=10, le=10000),
) -> list[dict]:
    """Positions within the last `window_hours`, thinned to at most `max_points`.

    `gap`: no fixes for over STALE_AFTER_SECONDS somewhere since the previous one.
    """
    since = datetime.now(UTC) - timedelta(hours=window_hours)
    return [
        {**_compact_position(row), "gap": row["gap"]}
        for row in track_positions(
            since=since, max_points=max_points, gap_seconds=STALE_AFTER_SECONDS
        )
    ]


@app.get("/eta")
def eta_page() -> HTMLResponse:
    return _page("eta.html")


@app.get("/about")
def about_page() -> HTMLResponse:
    return _page("about.html")


@app.get("/eta.js")
def eta_script() -> FileResponse:
    """Target storage and formatting shared by the map and the /eta page."""
    return FileResponse(LIVE_DIR / "eta.js", media_type="text/javascript")


@app.get("/theme.js")
def theme_script() -> FileResponse:
    """Light/dark theme (auto, or the viewer's choice), shared by every page."""
    return FileResponse(LIVE_DIR / "theme.js", media_type="text/javascript")


def _stations() -> list[dict[str, Any]]:
    """Station list for ETA lookups; 503 when there is none (STATIONS_URL unset or unreachable)."""
    try:
        stations = load_waypoints()
    except Exception:
        stations = []
    if not stations:
        raise HTTPException(status_code=503, detail="Station list unavailable")
    return stations


def _speed(speed_kn: float | None, now: datetime) -> tuple[float | None, str]:
    """Planned speed if given (query, then ETA_PLANNED_SPEED_KN), else recent mean SOG."""
    if speed_kn is not None:
        return speed_kn, "planned"
    if ETA_PLANNED_SPEED_KN:
        return float(ETA_PLANNED_SPEED_KN), "planned"
    recent = track_positions(
        since=now - timedelta(minutes=ETA_SOG_MINUTES), max_points=10000
    )
    return mean_sog(recent), f"sog_{ETA_SOG_MINUTES:g}min"


def _epoch(t: datetime | None) -> int | None:
    return int(t.timestamp()) if t is not None else None


def _eta_fields(fix: dict | None, lat: float, lon: float, speed: float | None) -> dict:
    """distance/bearing/ttg/eta from the fix to (lat, lon); nulls without a fix.

    ETA counts from the fix time, not now, so clients can count down from it.
    """
    if fix is None:
        return {
            "distance_nm": None,
            "bearing_deg": None,
            "ttg_s": None,
            "eta": None,
            "eta_epoch": None,
        }
    d = distance_nm(fix["latitude"], fix["longitude"], lat, lon)
    ttg = time_to_go(d, speed)
    eta = fix["display_time"] + timedelta(seconds=ttg) if ttg is not None else None
    return {
        "distance_nm": round(d, 2),
        "bearing_deg": round(
            bearing_deg(fix["latitude"], fix["longitude"], lat, lon), 1
        ),
        "ttg_s": ttg,
        "eta": eta.isoformat() if eta else None,
        "eta_epoch": _epoch(eta),
    }


def _fix_fields(fix: dict | None, now: datetime) -> dict:
    t = fix["display_time"] if fix else None
    age = round((now - t).total_seconds()) if t else None
    return {
        "fix_time": t.isoformat() if t else None,
        "fix_epoch": _epoch(t),
        "fix_age_s": age,
        "stale": age is not None and age > STALE_AFTER_SECONDS,
    }


def _target(station: dict) -> dict:
    return {
        "station": station["station"],
        "name": station["name"],
        "lat": station["lat"],
        "lon": station["lon"],
    }


@app.get("/api/eta")
def eta(
    station: str | None = None,
    lat: float | None = Query(None, ge=-90, le=90),
    lon: float | None = Query(None, ge=-180, le=180),
    name: str | None = None,
    speed_kn: float | None = Query(None, gt=0, le=50),
) -> dict[str, Any]:
    """Distance, time to go, and ETA from the latest fix to a target.

    Target: `station`, or a point (`lat` + `lon`, optional `name`), or neither
    for ETA_DEFAULT_TARGET ("auto" predicts the nearest station ahead).
    Every key is always present (nulls when unknown) so small clients can parse it.
    """
    if (lat is None) != (lon is None):
        raise HTTPException(status_code=422, detail="lat and lon go together")
    now = datetime.now(UTC)
    rows = latest_positions(
        4
    )  # newest for the fix and heading, all four for the cadence
    fix = rows[0] if rows else None
    heading = _heading(fix, rows[1] if len(rows) > 1 else None) if fix else None
    reason = None

    if lat is not None:
        target = {
            "mode": "point",
            "station": None,
            "name": name or "Point",
            "lat": lat,
            "lon": lon,
        }
    else:
        wanted = station or (
            None if ETA_DEFAULT_TARGET == "auto" else ETA_DEFAULT_TARGET
        )
        stations = _stations()
        if wanted is not None:
            match = next((s for s in stations if s["station"] == wanted), None)
            if match is None:
                raise HTTPException(
                    status_code=404, detail=f"Unknown station {wanted!r}"
                )
            target = {"mode": "station", **_target(match)}
        elif fix is None:
            target, reason = None, "no position yet"
        else:
            match = predict_next(fix["latitude"], fix["longitude"], heading, stations)
            target = {"mode": "auto", **_target(match)} if match else None
            if target is None:
                reason = "no course yet" if heading is None else "no station ahead"

    speed, source = _speed(speed_kn, now)
    made_good = None
    if target:
        fields = _eta_fields(fix, target["lat"], target["lon"], speed)
        if fix is not None:
            made_good = vmg(fix.get("speed_knots"), heading, fields["bearing_deg"])
    else:
        fields = _eta_fields(None, 0.0, 0.0, speed)
    return {
        "target": target,
        "reason": reason,
        **fields,
        # Speed made good toward the target at the fix: clients dead-reckon
        # the distance between fixes with it.
        "vmg_kn": round(made_good, 2) if made_good is not None else None,
        "speed_kn": round(speed, 2) if speed is not None else None,
        "speed_source": source,
        **_fix_fields(fix, now),
        # When the source should send its next fix, so clients can poll just
        # after it arrives instead of on a fixed timer.
        "next_fix_epoch": _epoch(next_fix_time([r["received_at"] for r in rows])),
    }


@app.get("/api/eta/stations")
def eta_stations(speed_kn: float | None = Query(None, gt=0, le=50)) -> dict[str, Any]:
    """Every station with distance / time to go / ETA from the latest fix, nearest first.

    Wrapped in {"stations": [...]}: Connect IQ's JSON parsing expects an object at the top.
    """
    now = datetime.now(UTC)
    stations = _stations()
    rows = latest_positions(2)
    fix = rows[0] if rows else None
    heading = _heading(fix, rows[1] if len(rows) > 1 else None) if fix else None
    speed, _ = _speed(speed_kn, now)
    result = []
    for s in stations:
        fields = _eta_fields(fix, s["lat"], s["lon"], speed)
        made_good = (
            vmg(fix.get("speed_knots"), heading, fields["bearing_deg"])
            if fix is not None
            else None
        )
        result.append(
            {
                "station": s["station"],
                "name": s["name"],
                "distance_nm": fields["distance_nm"],
                "ttg_s": fields["ttg_s"],
                "eta": fields["eta"],
                "eta_epoch": fields["eta_epoch"],
                "vmg_kn": round(made_good, 2) if made_good is not None else None,
            }
        )
    if fix is not None:
        result.sort(key=lambda r: r["distance_nm"])
    # speed_kn and fix_epoch let clients dead-reckon each row between fixes.
    return {
        "stations": result,
        "speed_kn": round(speed, 2) if speed is not None else None,
        "fix_epoch": _epoch(fix["display_time"]) if fix else None,
    }
