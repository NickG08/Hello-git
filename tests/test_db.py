import logging

import pandas as pd
from sqlalchemy import create_engine, text

from kzbonds import db


def _rows(run_id, fetched_at):
    return [{"run_id": run_id, "fetched_at": fetched_at, "ticker": t, "price": 100.0} for t in ("AAA", "BBB")]


def test_lookups_by_time_and_run_use_indexes(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'kzbonds.db'}")
    pd.DataFrame(_rows("r1", "2026-12-21T06:41:00+00:00")).to_sql(db.TABLE, engine, index=False)
    db.ensure_indexes(engine)
    db.ensure_indexes(engine)  # a second call (every start) changes nothing
    with engine.connect() as conn:
        names = {
            r[0]
            for r in conn.execute(text(f"SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='{db.TABLE}'"))
        }
        since_plan = " ".join(
            str(r[-1])
            for r in conn.execute(
                text(f"EXPLAIN QUERY PLAN SELECT * FROM {db.TABLE} WHERE fetched_at > 'x' ORDER BY fetched_at")
            )
        )
        run_plan = " ".join(
            str(r[-1]) for r in conn.execute(text(f"EXPLAIN QUERY PLAN SELECT * FROM {db.TABLE} WHERE run_id = 'r1'"))
        )
    assert {"ix_bond_snapshots_fetched_at", "ix_bond_snapshots_run_id"} <= names
    assert "ix_bond_snapshots_fetched_at" in since_plan
    assert "ix_bond_snapshots_run_id" in run_plan


def test_backup_export_logs_how_long_the_read_took(tmp_path, monkeypatch, caplog):
    engine = create_engine(f"sqlite:///{tmp_path / 'kzbonds.db'}")
    pd.DataFrame(_rows("r1", "2026-12-18T12:50:00+00:00") + _rows("r2", "2026-12-21T12:50:00+00:00")).to_sql(
        db.TABLE, engine, index=False
    )
    monkeypatch.setattr(db, "_engine", engine)
    with caplog.at_level(logging.INFO, logger="kzbonds.db"):
        df = db.snapshots_since("2026-12-18T12:50:00+00:00")
    assert df["run_id"].unique().tolist() == ["r2"]
    assert "Backup export: 2 rows since 2026-12-18T12:50:00+00:00 read in" in caplog.text
