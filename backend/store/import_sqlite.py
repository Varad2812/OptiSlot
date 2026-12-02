"""Copy a consistent SQLite snapshot into an EMPTY cloud store, then verify it.

The original file is opened read-only. Existing cloud records are never replaced.
Run from backend/: python -m store.import_sqlite /path/to/optislot.db
Set OPTISLOT_DATABASE_URL securely in the environment first.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import tempfile
from pathlib import Path

from psycopg import sql

from store.postgres import LOG_TABLES, PostgresStore

COLUMNS = {
    "projects": ("id", "data"),
    "files": ("project_id", "name", "kind", "sha256", "data", "ts"),
    "rulesets": ("project_id", "version", "data", "ts", "note"),
    "runs": ("run_id", "project_id", "ts", "data"),
    "decisions": ("project_id", "ts", "data"),
    "activity": ("project_id", "ts", "data"),
    "tq_history": ("project_id", "tq_id", "ts", "data"),
    "kv": ("project_id", "key", "data"),
}


def fingerprint(rows) -> str:
    def value(v):
        return {"bytes": bytes(v).hex()} if isinstance(v, (bytes, memoryview)) else v
    return hashlib.sha256(json.dumps([[value(v) for v in row] for row in rows], ensure_ascii=False).encode()).hexdigest()


def import_database(source: Path, store: PostgresStore) -> dict:
    source = source.resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix="optislot-import-") as directory:
        snapshot = Path(directory) / "snapshot.db"
        with sqlite3.connect(source.as_uri() + "?mode=ro", uri=True) as original:
            with sqlite3.connect(snapshot) as copied:
                original.backup(copied)
        with sqlite3.connect(snapshot.as_uri() + "?mode=ro", uri=True) as copied:
            if copied.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise ValueError("SQLite integrity check failed; no cloud data was changed")
            inputs = {}
            for table, columns in COLUMNS.items():
                fields = ",".join('"' + c + '"' for c in columns)
                order = "rowid" if table in LOG_TABLES else ",".join(
                    '"' + c + '"' for c in columns[:2 if table in ("files", "rulesets", "kv") else 1])
                inputs[table] = copied.execute(f'SELECT {fields} FROM "{table}" ORDER BY {order}').fetchall()
        for pid, name, kind, expected, data, ts in inputs["files"]:
            if data is not None and hashlib.sha256(data).hexdigest() != expected:
                raise ValueError("An input file does not match its stored SHA-256; import aborted")

        with store.atomic() as conn:
            for table in COLUMNS:
                count = conn.execute(sql.SQL("SELECT count(*) FROM optislot.{}").format(sql.Identifier(table))).fetchone()[0]
                if count:
                    raise ValueError("Cloud storage is not empty; refusing to overwrite or merge existing records")
            report = {}
            for table, columns in COLUMNS.items():
                fields = sql.SQL(",").join(map(sql.Identifier, columns))
                placeholders = sql.SQL(",").join(sql.Placeholder() for _ in columns)
                query = sql.SQL("INSERT INTO optislot.{} ({}) VALUES ({})").format(sql.Identifier(table), fields, placeholders)
                # INSERT respects the runtime role's RLS policies; COPY FROM
                # cannot be used by a role subject to row-level security.
                with conn.cursor() as cursor:
                    cursor.executemany(query, inputs[table])
                order = sql.Identifier("row_id") if table in LOG_TABLES else sql.SQL(",").join(
                    map(sql.Identifier, columns[:2 if table in ("files", "rulesets", "kv") else 1]))
                query = sql.SQL("SELECT {} FROM optislot.{} ORDER BY {}").format(fields, sql.Identifier(table), order)
                actual = conn.execute(query).fetchall()
                digest = fingerprint(inputs[table])
                if len(actual) != len(inputs[table]) or fingerprint(actual) != digest:
                    raise ValueError(f"Verification failed for {table}; import rolled back")
                report[table] = {"rows": len(actual), "sha256": digest}
            conn.execute("UPDATE optislot.store_meta SET generation=generation+1 WHERE id=1")
        return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    args = parser.parse_args()
    url = os.environ.get("OPTISLOT_DATABASE_URL")
    if not url:
        parser.error("OPTISLOT_DATABASE_URL must be set; never put credentials in command arguments")
    print(json.dumps(import_database(args.source, PostgresStore(url)), indent=2))
