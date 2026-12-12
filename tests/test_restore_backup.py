import gzip
import importlib.util
from pathlib import Path

import pandas as pd
from sqlalchemy import create_engine

_spec = importlib.util.spec_from_file_location(
    "restore_backup", Path(__file__).resolve().parent.parent / "scripts" / "restore_backup.py"
)
restore_backup = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(restore_backup)


def _rows(run_id, fetched_at, **extra):
    return [{"run_id": run_id, "fetched_at": fetched_at, "ticker": t, "price": 100.0, **extra} for t in ("AAA", "BBB")]


def _backup_file(path, rows):
    path.write_bytes(gzip.compress(pd.DataFrame(rows).to_json(orient="records", lines=True).encode()))
    return path


def test_base_and_daily_files_are_joined_without_repeating_runs(tmp_path):
    base = tmp_path / "base.db"
    engine = create_engine(f"sqlite:///{base}")
    pd.DataFrame(_rows("r1", "2026-12-04T12:50:00+00:00") + _rows("r2", "2026-12-05T12:50:00+00:00")).to_sql(
        "bond_snapshots", engine, index=False
    )
    engine.dispose()
    # The first file overlaps the base (r2); the second brings a new column.
    day1 = _backup_file(tmp_path / "2026-12-07T12-50.jsonl.gz",
                        _rows("r2", "2026-12-05T12:50:00+00:00") + _rows("r3", "2026-12-07T12:50:00+00:00"))  # fmt: skip
    day2 = _backup_file(tmp_path / "2026-12-08T12-50.jsonl.gz",
                        _rows("r4", "2026-12-08T12:50:00+00:00", listing_date="2026-11-27"))  # fmt: skip
    empty = tmp_path / "2026-12-09T12-50.jsonl.gz"
    empty.write_bytes(b"")

    out = tmp_path / "restored" / "kzbonds.db"
    assert restore_backup.restore(out, [day2, empty, day1], base=base) == 4

    got = pd.read_sql("SELECT * FROM bond_snapshots ORDER BY fetched_at, ticker", create_engine(f"sqlite:///{out}"))
    assert got["run_id"].tolist() == ["r1", "r1", "r2", "r2", "r3", "r3", "r4", "r4"]
    assert got["fetched_at"].iloc[-1] == "2026-12-08T12:50:00+00:00"  # stays text, as the site saves it
    assert got["listing_date"].tolist()[-2:] == ["2026-11-27", "2026-11-27"]
    assert got["listing_date"].isna().sum() == 6


def test_files_alone_rebuild_the_database(tmp_path):
    day1 = _backup_file(tmp_path / "a.jsonl.gz", _rows("r1", "2026-12-07T12:50:00+00:00"))
    out = tmp_path / "kzbonds.db"
    assert restore_backup.restore(out, [day1]) == 2


def test_numbers_stay_numbers_when_the_first_file_has_none_of_them(tmp_path):
    import sqlite3

    # Turnover is saved only since December: the first backup file has the column empty.
    first = _backup_file(tmp_path / "a.jsonl.gz", _rows("r1", "2026-11-12T14:07:35+00:00", last_trade_value_usd=None))
    later = _backup_file(tmp_path / "b.jsonl.gz", _rows("r2", "2026-12-09T12:50:29+00:00", last_trade_value_usd=151.61))
    out = tmp_path / "kzbonds.db"
    restore_backup.restore(out, [first, later])
    con = sqlite3.connect(out)
    types = dict(con.execute("SELECT name, type FROM pragma_table_info('bond_snapshots')").fetchall())
    assert types["last_trade_value_usd"] == "FLOAT" and types["fetched_at"] == "TEXT"
    stored = con.execute(
        "SELECT DISTINCT typeof(last_trade_value_usd) FROM bond_snapshots WHERE run_id='r2'"
    ).fetchall()
    assert stored == [("real",)]
