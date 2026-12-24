from __future__ import annotations

import ipaddress
import logging
import os
import socket
import threading
import time
from datetime import UTC, datetime
from typing import Any

import requests
import serial
from dotenv import load_dotenv

load_dotenv()

from .averaging import Averager
from .db import get_forward_cursor, insert_position, mark_forwarded, unsent_positions
from .nmea import parse_line

LOG = logging.getLogger(__name__)

DEFAULT_PORT = 4000
DEFAULT_SERIAL_BAUD = 4800
# Average fixes into UTC-aligned windows of this many seconds (see averaging.py).
# 0 stores every fix as received, including both halves of a GGA/RMC pair.
AVERAGE_SECONDS = int(os.getenv("AVERAGE_SECONDS", "10"))
# TCP/UDP read timeout: how often the read loop wakes to close a due averaging
# window when no data (or no valid fix) is arriving.
SOURCE_POLL_SECONDS = 1.0
BATCH_SIZE = 50
IDLE_SECONDS = 1.0
MAX_BACKOFF_SECONDS = 60.0
# Repeat the 'source unavailable' warning every N failed attempts (~5 min at 5 s).
SOURCE_WARNING_EVERY = 60

LATEST_NAV: dict[str, Any] = {}
_forwarder_thread: threading.Thread | None = None
_averager: Averager | None = None
_source_failures = 0


class ForwardError(Exception):
    """The ingest API answered, but did not accept the batch."""


def source_config(
    host: str | None = None, port: int | None = None
) -> tuple[str, str | None, int | None]:
    """(source, host, port) from NMEA_* settings; ValueError if they are unusable.

    Config errors fail once, loudly, instead of retrying forever. `live.py` calls
    this before starting the collector thread, so a bad config stops the app
    instead of leaving it serving a map that never updates.
    """
    source = os.getenv(
        "NMEA_SOURCE", "serial" if os.getenv("NMEA_SERIAL_PORT") else "tcp"
    ).lower()
    if source == "tcp":
        host = host or os.getenv("NMEA_HOST")
        if not host:
            raise ValueError(
                "NMEA_SOURCE=tcp requires NMEA_HOST (the ship's NMEA server address)"
            )
        port = port or int(os.getenv("NMEA_PORT", str(DEFAULT_PORT)))
        return source, host, port
    if source == "udp":
        # host is the multicast group to join; None listens for unicast/broadcast.
        host = host or os.getenv("NMEA_MULTICAST_GROUP") or None
        if host and not _is_multicast(host):
            raise ValueError(
                f"NMEA_MULTICAST_GROUP must be a multicast address, not {host!r}"
            )
        port = port or int(os.getenv("NMEA_PORT", str(DEFAULT_PORT)))
        return source, host, port
    if source == "serial":
        if not os.getenv("NMEA_SERIAL_PORT"):
            raise ValueError("NMEA_SOURCE=serial requires NMEA_SERIAL_PORT")
        return source, None, None
    raise ValueError("NMEA_SOURCE must be 'tcp', 'udp' or 'serial'")


def _is_multicast(host: str) -> bool:
    try:
        return ipaddress.IPv4Address(host).is_multicast
    except ValueError:
        return False


def collect_forever(
    host: str | None = None,
    port: int | None = None,
    reconnect_seconds: float = 5.0,
) -> None:
    """Read NMEA forever, log fixes locally, and forward them if TRACKER_API_URL is set.

    Set NMEA_SOURCE=serial or NMEA_SERIAL_PORT=/dev/... to read from a serial
    device, or NMEA_SOURCE=udp to listen for datagrams on NMEA_PORT (joining
    NMEA_MULTICAST_GROUP if set). Otherwise the collector reads TCP from
    NMEA_HOST:NMEA_PORT.
    """
    source, host, port = source_config(host, port)
    api_url = os.getenv("TRACKER_API_URL")
    sink = f"local database + {api_url}" if api_url else "local database"
    if source == "tcp":
        LOG.info("Starting TCP NMEA collector for %s:%s -> %s", host, port, sink)
    elif source == "udp":
        LOG.info(
            "Starting UDP NMEA collector for %s -> %s", _udp_name(host, port), sink
        )
    else:
        LOG.info(
            "Starting serial NMEA collector for %s -> %s",
            os.environ["NMEA_SERIAL_PORT"],
            sink,
        )

    if api_url:
        _ensure_forwarder(api_url)

    global _source_failures
    _source_failures = 0
    while True:
        try:
            if source == "serial":
                _collect_serial_once()
            elif source == "udp":
                _collect_udp_once(port, host)
            else:
                _collect_tcp_once(host, port)
        except KeyboardInterrupt:
            raise
        except OSError as exc:
            # Expected at sea: source unreachable or closed, serial device unplugged.
            # One line on the first failure, then a reminder every ~5 min, not a traceback every 5 s.
            _source_failures += 1
            if _source_failures == 1 or _source_failures % SOURCE_WARNING_EVERY == 0:
                LOG.warning(
                    "NMEA source unavailable (%s); retrying every %.0fs (%d failed attempts)",
                    exc,
                    reconnect_seconds,
                    _source_failures,
                )
            else:
                LOG.debug("NMEA source still unavailable (%s)", exc)
        except Exception:
            _source_failures += 1
            LOG.exception(
                "NMEA collector error; reconnecting in %.0fs", reconnect_seconds
            )
        # Source down: still close a window whose end has passed.
        close_due_window()
        time.sleep(reconnect_seconds)


def _source_connected(description: str) -> None:
    """Log the (re)connection and reset the failure count."""
    global _source_failures
    if _source_failures:
        LOG.info(
            "Connected to %s after %d failed attempts", description, _source_failures
        )
    else:
        LOG.info("Connected to %s", description)
    _source_failures = 0


def _collect_tcp_once(host: str, port: int) -> None:
    with socket.create_connection((host, port), timeout=15) as sock:
        _source_connected(f"TCP NMEA source {host}:{port}")
        sock.settimeout(SOURCE_POLL_SECONDS)
        partial = b""
        while True:
            try:
                chunk = sock.recv(4096)
            except TimeoutError:  # quiet source: still close a due window
                close_due_window()
                continue
            if not chunk:
                break
            *lines, partial = (partial + chunk).split(b"\n")
            for line in lines:
                process_nmea_line(line.decode("ascii", errors="ignore"))
            # Data may keep flowing with no valid fix (RMC status V), so add()
            # alone would never close the window.
            close_due_window()
    # EOF: without this a source that accepts then closes would be re-dialed in a tight loop.
    raise ConnectionError("source closed the connection")


def _udp_name(group: str | None, port: int) -> str:
    return f"multicast {group}:{port}" if group else f"port {port}"


def _collect_udp_once(port: int, group: str | None = None) -> None:
    """Listen for NMEA datagrams on `port` (all interfaces), joining `group` if set.

    A datagram holds one or more whole sentences. There is no connection to
    lose: the loop runs until an OSError (e.g. the port is taken), which
    collect_forever retries.
    """
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        # Other programs on the box may listen to the same broadcast.
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if hasattr(socket, "SO_REUSEPORT"):
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        sock.bind(("", port))
        if group:
            membership = socket.inet_aton(group) + socket.inet_aton("0.0.0.0")
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, membership)
        _source_connected(f"UDP NMEA source on {_udp_name(group, port)}")
        sock.settimeout(SOURCE_POLL_SECONDS)
        while True:
            try:
                datagram = sock.recv(65535)
            except TimeoutError:  # quiet source: still close a due window
                close_due_window()
                continue
            for line in datagram.split(b"\n"):
                if line.strip():
                    process_nmea_line(line.decode("ascii", errors="ignore"))
            close_due_window()


def _collect_serial_once() -> None:
    serial_port = os.environ["NMEA_SERIAL_PORT"]
    baud = int(os.getenv("NMEA_SERIAL_BAUD", str(DEFAULT_SERIAL_BAUD)))
    timeout = float(os.getenv("NMEA_SERIAL_TIMEOUT", "5"))

    # serial.SerialException subclasses OSError, so a missing device is retried quietly.
    with serial.Serial(serial_port, baudrate=baud, timeout=timeout) as ser:
        _source_connected(f"serial NMEA source {serial_port} at {baud} baud")
        while True:
            raw = ser.readline()
            if raw:
                process_nmea_line(raw.decode("ascii", errors="ignore"))
            else:
                LOG.debug("No serial data received within %.1fs", timeout)
            # readline returns at least every `timeout` s, so a due window
            # closes even when the GPS is quiet or has no valid fix.
            close_due_window()


def process_nmea_line(line: str, now: datetime | None = None) -> dict[str, Any] | None:
    """Parse one NMEA line; returns the position stored locally, if any.

    With AVERAGE_SECONDS > 0, fixes are averaged and one row is stored per
    window, when the first fix of the next window arrives. Every stored row
    goes to the local database first; when TRACKER_API_URL is set, the
    forwarder thread sends it on from there, so nothing is lost if the link or
    the server is down.
    """
    global _averager

    now = now or datetime.now(UTC)
    nav, position = parse_line(line, received_at=now)
    if nav:
        LATEST_NAV.update({k: v for k, v in nav.items() if v is not None})
    if position is None:
        return None

    # GGA has position but no SOG/COG; VTG often arrives nearby. Carry the
    # latest navigation values forward so the dashboard can show heading.
    for key in ("speed_knots", "course_deg"):
        if position.get(key) is None and LATEST_NAV.get(key) is not None:
            position[key] = LATEST_NAV[key]

    if AVERAGE_SECONDS > 0:
        if _averager is None or _averager.window != AVERAGE_SECONDS:
            _averager = Averager(AVERAGE_SECONDS)
        averaged = _averager.add(now.timestamp(), position)
        if averaged is None:
            return None
        position = {**averaged, "received_at": now.isoformat()}

    return _store(position)


def close_due_window(now: datetime | None = None) -> dict[str, Any] | None:
    """Store the open averaging window if its end has passed; returns the row.

    The read loops call this between reads, so a window closes on time when
    the GPS goes quiet or stops producing valid fixes, instead of waiting for
    the next good fix.
    """
    if _averager is None:
        return None
    now = now or datetime.now(UTC)
    averaged = _averager.close_due(now.timestamp())
    if averaged is None:
        return None
    return _store({**averaged, "received_at": now.isoformat()})


def _store(position: dict[str, Any]) -> dict[str, Any]:
    insert_position(position)
    LOG.debug(
        "Position %.6f, %.6f from %s",
        position["latitude"],
        position["longitude"],
        position.get("sentence_type"),
    )
    return position


def _ensure_forwarder(api_url: str) -> None:
    """Start the background thread that forwards unsent fixes to the API."""
    global _forwarder_thread
    if _forwarder_thread is None or not _forwarder_thread.is_alive():
        _forwarder_thread = threading.Thread(
            target=_forward_loop, args=(api_url,), daemon=True
        )
        _forwarder_thread.start()


def _forward_loop(api_url: str) -> None:
    """Forward unsent fixes forever, backing off while the API is unreachable."""
    session = requests.Session()
    backoff = 0.0
    while True:
        try:
            sent = _forward_once(session, api_url)
        except (requests.RequestException, ForwardError) as exc:
            backoff = min(max(backoff * 2, 2.0), MAX_BACKOFF_SECONDS)
            LOG.warning(
                "Forwarding to %s failed (%s); retrying in %.0fs", api_url, exc, backoff
            )
            time.sleep(backoff)
            continue
        except Exception:
            # e.g. local DB locked; keep the thread alive.
            LOG.exception("Forwarder error; retrying in %.0fs", MAX_BACKOFF_SECONDS)
            time.sleep(MAX_BACKOFF_SECONDS)
            continue
        if backoff:
            LOG.info("Forwarding to %s recovered", api_url)
            backoff = 0.0
        if sent < BATCH_SIZE:
            time.sleep(IDLE_SECONDS)  # caught up; full batches loop immediately


def _forward_once(session: Any, api_url: str) -> int:
    """POST the next batch of unsent fixes; returns how many were accepted.

    `session` is anything with a requests-style ``post`` (a requests.Session,
    or a FastAPI TestClient in tests). The cursor only advances after the API
    accepts the batch; a resend after a lost response is harmless because
    inserts are idempotent.
    """
    batch = unsent_positions(get_forward_cursor(), limit=BATCH_SIZE)
    if not batch:
        return 0

    headers: dict[str, str] = {}
    token = os.getenv("TRACKER_INGEST_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    response = session.post(
        api_url.rstrip("/") + "/positions/batch",
        json={"positions": batch},
        headers=headers,
        timeout=10,
    )
    if response.status_code != 201:
        raise ForwardError(f"HTTP {response.status_code}: {response.text[:200]}")

    mark_forwarded(batch[-1]["id"])
    return len(batch)


def main() -> None:
    logging.basicConfig(
        level=os.getenv("LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    collect_forever()


if __name__ == "__main__":
    main()
