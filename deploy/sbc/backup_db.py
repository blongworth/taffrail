"""WAL-safe backup of the ship box's position database (sharp-tracker-backup.service).

Uses SQLite's online backup API, safe while the collector is writing, and
keeps the newest KEEP copies in BACKUP_DIR. If BACKUP_USB_DIR is set and
exists (a mounted USB stick), the new copy is also written there. Stdlib only.

Env: DATABASE_PATH (required), BACKUP_DIR, KEEP (default 30), BACKUP_USB_DIR.
"""

from __future__ import annotations

import os
import shutil
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path


def backup(db_path: Path, backup_dir: Path, keep: int, now: datetime) -> Path:
    backup_dir.mkdir(parents=True, exist_ok=True)
    target = backup_dir / f"positions-{now:%Y%m%dT%H%M%SZ}.sqlite3"
    tmp = target.with_suffix(".tmp")
    src = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    dst = sqlite3.connect(tmp)
    try:
        src.backup(dst)
    finally:
        dst.close()
        src.close()
    tmp.replace(target)
    # Timestamped names sort chronologically.
    for old in sorted(backup_dir.glob("positions-*.sqlite3"))[:-keep]:
        old.unlink()
    return target


def main() -> int:
    db_path = Path(os.environ["DATABASE_PATH"])
    if not db_path.exists():
        print(f"No database at {db_path}; nothing to back up", file=sys.stderr)
        return 1
    backup_dir = Path(os.getenv("BACKUP_DIR", db_path.parent / "backups"))
    keep = int(os.getenv("KEEP", "30"))
    now = datetime.now(timezone.utc)
    target = backup(db_path, backup_dir, keep, now)
    print(f"Backed up {db_path} -> {target}")
    usb = os.getenv("BACKUP_USB_DIR")
    if usb:
        if Path(usb).is_dir():
            shutil.copy2(target, Path(usb) / target.name)
            print(f"Copied to {usb}")
        else:
            print(f"BACKUP_USB_DIR {usb} not mounted; skipped", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
