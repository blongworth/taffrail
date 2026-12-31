from __future__ import annotations

import json
import threading
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from taffrail import api, live
from taffrail.db import latest_positions

FIX = {
    "received_at": "2026-11-15T12:35:19+00:00",
    "fix_time": "2026-11-15T12:35:19+00:00",
    "sentence_type": "RMC",
    "latitude": 41.526,
    "longitude": -70.673,
    "raw": "$GPRMC,123519",
}


@pytest.fixture
def client(engine, monkeypatch, tmp_path):
    monkeypatch.delenv("TRACKER_INGEST_TOKEN", raising=False)
    monkeypatch.delenv("COLLECT", raising=False)
    monkeypatch.setattr(live, "STATIONS_CACHE_PATH", str(tmp_path / "stations.json"))
    monkeypatch.setattr(live, "BASEMAP_DIR", str(tmp_path / "tiles"))
    monkeypatch.setattr(live, "STATIONS_URL", "https://stations.example/file.csv")
    live.reset_waypoints()
    with TestClient(live.app) as c:
        yield c
    live.reset_waypoints()


def test_web_app_serves_map_and_health(client):
    assert client.get("/").status_code == 200
    health = client.get("/health").json()
    assert health["status"] == "ok"
    assert health["last_fix_received_at"] is None
    assert health["last_fix_age_seconds"] is None


def test_no_local_basemap_by_default(client):
    html_tag = client.get("/").text.split("<html", 1)[1].split(">", 1)[0]
    assert "data-local-basemap" not in html_tag
    assert client.get("/tiles/basemap.pmtiles").status_code == 404


def test_local_basemap_served_with_range(client):
    tiles = Path(live.BASEMAP_DIR)
    tiles.mkdir()
    (tiles / "basemap.pmtiles").write_bytes(bytes(range(256)) * 4)
    assert "data-local-basemap>" in client.get("/").text
    r = client.get("/tiles/basemap.pmtiles", headers={"Range": "bytes=0-15"})
    assert r.status_code == 206
    assert r.content == bytes(range(16))


def test_pages_default_to_world_view_and_taffrail_title(client):
    for path in ("/", "/eta", "/about"):
        page = client.get(path).text
        assert 'data-map-center="0.0,20.0" data-map-zoom="2.0"' in page
        assert "<title>Taffrail \u2014" in page


def test_pages_use_site_title_and_map_center(client, monkeypatch):
    monkeypatch.setattr(live, "TRACKER_TITLE", "R/V <Test> & Co")
    monkeypatch.setattr(live, "MAP_CENTER", "-70.65, 41.55")
    monkeypatch.setattr(live, "MAP_ZOOM", "8")
    for path in ("/", "/eta", "/about"):
        page = client.get(path).text
        assert 'data-map-center="-70.65,41.55" data-map-zoom="8.0"' in page
        assert "<title>R/V &lt;Test&gt; &amp; Co \u2014" in page


@pytest.mark.parametrize(
    ("center", "zoom"),
    [("nonsense", "8"), ("-70.65", "8"), ("-200,41", "8"), ("-70,41", "zoomy")],
)
def test_bad_map_center_falls_back_to_world_view(client, monkeypatch, center, zoom):
    monkeypatch.setattr(live, "MAP_CENTER", center)
    monkeypatch.setattr(live, "MAP_ZOOM", zoom)
    assert 'data-map-center="0.0,20.0" data-map-zoom="2.0"' in client.get("/").text


@pytest.mark.parametrize(
    "path",
    [
        "/vendor/maplibre-gl.mjs",
        "/vendor/maplibre-gl-worker.mjs",
        "/vendor/maplibre-gl.css",
        "/vendor/pmtiles.js",
        "/vendor/protomaps-basemaps.js",
        "/vendor/sprites/light.json",
        "/vendor/sprites/light@2x.png",
        "/vendor/sprites/dark.json",
        "/vendor/sprites/dark@2x.png",
        # MapLibre requests glyphs by URL-encoded font stack.
        "/vendor/fonts/Noto%20Sans%20Regular/0-255.pbf",
        "/vendor/fonts/Noto%20Sans%20Medium/0-255.pbf",
        "/vendor/fonts/Noto%20Sans%20Italic/0-255.pbf",
    ],
)
def test_offline_map_assets_vendored(client, path):
    assert client.get(path).status_code == 200


def test_map_page_needs_no_external_fonts():
    html = (Path(live.LIVE_DIR) / "index.html").read_text()
    assert "demotiles.maplibre.org" not in html


def test_health_reports_last_fix(client):
    client.post("/positions/batch", json={"positions": [FIX]})
    health = client.get("/health").json()
    assert health["last_fix_received_at"] == "2026-11-15T12:35:19+00:00"
    assert health["last_fix_age_seconds"] >= 0


def test_api_positions_window_and_format(client):
    now = datetime.now(UTC).replace(microsecond=0)
    recent = {
        **FIX,
        "received_at": (now - timedelta(minutes=10)).isoformat(),
        "fix_time": None,
        "raw": "$recent",
    }
    old = {
        **FIX,
        "received_at": (now - timedelta(hours=3)).isoformat(),
        "fix_time": None,
        "raw": "$old",
    }
    client.post("/positions/batch", json={"positions": [old, recent]})

    assert client.get("/api/positions?window_hours=1").json() == [
        {
            "t": recent["received_at"],
            "lat": 41.526,
            "lon": -70.673,
            "sog": None,
            "cog": None,
            "gap": False,
        }
    ]
    both = client.get("/api/positions?window_hours=6").json()
    assert [p["gap"] for p in both] == [False, True]


def test_waypoints_empty_when_remote_unreachable(client, monkeypatch):
    monkeypatch.setattr(live.requests, "get", _offline)
    assert client.get("/api/waypoints").json() == []


WAYPOINTS_CSV = (
    "stationfullname,station,startDate,endDate,decimalLatitude,decimalLongitude,depth_m\n"
    "LTER2 ,L2  ,2018-01-01,current,41.03,-70.88,40.0\n"
    "LTER1,L1,2018-01-01,current,41.1967,-70.8833,NaN\n"
    "LTER1,L1old,2010-01-01,2017-12-31,41.0,-70.0,10\n"
    "LTER9,L9,2018-01-01,current,NaN,-70.0,10\n"
)


class WaypointsResp:
    text = WAYPOINTS_CSV

    def raise_for_status(self):
        pass


def _offline(*args, **kwargs):
    import requests

    raise requests.ConnectionError("offline")


def test_waypoints_parsed_from_csv(client, monkeypatch):
    monkeypatch.setattr(live.requests, "get", lambda *a, **k: WaypointsResp())
    assert client.get("/api/waypoints").json() == [
        {
            "station": "L1",
            "name": "LTER1",
            "lat": 41.1967,
            "lon": -70.8833,
            "depth_m": None,
        },
        {
            "station": "L2",
            "name": "LTER2",
            "lat": 41.03,
            "lon": -70.88,
            "depth_m": 40.0,
        },
    ]


def test_no_stations_without_stations_url(client, monkeypatch):
    def fail(*args, **kwargs):
        raise AssertionError("no request without STATIONS_URL")

    monkeypatch.setattr(live, "STATIONS_URL", "")
    monkeypatch.setattr(live.requests, "get", fail)
    assert client.get("/api/waypoints").json() == []
    assert client.get("/api/eta/stations").status_code == 503


def test_saved_stations_served_without_stations_url(client, monkeypatch):
    monkeypatch.setattr(live.requests, "get", lambda *a, **k: WaypointsResp())
    online = client.get("/api/waypoints").json()

    live.reset_waypoints()
    monkeypatch.setattr(live, "STATIONS_URL", "")
    monkeypatch.setattr(live.requests, "get", _offline)
    assert client.get("/api/waypoints").json() == online


def test_waypoints_minimal_csv(client, monkeypatch):
    """A hand-made list needs only station and coordinates."""

    class Minimal(WaypointsResp):
        text = "station,decimalLatitude,decimalLongitude\nA ,41.5,-70.5\nB,40.5,-70.0\n"

    monkeypatch.setattr(live.requests, "get", lambda *a, **k: Minimal())
    assert client.get("/api/waypoints").json() == [
        {"station": "A", "name": "A", "lat": 41.5, "lon": -70.5, "depth_m": None},
        {"station": "B", "name": "B", "lat": 40.5, "lon": -70.0, "depth_m": None},
    ]


def test_waypoints_served_from_saved_copy_when_offline(client, monkeypatch):
    monkeypatch.setattr(live.requests, "get", lambda *a, **k: WaypointsResp())
    online = client.get("/api/waypoints").json()
    assert [w["station"] for w in online] == ["L1", "L2"]
    assert json.loads(Path(live.STATIONS_CACHE_PATH).read_text()) == online

    live.reset_waypoints()  # e.g. the ship box rebooted at sea
    monkeypatch.setattr(live.requests, "get", _offline)
    assert client.get("/api/waypoints").json() == online


def test_waypoints_offline_retry_backoff(client, monkeypatch):
    calls = []

    def offline(*args, **kwargs):
        calls.append(1)
        _offline()

    monkeypatch.setattr(live.requests, "get", offline)
    client.get("/api/waypoints")
    client.get("/api/waypoints")
    assert len(calls) == 1  # second request didn't wait on the remote again

    monkeypatch.setattr(live, "_waypoints_retry_at", 0.0)  # backoff expired
    monkeypatch.setattr(live.requests, "get", lambda *a, **k: WaypointsResp())
    assert len(client.get("/api/waypoints").json()) == 2


def test_batch_ingest_on_web_app(client):
    r = client.post("/positions/batch", json={"positions": [FIX]})
    assert r.status_code == 201
    assert r.json() == {"status": "created", "count": 1}
    assert latest_positions(1)[0]["latitude"] == pytest.approx(41.526)


def test_batch_resend_stored_once(client):
    for _ in range(2):
        assert (
            client.post("/positions/batch", json={"positions": [FIX]}).status_code
            == 201
        )
    assert len(latest_positions(10)) == 1


def test_token_required_when_set(client, monkeypatch):
    monkeypatch.setenv("TRACKER_INGEST_TOKEN", "secret")
    body = {"positions": [FIX]}
    assert client.post("/positions/batch", json=body).status_code == 401
    assert (
        client.post(
            "/positions/batch", json=body, headers={"Authorization": "Bearer nope"}
        ).status_code
        == 401
    )
    ok = client.post(
        "/positions/batch", json=body, headers={"Authorization": "Bearer secret"}
    )
    assert ok.status_code == 201


def test_token_checked_before_body_is_parsed(client, monkeypatch):
    monkeypatch.setenv("TRACKER_INGEST_TOKEN", "secret")
    # 422 or 413 here would mean the server read the body of an unknown sender.
    for body in (b"not json", b"x" * (api.MAX_BODY_BYTES + 1)):
        assert client.post("/positions/batch", content=body).status_code == 401


def test_oversized_batch_rejected(client):
    batch = {"positions": [{**FIX, "raw": "x" * api.MAX_BODY_BYTES}]}
    assert client.post("/positions/batch", json=batch).status_code == 413

    def chunks():  # no Content-Length
        for _ in range(3):
            yield b"x" * (api.MAX_BODY_BYTES // 2)

    assert client.post("/positions/batch", content=chunks()).status_code == 413
    assert client.get("/health").json()["last_fix_received_at"] is None


def test_single_position_endpoint_removed(client):
    assert client.post("/positions", json=FIX).status_code in (404, 405)


def test_out_of_range_latitude_rejected(client):
    bad = {**FIX, "latitude": 91}
    assert client.post("/positions/batch", json={"positions": [bad]}).status_code == 422


def test_ingest_batch_accepts_dict_and_raw_json(engine):
    """The transport-independent entry point another transport (MQTT) would call."""
    assert api.ingest_batch({"positions": [FIX]}) == 1
    assert (
        api.ingest_batch(json.dumps({"positions": [FIX]}).encode()) == 1
    )  # redelivery
    assert len(latest_positions(10)) == 1
    with pytest.raises(ValidationError):
        api.ingest_batch(b'{"positions": [{"latitude": 1}]}')


def test_collect_starts_collector_thread(engine, monkeypatch):
    started = threading.Event()
    monkeypatch.setattr("taffrail.collector.collect_forever", started.set)
    monkeypatch.setenv("COLLECT", "1")
    monkeypatch.setenv("NMEA_SOURCE", "tcp")
    monkeypatch.setenv("NMEA_HOST", "127.0.0.1")
    with TestClient(live.app):
        assert started.wait(2)


def test_bad_collector_config_stops_startup(engine, monkeypatch):
    """Not a dead thread behind a healthy-looking map: the app must not start."""
    started = threading.Event()
    monkeypatch.setattr("taffrail.collector.collect_forever", started.set)
    monkeypatch.setenv("COLLECT", "1")
    monkeypatch.setenv("NMEA_SOURCE", "tcp")
    monkeypatch.delenv("NMEA_HOST", raising=False)
    with pytest.raises(ValueError, match="NMEA_HOST"), TestClient(live.app):
        pass
    assert not started.is_set()


def test_no_collector_without_collect(engine, monkeypatch):
    started = threading.Event()
    monkeypatch.setattr("taffrail.collector.collect_forever", started.set)
    monkeypatch.delenv("COLLECT", raising=False)
    with TestClient(live.app):
        assert not started.wait(0.2)


# --- ETA ----------------------------------------------------------------------

ETA_STATIONS = [
    {
        "station": "L1",
        "name": "LTER1",
        "lat": 41.2,
        "lon": -70.88,
        "depth_m": 30.0,
    },  # behind
    {
        "station": "L5",
        "name": "LTER5",
        "lat": 40.9,
        "lon": -70.88,
        "depth_m": 60.0,
    },  # 6 nm ahead
    {
        "station": "L9",
        "name": "LTER9",
        "lat": 40.5,
        "lon": -70.88,
        "depth_m": 90.0,
    },  # 30 nm ahead
]
ETA_KEYS = {
    "target",
    "reason",
    "distance_nm",
    "bearing_deg",
    "ttg_s",
    "eta",
    "eta_epoch",
    "vmg_kn",
    "speed_kn",
    "speed_source",
    "fix_time",
    "fix_epoch",
    "fix_age_s",
    "stale",
    "next_fix_epoch",
}


@pytest.fixture
def stations(monkeypatch):
    monkeypatch.setattr(live, "load_waypoints", lambda: ETA_STATIONS)


def steaming_south(client, minutes=10, sog=10.0, cog=180.0):
    """Fixes every minute for `minutes`, the newest 30 s ago at 41.0 N, 70.88 W."""
    now = datetime.now(UTC).replace(microsecond=0)
    fixes = []
    for i in range(minutes):
        t = (now - timedelta(seconds=30 + 60 * i)).isoformat()
        fixes.append(
            {
                **FIX,
                "received_at": t,
                "fix_time": t,
                "latitude": 41.0 + i * sog / 3600,
                "longitude": -70.88,
                "speed_knots": sog,
                "course_deg": cog,
                "raw": f"$eta{i}",
            }
        )
    assert client.post("/positions/batch", json={"positions": fixes}).status_code == 201
    return now - timedelta(seconds=30)


def test_eta_to_station_from_mean_sog(client, stations):
    fix_time = steaming_south(client)
    r = client.get("/api/eta?station=L5").json()
    assert set(r) == ETA_KEYS
    assert r["target"] == {
        "mode": "station",
        "station": "L5",
        "name": "LTER5",
        "lat": 40.9,
        "lon": -70.88,
    }
    assert r["distance_nm"] == pytest.approx(6.0, abs=0.01)
    assert r["bearing_deg"] == 180.0
    assert (r["speed_kn"], r["speed_source"]) == (10.0, "sog_1min")
    assert r["ttg_s"] == pytest.approx(2160, abs=5)
    assert r["fix_epoch"] == int(fix_time.timestamp())
    assert r["eta_epoch"] == r["fix_epoch"] + r["ttg_s"]
    assert r["eta"] == datetime.fromtimestamp(r["eta_epoch"], UTC).isoformat()
    assert r["stale"] is False and 25 <= r["fix_age_s"] <= 60
    assert r["vmg_kn"] == pytest.approx(10.0)  # heading straight at it
    assert r["next_fix_epoch"] == r["fix_epoch"] + 60  # fixes a minute apart


@pytest.mark.parametrize(
    ("cog", "expected"), [(240.0, 5.0), (0.0, -10.0)]
)  # 60 deg off; away
def test_eta_vmg_off_course(client, stations, cog, expected):
    steaming_south(client, cog=cog)
    assert client.get("/api/eta?station=L5").json()["vmg_kn"] == pytest.approx(
        expected, abs=0.01
    )


def test_eta_planned_speed_overrides_sog(client, stations, monkeypatch):
    steaming_south(client)
    r = client.get("/api/eta?station=L5&speed_kn=12").json()
    assert (r["speed_kn"], r["speed_source"]) == (12.0, "planned")
    assert r["ttg_s"] == pytest.approx(1800, abs=5)
    monkeypatch.setattr(live, "ETA_PLANNED_SPEED_KN", "6")
    assert client.get("/api/eta?station=L5").json()["ttg_s"] == pytest.approx(
        3600, abs=5
    )


def test_eta_auto_predicts_nearest_station_ahead(client, stations):
    steaming_south(client)
    r = client.get("/api/eta").json()
    assert r["target"]["mode"] == "auto"
    assert r["target"]["station"] == "L5"  # not L1 (behind) or L9 (farther)


def test_eta_auto_nothing_ahead(client, stations):
    steaming_south(client, cog=90.0)
    r = client.get("/api/eta").json()
    assert set(r) == ETA_KEYS
    assert (r["target"], r["reason"]) == (None, "no station ahead")
    assert r["ttg_s"] is None and r["fix_time"] is not None


def test_eta_default_target_from_env(client, stations, monkeypatch):
    steaming_south(client)
    monkeypatch.setattr(live, "ETA_DEFAULT_TARGET", "L9")
    assert client.get("/api/eta").json()["target"]["station"] == "L9"


def test_eta_to_point(client, monkeypatch):
    steaming_south(client)
    monkeypatch.setattr(live, "load_waypoints", list)  # stations not needed
    r = client.get("/api/eta?lat=41.1&lon=-70.88&name=Buoy").json()
    assert r["target"] == {
        "mode": "point",
        "station": None,
        "name": "Buoy",
        "lat": 41.1,
        "lon": -70.88,
    }
    assert r["bearing_deg"] == pytest.approx(0, abs=0.1)
    assert client.get("/api/eta?lat=41.1").status_code == 422


def test_eta_errors(client, stations, monkeypatch):
    steaming_south(client)
    assert client.get("/api/eta?station=NOPE").status_code == 404
    monkeypatch.setattr(live, "load_waypoints", list)
    assert client.get("/api/eta?station=L5").status_code == 503
    assert client.get("/api/eta/stations").status_code == 503


def test_eta_without_fixes(client, stations):
    r = client.get("/api/eta?station=L5").json()
    assert set(r) == ETA_KEYS
    assert r["target"]["station"] == "L5"
    assert r["distance_nm"] is None and r["ttg_s"] is None and r["fix_time"] is None
    assert r["next_fix_epoch"] is None
    assert r["stale"] is False
    auto = client.get("/api/eta").json()
    assert (auto["target"], auto["reason"]) == (None, "no position yet")


def test_eta_stations_nearest_first(client, stations):
    steaming_south(client)
    body = client.get("/api/eta/stations").json()
    rows = body["stations"]
    assert [r["station"] for r in rows] == ["L5", "L1", "L9"]
    assert set(rows[0]) == {
        "station",
        "name",
        "distance_nm",
        "ttg_s",
        "eta",
        "eta_epoch",
        "vmg_kn",
    }
    assert rows[0]["ttg_s"] == pytest.approx(2160, abs=5)
    # Steaming south: closing on L5 ahead, opening from L1 behind.
    assert rows[0]["vmg_kn"] == pytest.approx(10.0) and rows[1][
        "vmg_kn"
    ] == pytest.approx(-10.0)
    assert (
        body["speed_kn"] == 10.0
        and body["fix_epoch"] == rows[0]["eta_epoch"] - rows[0]["ttg_s"]
    )


def test_eta_page_and_script_served(client):
    page = client.get("/eta")
    assert page.status_code == 200 and '<script src="eta.js">' in page.text
    script = client.get("/eta.js")
    assert script.status_code == 200
    assert script.headers["content-type"].startswith("text/javascript")
    assert '<script src="eta.js">' in client.get("/").text


def test_every_page_loads_theme_script_first(client):
    script = client.get("/theme.js")
    assert script.status_code == 200
    assert script.headers["content-type"].startswith("text/javascript")
    for path in ("/", "/eta", "/about"):
        page = client.get(path).text
        # In <head>, before any other script, so the page never flashes the wrong theme.
        assert page.index('<script src="theme.js">') == page.index("<script")
        assert page.index('<script src="theme.js">') < page.index("</head>")
        assert "prefers-color-scheme" not in page  # theme.js decides, not the CSS


def test_pages_link_to_each_other(client):
    assert all(f'href="{p}"' in client.get("/").text for p in ("eta", "about"))
    assert all(f'href="{p}"' in client.get("/eta").text for p in ("./", "about"))
    assert all(f'href="{p}"' in client.get("/about").text for p in ("./", "eta"))


def test_pages_use_relative_urls(client):
    """Root-absolute URLs ("/api/...") would break the app under /taffrail/ on the ship box."""
    import re

    for path in ("/", "/eta", "/eta.js", "/about"):
        text = client.get(path).text
        assert not re.findall(
            r"""["'`]/(?:api|track|tiles|vendor|eta|about)\b""", text
        ), path
        assert "location.origin" not in text, path


GARMIN_SAMPLE = (
    Path(__file__).resolve().parents[1]
    / "garmin"
    / "taffrail_eta"
    / "resources"
    / "jsonData"
    / "eta_sample.json"
)


def _shape(value):
    """Keys and JSON types, recursively; None matches any type (nullable fields)."""
    if isinstance(value, dict):
        return {k: _shape(v) for k, v in value.items()}
    return None if value is None else type(value).__name__


def _same_shape(real, sample):
    if isinstance(sample, dict) and isinstance(real, dict):
        return set(real) == set(sample) and all(
            _same_shape(real[k], sample[k]) for k in sample
        )
    return real is None or sample is None or type(real) is type(sample)


def test_garmin_sample_matches_api(client, stations):
    """The watch's unit tests parse eta_sample.json; keep it in step with /api/eta."""
    sample = json.loads(GARMIN_SAMPLE.read_text())
    steaming_south(client)
    real = {
        "station": client.get("/api/eta?station=L5").json(),
        "auto": client.get("/api/eta").json(),
    }
    for name in ("station", "auto"):
        assert _same_shape(real[name], sample[name]), (
            name,
            _shape(real[name]),
            _shape(sample[name]),
        )
    for case in sample.values():
        assert set(case) == ETA_KEYS
