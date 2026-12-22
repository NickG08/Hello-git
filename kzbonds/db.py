"""
Storage layer. Every pipeline run appends a full snapshot (tagged with a
run_id/fetched_at) rather than overwriting - this is what lets the
dashboard show trend/history later even though the exact field set and
filters aren't final yet: new columns can be added without breaking old
snapshots (missing values just read back as NULL).

Backed by SQLite by default (DB_URL in .env); swapping to Postgres later
(e.g. Yandex Managed PostgreSQL) is a one-line env change, no code change,
since everything goes through a SQLAlchemy engine.
"""

from __future__ import annotations

import logging
import time
import uuid
from datetime import UTC, datetime

import pandas as pd
from sqlalchemy import create_engine, inspect, text

from kzbonds import config

TABLE = "bond_snapshots"

logger = logging.getLogger(__name__)

_engine = None

# Lookups by time (the latest run, the backup's "saved after") and by run.
# Without them each lookup reads the whole table, which keeps growing.
_INDEXES = {
    "ix_bond_snapshots_fetched_at": "fetched_at",
    "ix_bond_snapshots_run_id": "run_id",
}


def get_engine():
    global _engine
    if _engine is None:
        _engine = create_engine(config.DB_URL)
        ensure_indexes(_engine)
    return _engine


def ensure_indexes(engine) -> None:
    """Create the lookup indexes if the table exists and they do not yet.
    Safe to call any number of times; it changes no data."""
    if not inspect(engine).has_table(TABLE):
        return
    with engine.begin() as conn:
        for name, column in _INDEXES.items():
            conn.execute(text(f"CREATE INDEX IF NOT EXISTS {name} ON {TABLE} ({column})"))


def save_snapshot(df: pd.DataFrame) -> str:
    """Append a unified-schema DataFrame as one new snapshot. Returns run_id."""
    if df.empty:
        return ""
    run_id = uuid.uuid4().hex[:12]
    fetched_at = datetime.now(UTC).isoformat()

    out = df.copy()
    out.insert(0, "run_id", run_id)
    out.insert(1, "fetched_at", fetched_at)
    out["maturity_date"] = pd.to_datetime(
        out["maturity_date"], errors="coerce"
    ).dt.strftime("%Y-%m-%d")

    engine = get_engine()
    _add_missing_columns(engine, out)
    out.to_sql(TABLE, engine, if_exists="append", index=False)
    ensure_indexes(engine)  # the very first save creates the table
    return run_id


def _sql_type(series: pd.Series) -> str:
    if pd.api.types.is_bool_dtype(series):
        return "BOOLEAN"
    if pd.api.types.is_integer_dtype(series):
        return "BIGINT"
    if pd.api.types.is_float_dtype(series):
        return "FLOAT"
    return "TEXT"


def _add_missing_columns(engine, df: pd.DataFrame) -> None:
    # to_sql(append) never alters an existing table, so a column added to the
    # unified schema would otherwise make every later save fail.
    insp = inspect(engine)
    if not insp.has_table(TABLE):
        return
    existing = {c["name"] for c in insp.get_columns(TABLE)}
    missing = [c for c in df.columns if c not in existing]
    if not missing:
        return
    with engine.begin() as conn:
        for col in missing:
            conn.execute(text(f'ALTER TABLE {TABLE} ADD COLUMN "{col}" {_sql_type(df[col])}'))


def latest_run_id() -> str | None:
    engine = get_engine()
    try:
        with engine.connect() as conn:
            row = conn.execute(
                text(f"SELECT run_id FROM {TABLE} ORDER BY fetched_at DESC LIMIT 1")
            ).fetchone()
        return row[0] if row else None
    except Exception:
        return None


def load_latest() -> pd.DataFrame:
    """Rows from the most recent pipeline run, or empty frame if none yet."""
    run_id = latest_run_id()
    if not run_id:
        return pd.DataFrame()
    engine = get_engine()
    df = pd.read_sql(
        text(f"SELECT * FROM {TABLE} WHERE run_id = :rid"),
        engine,
        params={"rid": run_id},
    )
    df["maturity_date"] = pd.to_datetime(df["maturity_date"], errors="coerce")
    return df


def load_history(ticker: str | None = None) -> pd.DataFrame:
    """All snapshots (optionally for one ticker), for trend charts."""
    engine = get_engine()
    try:
        if ticker:
            df = pd.read_sql(
                text(f"SELECT * FROM {TABLE} WHERE ticker = :t ORDER BY fetched_at"),
                engine,
                params={"t": ticker},
            )
        else:
            df = pd.read_sql(text(f"SELECT * FROM {TABLE} ORDER BY fetched_at"), engine)
        df["fetched_at"] = pd.to_datetime(df["fetched_at"], errors="coerce")
        df["maturity_date"] = pd.to_datetime(df["maturity_date"], errors="coerce")
        return df
    except Exception:
        return pd.DataFrame()


def snapshots_since(since: str | None) -> pd.DataFrame:
    """Every stored row fetched after `since` (an ISO time as saved in
    fetched_at), or all rows when it is empty - for the backup job. A run is
    saved in one transaction and all its rows share one fetched_at, so a
    run is never cut in half."""
    engine = get_engine()
    if not inspect(engine).has_table(TABLE):
        return pd.DataFrame()
    where = " WHERE fetched_at > :since" if since else ""
    started = time.monotonic()
    df = pd.read_sql(
        text(f"SELECT * FROM {TABLE}{where} ORDER BY fetched_at"),
        engine,
        params={"since": since} if since else {},
    )
    # Seen in the hosting logs: tells a slow server from a slow network when a
    # backup download breaks off (it happened at ~51 s, 09.12-21.12.2026).
    logger.info(
        "Backup export: %d rows since %s read in %.2f s", len(df), since or "the start", time.monotonic() - started
    )
    return df


def append_rows(engine, df: pd.DataFrame) -> int:
    """Add backed-up rows to a database, skipping runs it already holds.
    Returns the number of rows added."""
    if df.empty:
        return 0
    if inspect(engine).has_table(TABLE):
        with engine.connect() as conn:
            have = {r[0] for r in conn.execute(text(f"SELECT DISTINCT run_id FROM {TABLE}"))}
        df = df[~df["run_id"].isin(have)]
        if df.empty:
            return 0
        _add_missing_columns(engine, df)
    df.to_sql(TABLE, engine, if_exists="append", index=False)
    return len(df)


def list_runs() -> pd.DataFrame:
    engine = get_engine()
    try:
        return pd.read_sql(
            text(
                f"SELECT run_id, fetched_at, COUNT(*) as n_bonds FROM {TABLE} GROUP BY run_id, fetched_at ORDER BY fetched_at DESC"
            ),
            engine,
        )
    except Exception:
        return pd.DataFrame(columns=["run_id", "fetched_at", "n_bonds"])
