#!/usr/bin/env python3
"""Rebuild the snapshot database from the backup.

The backup is a database downloaded by hand (the base) plus the daily files
the backup job puts on the `backup` branch (snapshots/*.jsonl.gz). This adds
the rows of every file to a copy of the base, skipping runs the base already
holds, so overlapping files do no harm. Without a base it builds the database
from the files alone.

    git fetch origin backup && git worktree add ../kzbonds-backup origin/backup
    python scripts/restore_backup.py --base kzbonds.db --out data/kzbonds.db ../kzbonds-backup/snapshots/*.jsonl.gz

Then put the result where the site keeps its database (KZBONDS_DATA_DIR,
/data on the server) before it starts.
"""

from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path

import pandas as pd
from sqlalchemy import create_engine

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from kzbonds import db, normalize  # noqa: E402


def read_backup_file(path: Path) -> pd.DataFrame:
    if path.stat().st_size == 0:
        return pd.DataFrame()
    # Keep every value as it was stored: no guessing of dates from text.
    df = pd.read_json(path, lines=True, compression="gzip", dtype=False)
    # But numbers must stay numbers. A column that is empty in this file (the
    # turnover of snapshots saved before it existed) would otherwise come out
    # as text, the new table would get a TEXT column, and later numbers would
    # be stored in it as text.
    for col in df.columns:
        values = df[col].dropna()
        is_number = values.map(lambda v: isinstance(v, (int, float)) and not isinstance(v, bool)).all()
        if col in normalize.NUMERIC_COLUMNS or (len(values) and is_number):
            df[col] = pd.to_numeric(df[col], errors="coerce").astype("float64")
    return df


def restore(out: Path, files: list[Path], base: Path | None = None) -> int:
    if out.exists():
        raise SystemExit(f"{out} already exists - choose another --out or remove it first")
    out.parent.mkdir(parents=True, exist_ok=True)
    if base:
        shutil.copyfile(base, out)
    engine = create_engine(f"sqlite:///{out}")
    added = 0
    for path in sorted(files):
        n = db.append_rows(engine, read_backup_file(path))
        print(f"{path.name}: {n} rows added")
        added += n
    db.ensure_indexes(engine)
    engine.dispose()
    return added


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("files", nargs="*", type=Path, help="daily backup files (*.jsonl.gz)")
    parser.add_argument("--base", type=Path, help="database downloaded by hand from the server")
    parser.add_argument("--out", type=Path, required=True, help="where to write the rebuilt database")
    args = parser.parse_args()
    added = restore(args.out, args.files, args.base)
    print(f"Done: {added} rows added, database at {args.out}")


if __name__ == "__main__":
    main()
