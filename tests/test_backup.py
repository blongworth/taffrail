from __future__ import annotations

import importlib.util
import sqlite3
from datetime import datetime, timedelta, timezone

from conftest import ROOT

spec = importlib.util.spec_from_file_location(
    "backup_db", ROOT / "deploy" / "sbc" / "backup_db.py"
)
backup_db = importlib.util.module_from_spec(spec)
spec.loader.exec_module(backup_db)


def _wal_db(path):
    con = sqlite3.connect(path)
    con.execute("pragma journal_mode=wal")
    con.execute("create table positions (raw text)")
    con.execute("insert into positions values ('$GPRMC,1')")
    con.commit()
    return con  # left open: the row may still be only in the -wal file


def test_backup_includes_wal_rows_and_prunes(tmp_path):
    db = tmp_path / "positions.sqlite3"
    writer = _wal_db(db)
    out = tmp_path / "backups"
    t0 = datetime(2026, 11, 22, tzinfo=timezone.utc)
    for day in range(4):
        last = backup_db.backup(db, out, keep=2, now=t0 + timedelta(days=day))
    writer.close()

    kept = sorted(p.name for p in out.glob("positions-*.sqlite3"))
    assert kept == [
        "positions-20261124T000000Z.sqlite3",
        "positions-20261125T000000Z.sqlite3",
    ]
    check = sqlite3.connect(last)
    rows = check.execute("select raw from positions").fetchall()
    check.close()
    assert rows == [("$GPRMC,1",)]
    assert not list(out.glob("*.tmp"))
