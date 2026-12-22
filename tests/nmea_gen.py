"""Generate valid 1 Hz GGA/RMC sentences for tests (no strftime: see sentences())."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

START = datetime(2026, 11, 15, 12, 0, 0, tzinfo=timezone.utc)


def nmea(body: str) -> str:
    check = 0
    for ch in body:
        check ^= ord(ch)
    return f"${body}*{check:02X}\r\n"


def sentences(
    second: int, rmc: bool = True, start: datetime = START, valid: bool = True
) -> bytes:
    """GGA (+ RMC) for `second` seconds after `start`, latitude creeping north.

    valid=False mimics a receiver that lost its fix but keeps talking:
    GGA quality 0 and RMC status V, which both parsers reject.

    Formats fields by hand: datetime formatting calls time.strftime, and the
    Pico simulator stubs out the time module while the firmware runs.
    """
    t = start + timedelta(seconds=second)
    hms = f"{t.hour:02d}{t.minute:02d}{t.second:02d}"
    dmy = f"{t.day:02d}{t.month:02d}{t.year % 100:02d}"
    lat = "41%07.4f" % (31.56 + second * 0.001)
    quality, status = ("1", "A") if valid else ("0", "V")
    lines = [
        nmea(f"GPGGA,{hms}.00,{lat},N,07040.3800,W,{quality},08,0.9,10.5,M,-34.0,M,,")
    ]
    if rmc:
        lines.append(
            nmea(f"GPRMC,{hms}.00,{status},{lat},N,07040.3800,W,8.5,045.0,{dmy},,,A")
        )
    return "".join(lines).encode()
