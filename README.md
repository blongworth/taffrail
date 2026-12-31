# Taffrail

Taffrail tracks a research ship. It reads NMEA position sentences from a TCP, UDP
or serial source, logs them, forwards them to a shore server over HTTPS, and shows
them on a live MapLibre map with time to go (ETA) to the next station. It runs
on a laptop, an always-on ship box (Raspberry Pi or mini PC), or a Pico W, and
has a Garmin watch app for the ETA.

## Architecture

```text
Ship network
  NMEA source (TCP 192.168.20.215:4000, UDP datagrams, or a serial GPS/AIS receiver)
        ↓
  collector: logs every fix to local SQLite first, serves the ship's own map
        ↓ HTTPS POST /positions/batch (sends unsent fixes; catches up after outages)
Shore web app on Railway (map + ingest, one service)
        ↓
Railway Postgres
```

The shore server never connects to the ship; the collector only needs
outbound HTTPS.

## Setup

```bash
uv sync
# or: python -m venv .venv && source .venv/bin/activate && pip install -e .
```

## Run it

```bash
uv run taffrail --collect     # ship: read NMEA, log locally, map at http://127.0.0.1:8090
uv run taffrail               # shore: map + ingest only
uv run taffrail --host 0.0.0.0 --port 8090   # reachable from other machines
```

`--collect` (or `COLLECT=1`) runs the NMEA collector in a background thread. It
logs every fix to the local database and, if `TRACKER_API_URL` is set, forwards
them to another instance's ingest endpoint. `taffrail-collector` runs the
collector alone, without the map.

**Ingest token.** `TRACKER_INGEST_TOKEN` is a shared secret: senders present it,
and the server checks it on `POST /positions/batch`. Listening beyond loopback
(`--host 0.0.0.0` or a LAN address) refuses to start unless it is set to
something other than the examples' `change-me`. For a quick test any value
works (`TRACKER_INGEST_TOKEN=test-token`).

**Endpoints:**

| Request | Returns |
| --- | --- |
| `GET /` | the map |
| `GET /eta`, `GET /about` | time-to-go page ("Time to go / ETA"); a short explanation for visitors |
| `GET /track` | Server-Sent Events stream of the latest fix, every `LIVE_REFRESH_SECONDS` (default 10) |
| `GET /api/positions?window_hours=6` | the recent track, for the first page load |
| `GET /api/waypoints` | current stations |
| `GET /api/eta`, `GET /api/eta/stations` | ETA ("Time to go / ETA") |
| `GET /health` | always 200 while up, with `last_fix_received_at` and `last_fix_age_seconds` so a monitor can alert when data stops |
| `POST /positions/batch` | ingest, gated by `TRACKER_INGEST_TOKEN` |

**The map** shows an Esri Ocean bathymetric basemap, seamarks, a 1° graticule,
the ship's track and live position, and the current stations with a line to
the nearest one. Set `TRACKER_TITLE` (the browser tab name, e.g. the ship) and
`MAP_CENTER`/`MAP_ZOOM` (where the map opens before the first fix, as
`lon,lat`; world view if unset). The graticule is drawn around `MAP_CENTER`.

### Stations

`STATIONS_URL` points at a CSV station list. For NES-LTER cruises:

```bash
STATIONS_URL=https://nes-lter-api.whoi.edu/api/stations/file.csv
```

Each successful fetch is saved to `STATIONS_CACHE_PATH` and used when the URL
is unreachable (at sea). With no URL, the map shows the saved copy if there is
one (delete it for no stations), and ETA works only to a point you pick.

Any CSV with these columns works, served from anywhere the app can reach:

| Column | |
|---|---|
| `station` | short id, used by `?station=` and `ETA_DEFAULT_TARGET` (required) |
| `decimalLatitude`, `decimalLongitude` | decimal degrees (required) |
| `stationfullname` | display name (default: `station`) |
| `depth_m` | water depth |
| `endDate` | `current`, or a date for a retired station, which is skipped (default: `current`) |

## Averaging

GPS receivers send a fix every second. The collector and the Pico average them
into windows of `AVERAGE_SECONDS` (default 10 on the collector, 60 on the
Pico), aligned to the UTC clock (12:00:00–12:00:59, 12:01:00–…), and keep one
row per window:

- `fix_time` is the window midpoint (12:00:30). `received_at` is when the
  window closed: at the first fix of the next window, or when the window's end
  passes if the GPS goes quiet or loses its fix (within about 1 s for TCP and
  the Pico, `NMEA_SERIAL_TIMEOUT` for serial).
- Position, altitude and speed (SOG) are means. Course is the direction of the
  mean velocity vector, so 359° and 1° average to 0°.
- Fix quality and satellite count are the worst seen in the window.
- `sentence_type` is `AVG`, and `raw` summarizes the window instead of holding
  a sentence, e.g. `AVG 60s n=58 2026-11-15T12:00:00Z/2026-11-15T12:01:00Z`;
  `n` is the sample count, lower for a partial window.
- A GGA/RMC pair for the same second counts once. A window with no valid fixes
  produces no row.

`AVERAGE_SECONDS=0` stores every fix as received. The code is
`taffrail/averaging.py`; the Pico runs the same file.

The map marks the feed stale when the newest fix is older than
`STALE_AFTER_SECONDS` (default 180, three Pico windows), and draws the track
dashed across any longer gap between fixes. Raise it for longer windows.

## Run without Railway

Everything runs on laptops with SQLite; Railway is just "the shore laptop in
the cloud".

**One laptop, fake GPS.** The simulator sends GGA + RMC every second at 10 kn,
045° (`--speed-kn`, `--course-deg`):

```bash
uv run python scripts/simulate_nmea_source.py --port 4000                       # terminal 1
NMEA_SOURCE=tcp NMEA_HOST=127.0.0.1 NMEA_PORT=4000 uv run taffrail --collect     # terminal 2
open http://127.0.0.1:8090
```

**One laptop, fake GPS over UDP** (`--udp` sends datagrams to `--host`, which
can also be a broadcast or multicast address):

```bash
uv run python scripts/simulate_nmea_source.py --udp --host 127.0.0.1 --port 10110   # terminal 1
NMEA_SOURCE=udp NMEA_PORT=10110 uv run taffrail --collect                           # terminal 2
```

**One laptop, USB GPS:**

```bash
NMEA_SOURCE=serial NMEA_SERIAL_PORT=/dev/tty.usbserial-XXXX NMEA_SERIAL_BAUD=9600 \
  uv run taffrail --collect
```

Many modern GPS modules default to 9600 baud; marine NMEA 0183 is usually 4800.

**Ship and shore on two laptops** (same LAN or WiFi). Run the simulator on the
ship laptop as above, then:

```bash
# shore laptop (find its address with `ipconfig getifaddr en0` on macOS)
TRACKER_INGEST_TOKEN=test-token uv run taffrail --host 0.0.0.0

# ship laptop
NMEA_SOURCE=tcp NMEA_HOST=127.0.0.1 NMEA_PORT=4000 \
  TRACKER_API_URL=http://<shore-ip>:8090 TRACKER_INGEST_TOKEN=test-token \
  uv run taffrail --collect
```

macOS may ask the shore laptop to allow incoming connections. Each laptop has
its own map; the ship's works with no network at all. Stop the shore instance
for a while and restart it: the ship keeps logging and catches the shore up.
To run both on one laptop, give them different `DATABASE_PATH`s and ports.

### Getting the log off the ship

The SQLite database runs in WAL mode, so recent rows may be in
`positions.sqlite3-wal`, not the main file. Copy it with SQLite's online
backup, which is safe while the collector runs:

```bash
sqlite3 data/positions.sqlite3 ".backup 'cruise-2026-11.sqlite3'"
# without the sqlite3 CLI:
uv run python -c "import sqlite3; sqlite3.connect('data/positions.sqlite3').backup(sqlite3.connect('cruise-2026-11.sqlite3'))"
# as CSV:
sqlite3 -header -csv data/positions.sqlite3 \
  "select fix_time, latitude, longitude, speed_knots, course_deg, raw from positions order by fix_time" > track.csv
```

## Ship-network collector

On a machine that can reach the NMEA source, set the source and the shore
server, then run `uv run taffrail --collect`:

```bash
# TCP source: connect to the ship's NMEA server
export NMEA_SOURCE=tcp NMEA_HOST=192.168.20.215 NMEA_PORT=4000
# or UDP: listen for datagrams (unicast or broadcast) on NMEA_PORT, all interfaces
export NMEA_SOURCE=udp NMEA_PORT=10110
export NMEA_MULTICAST_GROUP=239.192.0.1      # only if the ship sends multicast
# or serial
export NMEA_SOURCE=serial NMEA_SERIAL_PORT=/dev/ttyUSB0 NMEA_SERIAL_BAUD=4800   # macOS: /dev/tty.usbserial-XXXX; some devices use 38400

export TRACKER_API_URL=https://your-web-service.up.railway.app
export TRACKER_INGEST_TOKEN=<token>     # the same value as on the shore server
uv run taffrail --collect
```

The ship's map at http://127.0.0.1:8090 keeps working with no internet.

Ask ship IT which the network uses. Many ships broadcast NMEA over UDP; 10110
is the standard NMEA-over-IP port, but ships use others. The UDP listener
shares the port with other programs on the same machine. With several network
interfaces, multicast is joined on the system's default one.

## Ship box (Raspberry Pi / NUC)

An always-on replacement for the ship laptop: one systemd service runs the
collector, the local SQLite database and the map, and forwards to the shore
server. The files are in `deploy/sbc/`. `deploy/sbc/UBUNTU.md` goes step by step
from a blank mini PC.

**Hardware and OS.** A Raspberry Pi 4/5 (2 GB+) or any small x86 box, running
64-bit Raspberry Pi OS Lite, Debian 12+ or Ubuntu Server 24.04+ (system
`python3` 3.11 or newer). Prefer an SSD (USB or NVMe) over an SD card;
otherwise use a high-endurance card. Cap the journal in
`/etc/systemd/journald.conf` (e.g. `SystemMaxUse=200M`).

**Clock.** `received_at`, the averaging windows and duplicate detection use the
system clock. A Pi 4 has no real-time clock (a Pi 5 has one, but it needs its
battery). Point chrony or timesyncd at the ship's NTP server if it has one;
otherwise fit an RTC. After a cold boot with no internet, check `timedatectl`
before trusting `received_at`. Fix times parsed from NMEA are unaffected.

**Install** (re-run to update):

```bash
git clone https://github.com/blongworth/taffrail.git /tmp/taffrail
sudo /tmp/taffrail/deploy/sbc/install.sh            # REF=<branch|tag> to pin
sudoedit /etc/taffrail.env                          # NMEA source, TRACKER_API_URL, token
sudo systemctl restart taffrail
```

`install.sh` creates a `taffrail` system user (in `dialout` for serial GPS),
puts the code and venv in `/opt/taffrail` (built with the system `python3`; uv
is in `/opt/uv`), keeps data in `/var/lib/taffrail`, and
installs `taffrail.service` and a daily backup timer. It never overwrites an
existing `/etc/taffrail.env`. Set a real `TRACKER_INGEST_TOKEN` there: the
service listens on the LAN and won't start with `change-me`.

The service runs as `taffrail`, which can write only `/var/lib/taffrail`. Root
owns the code, uv and certificate copies, because root runs scripts from there:
don't `chown` them to `taffrail`. A box installed before this was so must be
updated once from a fresh clone (the commands above), not with
`/opt/taffrail/deploy/sbc/install.sh`. That run replaces `/opt/taffrail`, keeps the
old copy as `/opt/taffrail.old-<time>`, and moves the certificate copies.

For a USB-serial GPS, give it a stable name with
`deploy/sbc/99-taffrail-gps.rules` (instructions inside) and set
`NMEA_SERIAL_PORT=/dev/taffrail-gps`.

**Operate:**

```bash
systemctl status taffrail
journalctl -u taffrail -f
curl http://localhost:8090/health
```

The map is at `http://<hostname>.local:8090` (or the box's IP) on the ship LAN.
The box gets its address from the network, so it can change after a reboot; a
DHCP reservation keeps it fixed.

**Backups.** `taffrail-backup.timer` makes a WAL-safe copy daily in
`/var/lib/taffrail/backups/` and keeps the newest 30 (`systemctl start
taffrail-backup` for one now). To also copy to a USB stick, set
`BACKUP_USB_DIR` in the env file and uncomment its `ReadWritePaths` line in the
backup unit. Copy a backup off with `scp`, or see "Getting the log off the
ship".

**Offline.** Once the box has fetched the station list, ETA keeps working at
sea (see "Stations"). For the map, add an offline basemap.

### Offline basemap

The online basemaps (Esri, OSM, seamarks) need internet. With a
[Protomaps](https://docs.protomaps.com/) extract at
`$BASEMAP_DIR/basemap.pmtiles`, the map offers "Local (offline)" and defaults
to it; fonts and sprites are vendored in `taffrail/static/vendor/`. Make the
extract on a machine with internet, with the
[pmtiles CLI](https://github.com/protomaps/go-pmtiles) or its Docker image,
from a daily build listed at https://maps.protomaps.com/builds/:

```bash
mkdir -p data/tiles
docker run --rm -v "$PWD/data/tiles:/out" protomaps/go-pmtiles \
  extract https://build.protomaps.com/20261122.pmtiles /out/basemap.pmtiles \
  --bbox=-76,36,-65,45 --maxzoom=13
scp data/tiles/basemap.pmtiles <box>:/var/lib/taffrail/tiles/   # then chown taffrail:
```

That box covers the NES-LTER region with margin (336 MB at zoom 13, 157 MB at
`--maxzoom=12`); widen it for other cruises. Tile data © OpenStreetMap
contributors (ODbL).

It is a land and coastline map for situational awareness, not a nautical
chart: no depths, aids to navigation or hazards. Navigate with the ship's
charts.

### HTTPS on the ship box

The watch app needs HTTPS ("Garmin watch app"); browsers work either way. The
box serves plain HTTP until this is set up.

**The idea.** A certificate belongs to a name, not an address. Each box gets
one permanent name (`box1.tracker.example.org`) and keeps its certificate from
ship to ship; only the name's DNS record changes with each ship's LAN address.
Phones keep one Server URL, `https://box1.tracker.example.org:8090`, on every
ship.

**Certificate.** It comes through WHOI and must be on the box in
`/etc/letsencrypt/live/<TLS_HOSTNAME>/` (`fullchain.pem`, `privkey.pem`).
`setup_tls.sh` doesn't request one.

**Set up** (once per box, after `install.sh` and once the certificate is in
place):

```bash
sudoedit /etc/taffrail.env      # TLS_HOSTNAME (+ CLOUDFLARE_API_TOKEN, see DNS)
sudo /opt/taffrail/deploy/sbc/setup_tls.sh
curl https://box1.tracker.example.org:8090/health
```

`setup_tls.sh` copies the certificate to `/etc/taffrail/tls/`, where the
`taffrail` user can read it (certbot's copy is root-only), links
`tls_deploy_hook.sh` into `/etc/letsencrypt/renewal-hooks/deploy/`, and adds
`SSL_CERTFILE`/`SSL_KEYFILE` to the env file. The map is then HTTPS only on
`LIVE_PORT`. Re-running it is safe.

**Renewal.** When certbot renews the certificate, the deploy hook copies the
new one, restarts the tracker and reloads nginx ("One address for the ship").
A certificate copied in by hand instead needs `setup_tls.sh` re-run. Renewal
needs internet, so check the expiry before sailing (`sudo certbot
certificates`, or `openssl x509 -enddate -noout -in
/etc/taffrail/tls/fullchain.pem`); if the cruise is longer than the days
left, renew in port.

**DNS: the name must point at the box on each ship.**
- *Name's zone on Cloudflare:* set `CLOUDFLARE_API_TOKEN` (limited to that
  zone, *Zone: Read* and *DNS: Edit*), and `setup_tls.sh` enables
  `taffrail-dns.timer`. It publishes the box's current LAN address as the
  name's A record at boot and every 15 min (`journalctl -u taffrail-dns`; set
  `DNS_LAN_IP` if it picks the wrong address).
- *Otherwise* (e.g. WHOI DNS), whoever runs that DNS, or ship IT locally, has
  to point the name at the box on each ship.

**At sea, the phone must resolve the name.**
- *Ship with internet:* public DNS answers. Some routers drop public answers
  that point at private addresses (DNS rebinding protection); ask ship IT to
  allow the name.
- *Ship without internet:* nothing public answers. Ask ship IT for a local DNS
  record (name → the box's address), or run a DNS server on the box and set
  it as the phone's WiFi DNS (not set up here).

### One address for the ship

When the box also runs [aibol](https://github.com/blongworth/aibol) (the cruise
schedule predictor), `setup_proxy.sh` puts both behind nginx on port 80:

| URL | serves |
|---|---|
| `http://<box>/` | a landing page linking the two |
| `http://<box>/taffrail/` | the map (`/taffrail/eta` for time to go, `/taffrail/about` for a short explanation) |
| `http://<box>/aibol/` | the schedule (`/aibol/#display` for a wall screen) |

```bash
sudo /opt/taffrail/deploy/sbc/setup_proxy.sh
```

Run it after both installs, and again after `setup_tls.sh` or a port change. It
reads `LIVE_PORT`, `SSL_CERTFILE` and `TLS_HOSTNAME` from `/etc/taffrail.env`,
and aibol's `port` from the active cruise's settings (`AIBOL_CRUISE` in
`/etc/default/aibol`; 8080 if unset), so keep aibol's port the same from cruise
to cruise. It replaces nginx's default site and opens port 80 if `ufw` is
active. Each app still answers on its own port, and the watch app keeps using
taffrail's port directly; the pages use relative URLs, so they work both ways.

**HTTPS.** Once the box has its certificate, the same routes are also served on
`https://<TLS_HOSTNAME>/` (port 443, opened in `ufw` if active), so aibol gets
HTTPS with no change of its own. `http://<TLS_HOSTNAME>/` redirects there; any
other `http://` address (the IP, `<box>.local`) keeps working without a
redirect, for ships where the name doesn't resolve. nginx reads the
certificate straight from `/etc/letsencrypt/live/<TLS_HOSTNAME>/`, and the
deploy hook reloads it after each renewal. Until the certificate is there,
`setup_proxy.sh` serves HTTP only; re-run it once the files arrive.

## Time to go / ETA

The app computes distance, time to go (TTG) and ETA from the latest fix to a
target:
- a station ("Stations");
- a point you pick on the map;
- **auto:** the nearest station within ±30° of the ship's course and more than
  0.5 nm away (so the station you're on is skipped).

Speed is the mean SOG over the last minute (`ETA_SOG_MINUTES`) unless you give
a planned speed. There's no TTG while the ship is stopped (under 0.5 kn). ETA
counts from the fix time, so clients count TTG down between updates.

Where to see it:
- **Map:** pick a target in the HUD's **Target** dropdown, click a station dot,
  or right-click / long-press the map for a point. The HUD shows Dist, TTG and
  ETA, and the line goes to the target.
- **`/eta` page:** the target in large type, then every station by distance
  with its TTG and ETA. Tap a row to target it.
- **Watch:** "Garmin watch app".

Each browser keeps its own target and planned speed (in `localStorage`),
shared by the map and `/eta`.

**API:**

| Request | Returns |
| --- | --- |
| `GET /api/eta?station=L5` | ETA to a station (404 if unknown; 503 if the station list can't be loaded) |
| `GET /api/eta?lat=41.1&lon=-70.9&name=Buoy` | ETA to a point |
| `GET /api/eta` | ETA to `ETA_DEFAULT_TARGET` (default `auto`) |
| `...&speed_kn=10` | a planned speed instead of mean SOG |
| `GET /api/eta/stations` | `{"stations": [...], "speed_kn", "fix_epoch"}`: every station, nearest first, each with its `vmg_kn` |

Every `/api/eta` response has the same keys, null when unknown:
- `target`, and `reason` when there's none (e.g. `no station ahead`);
- `distance_nm`, `bearing_deg`, `ttg_s`;
- `eta` (ISO) and `eta_epoch`;
- `vmg_kn`: speed made good toward the target (SOG × cos of the angle between
  COG and bearing; negative when moving away). Between fixes, the map, `/eta`
  and the watch shrink the distance at this speed and recompute TTG from it;
- `speed_kn` and `speed_source` (`sog_1min` or `planned`);
- `fix_time`, `fix_epoch`, `fix_age_s` and `stale`;
- `next_fix_epoch`: when the next fix should arrive (newest `received_at` plus
  the median gap between recent fixes), so clients can poll just after it.

## Pico W firmware (CircuitPython NMEA bridge)

`firmware/pico_nmea_tracker/` replaces the collector with a Raspberry Pi
**Pico W** (or Pico 2 W; it needs WiFi) wired to the NMEA source. It reads
sentences over UART and posts fixes to the ingest API with
`TRACKER_INGEST_TOKEN`, like the collector, so no database credentials live on
the device.

### Hardware

Wire the NMEA source's TX to the Pico's UART0 RX, and connect the grounds:

| NMEA source | Pico W |
| --- | --- |
| TX (NMEA out) | GP1 (UART0 RX) |
| GND | GND |

Most NMEA GPS/AIS talkers run at 4800 baud (some AIS units at 38400) and idle
high, which suits the Pico's 3.3 V input. A source with RS-232 levels instead
of TTL needs a level shifter.

For a field build (3D-printed enclosure, USB wall power, opto-isolated DB9 GPS
input), see [`hardware/pico_enclosure/`](hardware/pico_enclosure/README.md).

### Install

1. Flash the latest [CircuitPython UF2 for the Pico W](https://circuitpython.org/board/raspberry_pi_pico_w/):
   hold BOOTSEL while plugging the Pico in, then drag the UF2 onto the
   `RPI-RP2` drive. It reboots as a `CIRCUITPY` drive.
2. With `CIRCUITPY` mounted, run:

   ```bash
   uv run python scripts/deploy_pico.py      # or --path /Volumes/CIRCUITPY
   ```

   It installs the libraries in `firmware/pico_nmea_tracker/requirements.txt`
   into `CIRCUITPY/lib/` with [circup](https://github.com/adafruit/circup) (a
   dev dependency), matching the board's CircuitPython version. Then it copies
   `nmea_min.py`, `fixes.py`, `taffrail/averaging.py` and `code.py` (last,
   because CircuitPython restarts on every write), skipping unchanged files.
   Re-run it after any firmware change; `--skip-libs` copies only the firmware
   and works offline.
3. The first deploy creates `CIRCUITPY/settings.toml` from
   `settings.toml.example`. Fill in your WiFi credentials, `TRACKER_API_URL`
   and `TRACKER_INGEST_TOKEN`. Later deploys never overwrite it; it's
   gitignored, so never commit a filled-in copy.

   Without the script: copy `adafruit_requests.mpy`,
   `adafruit_connection_manager.mpy` and `adafruit_ntp.mpy` from the matching
   [Adafruit CircuitPython Bundle](https://circuitpython.org/libraries) into
   `CIRCUITPY/lib/`, the four firmware files to the root of `CIRCUITPY`, and
   the example settings to `CIRCUITPY/settings.toml`.

### Use

The Pico runs `code.py` on boot. Open a serial console (e.g.
`screen /dev/tty.usbmodemXXXX 115200`, or Mu's serial pane) to watch it
connect, set its clock and log each fix.

- **Clock:** set from NTP if reachable, otherwise from the GPS (first valid
  RMC), and re-set from GPS hourly. Nothing is logged until the clock is set,
  so `received_at` is never a bogus 2000-01-01.
- **Averaging:** windows of `AVERAGE_SECONDS` (default 60), as on the
  collector ("Averaging").
- **Sending:** batches of `BATCH_SIZE` to `/positions/batch`. Failed sends back
  off up to 60 s; WiFi reconnects in the background every 30 s; logging
  continues throughout.
- **Outages:** unsent fixes wait in RAM, up to `MAX_BUFFER` (default 500,
  about 8 hours of 1-minute averages), or fewer if free memory drops below
  `MIN_FREE_BYTES`. When full, the oldest are dropped. When the link returns,
  the newest are sent first so the map catches up, then the backlog. There's no
  on-board storage: a reboot or power loss drops what's in RAM. For longer
  outages, use the collector, which logs every fix to SQLite.
- **Watchdog:** if the main loop hangs for `WATCHDOG_SECONDS` (default 8; 0
  disables), the board reboots. Any other unexpected error reboots it after
  5 s.

#### Status line

Every `STATUS_SECONDS` (default 60; 0 disables) the console prints a summary
of the interval:

```
Status: gps=ok lines=120 fixes=120 | wifi=up send=ok queued=0 | clock=gps | mem=81234
Status: gps=no_fix lines=118 fixes=0 bytes=8512 last=$GPRMC,120000.00,V,,,,,,,151126,,,N*4E | wifi=up send=- queued=0 | clock=ntp | mem=80112
```

`gps=` covers the last 10 s of input; when it isn't `ok`, the line adds the
bytes received and the GPS's last line.

| `gps=` | Meaning | Check |
| --- | --- | --- |
| `ok` | Position fixes arriving | |
| `no_fix` | Valid NMEA, but no fix (RMC status `V`, GGA quality 0) | Antenna sky view; give a cold GPS a few minutes |
| `garbled` | Bytes arriving, but no valid NMEA | `NMEA_SERIAL_BAUD`; inverted signal (RS-232 straight into GP1) |
| `no_data` | Nothing on GP1 | GPS TX → GP1, common ground, GPS power |

`send=` is `ok`, `-` (nothing sent yet), or `failing (<reason>)`, meaning the
last send failed and fixes are queuing (see `queued=`). The reason is `WiFi
down`, a network error, or an HTTP status; `HTTP 401` or `403` means the token
doesn't match the server's. `clock=` is `ntp`, `gps` or `unset` (nothing is
logged until it's set).

#### LED

The onboard LED (visible with the lid off) shows the most severe problem:

| LED | Meaning |
| --- | --- |
| Solid on | Booting: connecting to WiFi / NTP |
| 1 short blink every 3 s | All OK |
| 2 blinks every 3 s | Network: WiFi down or sends failing (fixes queue in RAM) |
| 3 blinks every 3 s | GPS talking but no usable fix (no fix, or no date yet to set the clock) |
| 4 blinks every 3 s | No GPS data, or garbled (wiring or baud rate) |
| Fast flicker | Fatal error; rebooting in 5 s |
| Stuck on or off | Blocked in a network call (up to ~5 s) or hung; the watchdog reboots it |

### Bench test on hardware

1. On a laptop on the same WiFi: `TRACKER_INGEST_TOKEN=test-token uv run
   taffrail --host 0.0.0.0` ("Run without Railway").
2. In `settings.toml`: `TRACKER_API_URL = "http://<laptop-ip>:8090"` (plain
   HTTP is fine on a LAN), the same token, `AVERAGE_SECONDS = "10"` for quick
   feedback, `NMEA_SERIAL_BAUD` to match the GPS, and `WATCHDOG_SECONDS = "0"`
   while working in the REPL (set it back to 8 afterwards).
3. GPS source: a GPS module (TX → GP1, GND → GND, powered per its docs), or the
   simulator through a 3.3 V USB-serial adapter (adapter TX → GP1, GND → GND):
   `uv run python scripts/simulate_nmea_source.py --serial /dev/tty.usbserial-XXXX --baud 4800`.
4. Watch the console (`screen /dev/tty.usbmodemXXXX 115200`): expect
   `Clock set from GPS` (or NTP), a `Fix:` line per window, and the fix on the
   laptop's map within a few seconds.

Then break things on purpose:

| Do this | Expect |
| --- | --- |
| Stop the laptop server ~5 min, restart | `Send failed` with growing gaps (≤ 60 s); after restart the newest fixes arrive first, then the backlog; no gaps or duplicates in the laptop DB |
| Turn off the WiFi access point ~5 min | `WiFi unavailable` about every 30–60 s, fixes keep queuing, no reboot; everything arrives after WiFi returns |
| Keep WiFi up but cut its internet (unplug the router's WAN, or use an isolated AP), with `WATCHDOG_SECONDS = "8"`; also boot the board this way | `Send failed` with a network error, fixes keep queuing, **no watchdog reboots** (a reboot would lose the queue). If it reboots, DNS or TLS is blocking longer than the watchdog allows |
| Stop the laptop server 30+ min, restart | Sends resume without a reboot (if they fail until a reboot, the HTTP session isn't recovering) |
| Wrong `TRACKER_INGEST_TOKEN` | `Send failed: HTTP 401 (check TRACKER_INGEST_TOKEN)`, `send=failing (HTTP 401 ...)`, 2 LED blinks |
| Shield the GPS antenna / unplug the GPS mid-window | No new `Fix:` lines; the partial window is still sent at the window's end with a lower `n` |
| Boot with no NTP and the GPS indoors | Nothing logged until the first valid RMC sets the clock |
| `WATCHDOG_SECONDS = "8"`, then add `time.sleep(20)` inside the main loop | Board reboots after ~8 s (remove the sleep afterwards) |
| After a long outage, in the REPL: `import gc; gc.collect(); gc.mem_free()` | Comfortably above `MIN_FREE_BYTES`; otherwise lower `MAX_BUFFER` |

### Testing

The firmware's logic (`nmea_min.py`, `fixes.py`) is plain Python, unit-tested
on a laptop (`tests/test_pico.py`). `tests/test_pico_sim.py` runs the real
`code.py` against simulated hardware (UART, WiFi, server, clock and memory),
covering server and WiFi outages, the RAM limits, the GPS clock and NTP. It
can't prove CircuitPython behaves like the stubs, so smoke-test a real board
before deploying.

## Garmin watch app (Connect IQ, Forerunner 165)

`garmin/taffrail_eta/` is a Connect IQ widget with a glance. It shows the
target, TTG, ETA (local time), distance and fix age. Between fixes it
re-estimates every second from the last fix's VMG, so off course it counts
down slower than the clock, and heading away it counts up. Press SELECT to pick
**Auto (ahead)** or a station (nearest first); the choice is kept on the watch.

### How it connects

The watch has no internet of its own: its requests go over Bluetooth to Garmin
Connect on the paired phone, which fetches `/api/eta`. So the phone must be in
Bluetooth range and able to reach the server, and the server must use
**HTTPS**:
- Railway provides HTTPS.
- A plain-HTTP server doesn't work. On iOS the watch shows "Needs https://";
  on Android (tested Dec 2026) it shows **"Server timeout"**, even when the
  phone's browser loads the same `http://` URL. Set up the ship box for HTTPS
  ("HTTPS on the ship box") and use `https://<TLS_HOSTNAME>:8090` as the
  Server URL.

To confirm HTTPS is the fix before getting a certificate, give the box a
temporary public HTTPS address with a Cloudflare quick tunnel (no account; the
box needs internet). Install `cloudflared` on the box and run:

```bash
cloudflared tunnel --url http://localhost:8090
```

Use the printed `https://<random>.trycloudflare.com` as the Server URL. While
it runs, the map and ETA are public to anyone with that address (ingest still
needs the token); stop it with Ctrl-C.

**When it fetches.** The glance never fetches: it shows the widget's last
data, counted down, dimmed once the fix is over 5 min old. While the widget is
open, it fetches about 8 s after each new fix should reach the server
(`next_fix_epoch`): every 10 s with the collector's default averaging, every
60 s with the Pico's. It fetches at most every 10 s and at least every 2 min,
retries every 10 s for a minute when a fix is late, then every 60 s while the
source is quiet, and never overlaps requests.

### Build and test

You need the Connect IQ SDK and the `fr165` device files, from Garmin's SDK
Manager (Garmin account required):

```bash
cd garmin/taffrail_eta
make key        # once: developer key in garmin/ (gitignored; back it up)
make test       # Monkey C unit tests in the simulator
make sim        # run in the simulator against http://localhost:8090
make package    # bin/taffrail_eta.iq for the Connect IQ Store
```

`make sim SERVER=http://localhost:8091` points the debug build at another
port. If the simulator shows "Needs https://", turn off **Settings → Use
Device HTTPS Requirements** to allow a plain-HTTP local server.

The unit tests in `source/test/` parse `resources/jsonData/eta_sample.json`,
and `tests/test_server.py` checks the real `/api/eta` output has the same keys
and types, so a format change breaks a test on one side or the other.

### Install on the watch

Garmin Connect only offers settings, including **Server URL**, for apps
installed from the Connect IQ Store, so install it as a private beta app:

1. `make package`.
2. At https://apps.garmin.com/en-US/developer/dashboard, choose **Upload an
   App**, pick `bin/taffrail_eta.iq` and tick **Beta App** (visible only to
   your account, no review). Store images are in `store/`: `store_icon.png`
   (500×500, drawn by `store_icon.py` from the launcher icon) and simulator
   screenshots with and without the watch frame. For a new version, upload a
   new `.iq` to the same app, signed with the same developer key.
3. Install it from the Connect IQ Store app on the phone, signed in to the same
   Garmin account.
4. In Garmin Connect: the device → **Activities & Apps** → **Taffrail ETA** →
   **Settings**. Set **Server URL** (e.g. `https://<TLS_HOSTNAME>:8090` or
   `https://your-app.up.railway.app`) and, optionally, a planned speed.

`make release` builds `bin/taffrail_eta_release.prg` for copying to the watch's
`GARMIN/APPS` folder over USB (Garmin Express, or OpenMTP on macOS), but a
sideloaded app can't be given a Server URL.

## Tests and local Postgres

```bash
uv run pytest                                   # SQLite; Postgres variants are skipped
docker compose up -d --wait postgres            # throwaway local Postgres (compose.yaml)
TEST_DATABASE_URL=postgresql://taffrail:taffrail@127.0.0.1:5432/taffrail_test uv run pytest
uv run ruff check . && uv run ruff format --check .   # lint and format check
```

Tests drop all tables in `TEST_DATABASE_URL`, so it must be a localhost
database with `test` in its name. GitHub Actions (`.github/workflows/ci.yml`)
runs ruff and the full test suite, SQLite and Postgres, on every push and pull
request.

To run the app against Postgres the way Railway does:
`DATABASE_URL=postgresql://taffrail:taffrail@127.0.0.1:5432/taffrail uv run taffrail`.

## Railway deployment

Railway runs one service, the `Procfile`'s `web` line (map + ingest).

1. Create a Railway Postgres database in the project.
2. Add a service deployed from this repo (start command: the `Procfile` `web`
   line).
3. Set `DATABASE_URL` on the service to the Postgres database (a Railway
   reference variable works). Without it the app uses SQLite on Railway's
   ephemeral disk, and data is lost on redeploy.
4. Set `TRACKER_INGEST_TOKEN`, and the same value on the ship's collector. The
   service won't start without it.
5. Run the collector on the ship, not on Railway (Railway can't reach the
   ship's private LAN), with `TRACKER_API_URL` set to the service's public URL.

## Environment variables

The database is SQLite at `DATABASE_PATH` unless `DATABASE_URL` is set (Railway
sets it when Postgres is attached).

```bash
# NMEA source
NMEA_SOURCE=tcp                # tcp, udp or serial
NMEA_HOST=192.168.20.215       # required for tcp (no default)
NMEA_PORT=4000                 # tcp: the server's port; udp: the port to listen on
NMEA_MULTICAST_GROUP=          # udp only: multicast group to join; unset for unicast/broadcast
NMEA_SERIAL_PORT=/dev/ttyUSB0
NMEA_SERIAL_BAUD=4800
NMEA_SERIAL_TIMEOUT=5
AVERAGE_SECONDS=10             # 0 = store every fix
COLLECT=1                      # same as --collect

# Storage and forwarding
DATABASE_PATH=data/positions.sqlite3
DATABASE_URL=postgresql+psycopg://user:password@host:5432/dbname
TRACKER_API_URL=https://your-web-service.up.railway.app
TRACKER_INGEST_TOKEN=<token>   # required when listening beyond loopback; not change-me

# Web app
LIVE_HOST=127.0.0.1
LIVE_PORT=8090
LIVE_REFRESH_SECONDS=10
STALE_AFTER_SECONDS=180        # map marks the feed stale past this fix age
TRACKER_TITLE=Taffrail         # browser tab name (e.g. the ship)
MAP_CENTER=-70.65,41.55        # lon,lat before the first fix; unset: world view
MAP_ZOOM=8                     # zoom for MAP_CENTER (unset: 2)
BASEMAP_DIR=data/tiles         # holds basemap.pmtiles for the offline basemap
SSL_CERTFILE=                  # with SSL_KEYFILE: serve HTTPS on LIVE_PORT
SSL_KEYFILE=
LOG_LEVEL=INFO

# Stations and ETA
STATIONS_URL=                  # CSV station list ("Stations"); unset: the saved copy, if any
STATIONS_CACHE_PATH=data/stations.json   # last fetched station list (offline fallback)
ETA_DEFAULT_TARGET=auto        # /api/eta target when none is given: auto or a station id
ETA_PLANNED_SPEED_KN=          # unset: mean SOG; set to use a planned speed by default
ETA_SOG_MINUTES=1              # window for the mean SOG
```
