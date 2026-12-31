# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

Taffrail reads NMEA position sentences from a ship's TCP, UDP or serial NMEA source, logs them locally and forwards them to an ingest endpoint over HTTPS, stores them in SQLite (local) or Postgres (Railway), and renders a live MapLibre map fed over Server-Sent Events. No frontend build step — `taffrail/static/index.html` is a static page with a vendored MapLibre GL bundle.

## Commands

```bash
# Install
uv sync                      # or: python -m venv .venv && pip install -e .

# One process: web app (map + ingest), optionally with the collector thread
uv run taffrail --collect [--host 0.0.0.0] [--port 8090]   # ship: read NMEA, log, forward, serve map
uv run taffrail                                             # shore/server: map + ingest only
uv run taffrail-collector                                   # collector alone, no web app

curl http://127.0.0.1:8090/health
```

```bash
uv run pytest                                   # SQLite only; Postgres variants skip
docker compose up -d --wait postgres            # local Postgres (compose.yaml)
TEST_DATABASE_URL=postgresql://taffrail:taffrail@127.0.0.1:5432/taffrail_test uv run pytest   # SQLite + Postgres
```

```bash
uv run ruff check --fix . && uv run ruff format .   # lint + format (config in pyproject.toml)
```

Tests drop all tables in `TEST_DATABASE_URL`; `tests/conftest.py` refuses any URL that isn't localhost with `test` in the database name. There is no type checker configured; don't invent a command for one.

CI (`.github/workflows/ci.yml`) runs on every push: `ruff check`, `ruff format --check`, and pytest against a Postgres service container (so the Postgres variants run too). It does not build the Garmin app or test on the Pi's system Python.

### Full local end-to-end run

1. Fake NMEA source: `uv run python scripts/simulate_nmea_source.py --port 4000`
2. `NMEA_SOURCE=tcp NMEA_HOST=127.0.0.1 NMEA_PORT=4000 AVERAGE_SECONDS=10 uv run taffrail --collect` (10 s windows so fixes show up quickly)

For ship-to-shore forwarding, run a second `taffrail` with its own `DATABASE_PATH` and port, and point the collector's `TRACKER_API_URL` at it (README "Run without Railway"). Set `NMEA_SOURCE=tcp` explicitly when testing: the local `.env` may select a serial port.

The collector always logs fixes to its local DB; if `TRACKER_API_URL` is set it also forwards them.

## Architecture

```
Ship network (NMEA TCP 192.168.20.215:4000, UDP datagrams, or serial GPS/AIS)
        v
  collector (taffrail/collector.py)  -- parses NMEA, logs to local SQLite, forwards unsent rows
        v HTTPS POST /positions/batch
  web app (taffrail/live.py + api.router) -- FastAPI: ingest, SSE, static MapLibre page
        v
  DB (taffrail/db.py: SQLAlchemy, SQLite or Postgres)
```

One web app, `taffrail.live:app`, serves both the map and ingest (`api.router` is mounted on it). The same app runs everywhere:

- Railway: the `Procfile` `web` line (`taffrail --host 0.0.0.0 --port $PORT`), one service, `DATABASE_URL` -> Railway Postgres. The collector never runs on Railway (it can't reach the ship's private LAN).
- Ship: `taffrail --collect` starts the collector as a daemon thread in the app's lifespan (`COLLECT=1`), with a local SQLite DB, forwarding to Railway via `TRACKER_API_URL`.

### Module responsibilities

- `taffrail/nmea.py` — pure parsing: one `parse_line()` call turns a raw NMEA sentence into `(navigation, position)` dicts via `pynmea2`. No I/O. `navigation` carries speed/course from sentences like VTG that lack a position (e.g. GGA); `collector.py` merges the last-seen nav values onto position-bearing fixes so heading survives even when a GGA fix has no COG of its own.
- `taffrail/collector.py` — owns the read loop (TCP client, UDP listener on `NMEA_PORT` joining `NMEA_MULTICAST_GROUP` if set, or serial; chosen by `NMEA_SOURCE`/`NMEA_SERIAL_PORT`), averages fixes into UTC-aligned `AVERAGE_SECONDS` windows (default 10; 0 stores every fix) via `averaging.Averager`, and always inserts the resulting rows into the local DB. The read loops call `close_due_window()` between reads (TCP and UDP use a 1 s `SOURCE_POLL_SECONDS` recv timeout; serial relies on `NMEA_SERIAL_TIMEOUT`), so a window closes on time even when the GPS is silent or sending no-fix sentences, which never reach `add()`. When `TRACKER_API_URL` is set, a forwarder thread reads rows past the `forward_state` cursor and POSTs them in batches, advancing the cursor only on a 201 and backing off (up to 60 s) while the API is unreachable. A fresh `TRACKER_API_URL` on an existing local DB backfills its whole history. Source outages (`OSError`: refused/closed TCP, missing serial device) retry every 5 s, logging one warning and then a reminder every `SOURCE_WARNING_EVERY` attempts (~5 min), no tracebacks; config errors (bad `NMEA_SOURCE`, serial without `NMEA_SERIAL_PORT`, tcp without `NMEA_HOST`, a non-multicast `NMEA_MULTICAST_GROUP`) raise once before the loop.
- `taffrail/averaging.py` — `Averager`: 1 Hz fixes -> one row per UTC-aligned window (midpoint `fix_time`, `sentence_type="AVG"`, summary in `raw`, SOG-weighted vector-mean course, one sample per second so GGA/RMC pairs count once), plus epoch/ISO helpers. **The Pico runs this exact file** (copied to the board), so it may only import `math`, may only use functions CircuitPython's `math` has (no `math.hypot`), and must avoid CPython-only syntax/modules; `tests/test_averaging.py` enforces both.
- `taffrail/db.py` — single source of truth for the `positions` table schema and DB URL resolution. `database_url()` normalizes Railway's `postgres://`/`postgresql://` to `postgresql+psycopg://` since SQLAlchemy's psycopg3 driver requires that scheme. `get_engine()` is process-wide (`lru_cache`) and calls `metadata.create_all` so schema issues fail loudly at startup rather than on first write. It also creates a unique index on `(received_at, raw)` (with raw SQL, so existing tables get it too); inserts use `ON CONFLICT DO NOTHING`, so resending a fix is always harmless. Stored times are UTC; reads tag SQLite's naive values as UTC. `forward_state` holds the collector's forwarding cursor (`get_forward_cursor`/`unsent_positions`/`mark_forwarded`).
- `taffrail/api.py` — ingest: `PositionIn`/`PositionsIn` models, `ingest_batch()` (transport-independent validate + store; the seam for adding another transport such as an MQTT subscriber later), and `router` with `GET /health` (always 200 while up; reports `last_fix_received_at`/`last_fix_age_seconds` for monitoring, deliberately not failing when the ship is out of contact) and `POST /positions/batch`, Bearer-token gated via `TRACKER_INGEST_TOKEN` (checked by `TokenFirstRoute` before the body is read, which is capped at `MAX_BODY_BYTES`; if unset, ingest is unauthenticated; `run.py` refuses to start without it unless `--host` is loopback, so that only happens in local dev — the `Procfile` goes through `taffrail` rather than bare uvicorn for this reason). There is no single-position endpoint.
- `taffrail/live.py` — the web app: mounts `api.router`, starts the collector thread when `COLLECT` is set, `GET /` serves the static page, `GET /track` is the SSE stream (polls the DB for the latest fix every `LIVE_REFRESH_SECONDS`, computes heading from COG or, if absent, the bearing between the last two fixes), `GET /api/positions` returns a track window for initial page load, thinned in SQL by `db.track_positions()` (every Nth row via `row_number()`, newest always kept; `gap` marks rows with over `STALE_AFTER_SECONDS` of missing fixes before them, found before thinning, which the page draws dashed), `GET /api/waypoints` proxies+caches the current stations from the CSV at `STATIONS_URL` (NES-LTER API columns; only `station` and the coordinates are required; unset means no stations) for map display (parsed with stdlib `csv`; the project has no pandas dependency). `load_waypoints()` saves each successful fetch to `STATIONS_CACHE_PATH` and falls back to it when `STATIONS_URL` is unreachable (a ship at sea), retrying the remote at most every `WAYPOINTS_RETRY_SECONDS`; tests reset it with `reset_waypoints()`. `GET /`, `GET /eta` and `GET /about` (`static/about.html`, a short visitor explanation) go through `_page()`, which puts `TRACKER_TITLE` in the `<title>` and adds data attributes to `<html>` that the page scripts read: `data-map-center`/`data-map-zoom` (from `MAP_CENTER`/`MAP_ZOOM`, world view if unset or malformed; the 1° graticule is drawn around that center) and `data-local-basemap` when `$BASEMAP_DIR/basemap.pmtiles` exists; `GET /tiles/basemap.pmtiles` serves it (Range via `FileResponse`); the page then defaults to an offline Protomaps vector basemap. Glyphs, sprites, `pmtiles.js` and `protomaps-basemaps.js` are vendored in `static/vendor/` (provenance in its README), so the map needs no CDN. The map's card (`#hud`) has three sizes, full / data (no map settings) / one line, stepped with its −/+ buttons and saved in `localStorage` (`taffrail.hud`). The page (`static/index.html`) marks the feed stale when the newest fix is older than ``stale_after`, sent in each SSE message from `STALE_AFTER_SECONDS` (default 180 s), because the SSE stream re-sends the last stored fix even when no new data arrives.
- `taffrail/eta.py` — pure distance/bearing, next-station prediction (nearest station within ±30° of COG, > 0.5 nm away), mean SOG (over the last `ETA_SOG_MINUTES`, default 1), and time to go. `live.py` serves it as `GET /api/eta` (station, point, or `ETA_DEFAULT_TARGET`; every key always present for small clients, including `eta_epoch`/`fix_epoch` integers for the watch) and `GET /api/eta/stations` (wrapped in `{"stations": [...]}` because Connect IQ expects a JSON object at the top). ETA counts from the fix's `display_time`; `vmg_kn` (speed made good toward the target at the fix) lets clients dead-reckon distance and TTG between fixes, and `next_fix_epoch` (`eta.next_fix_time`) lets the watch fetch just after each new fix (`EtaModel.fetchDelay`) instead of on a fixed timer (the watch's `EtaModel.estimateTtg`, the web pages' `estimate()` in `eta.js`; keep the two in step). The map HUD and `/eta` page (`static/eta.html`) share `static/eta.js`; each browser keeps its own target in `localStorage`, and the server holds no target state.
- `garmin/taffrail_eta/` — Connect IQ (Monkey C) widget + glance for a Forerunner 165 that polls `/api/eta` through the phone. Logic lives in `source/EtaModel.mc` (no UI/network), unit-tested by `source/test/` against `resources/jsonData/eta_sample.json`; `tests/test_server.py::test_garmin_sample_matches_api` keeps that sample in step with the API. Build/test with `make` there (needs the Connect IQ SDK); `make package` builds the `.iq` for the Connect IQ Store (installed as a private beta app, the only way to set its Server URL in Garmin Connect).
- `deploy/sbc/` — ship box (Raspberry Pi/NUC) deployment: `install.sh` (idempotent install/update: `taffrail` user, root-owned code+venv in `/opt/taffrail` built with system `python3` and `/opt/uv/uv`, data in `/var/lib/taffrail`, settings in `/etc/taffrail.env`), `taffrail.service` (`taffrail --collect`), a daily backup timer running `backup_db.py` (stdlib SQLite online backup, tested by `tests/test_backup.py`), a udev rule example for a stable `/dev/taffrail-gps`, and optional HTTPS for the watch app: the cert for one permanent per-box `TLS_HOSTNAME` comes through WHOI into `/etc/letsencrypt/live/<TLS_HOSTNAME>/`; `setup_tls.sh` copies it to `/etc/taffrail/tls` (root-owned, readable by `taffrail`; root scripts must never write or run anything the service user can change) and links `tls_deploy_hook.sh` into certbot's `renewal-hooks/deploy` for renewals; optionally (Cloudflare DNS) `taffrail-dns.timer` runs `update_dns.py` (stdlib, tested by `tests/test_update_dns.py`) to point that name at whatever LAN address the current ship gives, and `run.py` serves HTTPS when `SSL_CERTFILE`/`SSL_KEYFILE` are set. `setup_proxy.sh` puts taffrail and aibol behind nginx (`proxy/`: routes in `ship-locations.conf`, shared by the HTTP-only `ship.conf` and `ship-tls.conf`, which adds port 443 with certbot's files for `TLS_HOSTNAME` and redirects only `http://<TLS_HOSTNAME>/`, so IP and `.local` addresses keep plain HTTP); the deploy hook reloads nginx after a renewal. README "Ship box", "HTTPS on the ship box", "One address for the ship".
- `taffrail/run.py` — `taffrail` entry point: refuses a non-loopback `--host` without `TRACKER_INGEST_TOKEN` (or with the examples' placeholder `change-me`), sets `COLLECT=1` for `--collect`, configures root logging (uvicorn only configures its own loggers), and runs uvicorn on `live:app` in-process.
- `scripts/simulate_nmea_source.py` — fake 1 Hz GPS (GGA + RMC with SOG/COG and date, `--speed-kn`/`--course-deg`) served over TCP, sent as UDP datagrams with `--udp`, or written to a serial port with `--serial` (e.g. a USB-serial adapter wired to a Pico for bench tests).
- `scripts/deploy_pico.py` — installs the Pico firmware onto a mounted `CIRCUITPY` drive: runs circup (dev dependency) on `firmware/pico_nmea_tracker/requirements.txt`, copies the firmware files in its `FILES` list (`code.py` last), and creates `settings.toml` from the example only if missing. `tests/test_pico.py` checks that `FILES` and `requirements.txt` cover everything the firmware imports, so update them when adding a firmware module or library.
- `firmware/pico_nmea_tracker/` — CircuitPython firmware for a Raspberry Pi Pico W as a hardware alternative to `collector.py`: reads NMEA over UART and POSTs to the ingest endpoint; unsent fixes wait in a bounded RAM buffer (no on-board storage). It is a separate runtime (MicroPython/CircuitPython, not CPython) and cannot import from `taffrail/` — `firmware/pico_nmea_tracker/nmea_min.py` is a deliberately independent, dependency-free reimplementation of `nmea.py`'s parsing, kept schema-compatible with `PositionIn` by hand. It never touches Postgres directly; it authenticates to the ingest endpoint with `TRACKER_INGEST_TOKEN` exactly like the desktop collector, so DB credentials never live on the field device. Logic lives in pure-Python modules (`nmea_min.py`; `fixes.py` for the per-line pipeline, GPS-time helpers, and `FixBuffer`, the RAM buffer bounded by count and `gc.mem_free()`, dropping oldest first and sending newest first; `status.py`, `Health` for the console status line and the onboard-LED blink codes, which tells no GPS data / garbled / no fix apart via `FixFilter.sentence_ok`) that must only import each other: `tests/test_pico.py` enforces this, since CPython would accept imports the board can't. `code.py` is hardware glue around `send_batch()`; its main loop polls the UART with a 0.05 s timeout so it runs at ~20 Hz for LED timing, and code that blocks longer freezes the LED (the only transport-specific function, the seam for MQTT later); `tests/test_pico_sim.py` runs it under stubbed CircuitPython modules. A flash outbox was prototyped and dropped (internal flash has no wear leveling and only held ~2 h of fixes); if on-board storage comes back, prefer an SD card. See README.md "Pico W firmware" for install/wiring steps. `hardware/pico_enclosure/` has the OpenSCAD enclosure and the input-circuit/power build notes.

### Data flow details worth knowing before touching them

- Every position row carries both `received_at` (when the collector/server saw it) and `fix_time` (parsed from the NMEA sentence's own date/time, may be null). Display code should prefer `fix_time` with `received_at` as fallback — this is exactly what `db.latest_positions()`'s `display_time` field and `live.py`'s `_compact_position` do; keep new consumers consistent with that convention rather than reading `received_at` directly.
- The collector's local DB is the source of truth on the ship: every kept fix is inserted there first, and the server only ever receives copies via the forwarder. Never make the forwarder delete or modify local rows.
