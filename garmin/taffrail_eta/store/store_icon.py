"""Redraw the 54 px launcher icon (orange disc r=24, navy ring r=15..20) at any size.

python3 store_icon.py 500 store_icon.png
"""

import struct
import sys
import zlib
from pathlib import Path

size, out = int(sys.argv[1]), sys.argv[2]
ORANGE, NAVY = (245, 158, 11), (30, 41, 59)
scale = size / 54
c, r_out, r_ring_out, r_ring_in = size / 2, 24 * scale, 20 * scale, 15 * scale
SS = 4  # supersamples per axis, for smooth edges
rows = []
for y in range(size):
    row = bytearray([0])
    for x in range(size):
        acc = [0, 0, 0, 0]
        for sy in range(SS):
            for sx in range(SS):
                dx, dy = x + (sx + 0.5) / SS - c, y + (sy + 0.5) / SS - c
                d = (dx * dx + dy * dy) ** 0.5
                if d > r_out:
                    continue
                col = NAVY if r_ring_in <= d < r_ring_out else ORANGE
                acc[0] += col[0]
                acc[1] += col[1]
                acc[2] += col[2]
                acc[3] += 1
        n = acc[3]
        row += (
            bytes([acc[0] // n, acc[1] // n, acc[2] // n, 255 * n // (SS * SS)])
            if n
            else bytes(4)
        )
    rows.append(bytes(row))


def chunk(t, b):
    return struct.pack(">I", len(b)) + t + b + struct.pack(">I", zlib.crc32(t + b))


png = b"\x89PNG\r\n\x1a\n" + chunk(
    b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
)
png += chunk(b"IDAT", zlib.compress(b"".join(rows), 9)) + chunk(b"IEND", b"")
Path(out).write_bytes(png)
