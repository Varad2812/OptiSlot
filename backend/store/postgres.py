"""Postgres implementation of the existing SQLite Store interface.

JSON remains text and workbook inputs remain unmodified bytes. The application
continues to compute outputs with the original allocator and verifier.
"""
from __future__ import annotations

import json
import os
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any

import psycopg
from psycopg import sql

from store.db import Store

TABLES = ("projects", "files", "rulesets", "runs", "decisions", "activity", "tq_history", "kv")
LOG_TABLES = ("runs", "decisions", "activity", "tq_history")
LOCK_ID = 5715155208264765268


class PostgresStore(Store):
    def __init__(self, url: str):
        self.url = url
        self._current: ContextVar[Any] = ContextVar("optislot_connection", default=None)
        self.cache_generation: int | None = None

    def begin(self):
        conn = psycopg.connect(
            self.url, autocommit=True, prepare_threshold=None, connect_timeout=15,
            sslmode="verify-full",
            sslrootcert=os.environ.get("OPTISLOT_SSLROOTCERT", str(Path(__file__).with_name("supabase-ca.crt"))),
        )
        try:
            conn.execute("BEGIN")
            conn.execute("SELECT pg_advisory_xact_lock(%s)", (LOCK_ID,))
            return conn
        except BaseException:
            conn.close()
            raise

    def bind(self, conn):
        return self._current.set(conn)

    def unbind(self, token):
        self._current.reset(token)

    @staticmethod
    def finish(conn, commit: bool):
        try:
            conn.execute("COMMIT" if commit else "ROLLBACK")
        finally:
            conn.close()

    @contextmanager
    def atomic(self):
        current = self._current.get()
        if current is not None:
            yield current
            return
        conn = self.begin()
        token = self.bind(conn)
        try:
            yield conn
        except BaseException:
            self.finish(conn, False)
            raise
        else:
            self.finish(conn, True)
        finally:
            self.unbind(token)

    def _query(self, query, args=()):
        with self.atomic() as conn:
            return conn.execute(query, args).fetchall()

    def _write(self, query, args=()):
        with self.atomic() as conn:
            conn.execute(query, args)
            conn.execute("UPDATE optislot.store_meta SET generation = generation + 1 WHERE id = 1")

    def generation(self) -> int:
        return self._query("SELECT generation FROM optislot.store_meta WHERE id = 1")[0][0]

    def put_project(self, pid: str, data: dict) -> None:
        self._write("INSERT INTO optislot.projects (id,data) VALUES (%s,%s) "
                    "ON CONFLICT (id) DO UPDATE SET data=EXCLUDED.data", (pid, json.dumps(data)))

    def get_project(self, pid: str) -> dict | None:
        rows = self._query("SELECT data FROM optislot.projects WHERE id=%s", (pid,))
        return json.loads(rows[0][0]) if rows else None

    def list_projects(self) -> list[dict]:
        return [json.loads(row[0]) for row in self._query("SELECT data FROM optislot.projects ORDER BY id")]

    def put_file(self, pid: str, name: str, kind: str, sha: str, data: bytes, ts: str) -> None:
        self._write("INSERT INTO optislot.files (project_id,name,kind,sha256,data,ts) VALUES (%s,%s,%s,%s,%s,%s) "
                    "ON CONFLICT (project_id,name) DO UPDATE SET kind=EXCLUDED.kind,sha256=EXCLUDED.sha256,"
                    "data=EXCLUDED.data,ts=EXCLUDED.ts", (pid, name, kind, sha, data, ts))

    def get_file(self, pid: str, name: str) -> bytes | None:
        rows = self._query("SELECT data FROM optislot.files WHERE project_id=%s AND name=%s", (pid, name))
        return bytes(rows[0][0]) if rows and rows[0][0] is not None else None

    def del_file(self, pid: str, name: str) -> None:
        self._write("DELETE FROM optislot.files WHERE project_id=%s AND name=%s", (pid, name))

    def put_ruleset(self, pid: str, version: int, data: dict, ts: str, note: str = "") -> None:
        self._write("INSERT INTO optislot.rulesets (project_id,version,data,ts,note) VALUES (%s,%s,%s,%s,%s) "
                    "ON CONFLICT (project_id,version) DO UPDATE SET data=EXCLUDED.data,ts=EXCLUDED.ts,note=EXCLUDED.note",
                    (pid, version, json.dumps(data), ts, note))

    def get_ruleset(self, pid: str, version: int | None = None) -> dict | None:
        if version is None:
            rows = self._query("SELECT data FROM optislot.rulesets WHERE project_id=%s ORDER BY version DESC LIMIT 1", (pid,))
        else:
            rows = self._query("SELECT data FROM optislot.rulesets WHERE project_id=%s AND version=%s", (pid, version))
        return json.loads(rows[0][0]) if rows else None

    def ruleset_versions(self, pid: str) -> list[dict]:
        return [{"version": v, "ts": ts, "note": note} for v, ts, note in self._query(
            "SELECT version,ts,note FROM optislot.rulesets WHERE project_id=%s ORDER BY version", (pid,))]

    def latest_ruleset_version(self, pid: str) -> int:
        return self._query("SELECT MAX(version) FROM optislot.rulesets WHERE project_id=%s", (pid,))[0][0] or 0

    def append(self, table: str, pid: str, ts: str, data: dict, extra: str | None = None) -> None:
        assert table in LOG_TABLES
        if table == "runs":
            self._write("INSERT INTO optislot.runs (run_id,project_id,ts,data) VALUES (%s,%s,%s,%s)",
                        (data["run_id"], pid, ts, json.dumps(data)))
        elif table == "tq_history":
            self._write("INSERT INTO optislot.tq_history (project_id,tq_id,ts,data) VALUES (%s,%s,%s,%s)",
                        (pid, extra, ts, json.dumps(data)))
        else:
            self._write(sql.SQL("INSERT INTO optislot.{} (project_id,ts,data) VALUES (%s,%s,%s)").format(sql.Identifier(table)),
                        (pid, ts, json.dumps(data)))

    def log(self, table: str, pid: str, limit: int = 200) -> list[dict]:
        assert table in LOG_TABLES
        query = sql.SQL("SELECT data FROM optislot.{} WHERE project_id=%s ORDER BY row_id DESC LIMIT %s").format(sql.Identifier(table))
        return [json.loads(row[0]) for row in self._query(query, (pid, None if limit < 0 else limit))]

    def put(self, pid: str, key: str, data: Any) -> None:
        self._write("INSERT INTO optislot.kv (project_id,key,data) VALUES (%s,%s,%s) "
                    "ON CONFLICT (project_id,key) DO UPDATE SET data=EXCLUDED.data", (pid, key, json.dumps(data)))

    def get(self, pid: str, key: str, default: Any = None) -> Any:
        rows = self._query("SELECT data FROM optislot.kv WHERE project_id=%s AND key=%s", (pid, key))
        return json.loads(rows[0][0]) if rows else default

    def delete_project(self, pid: str) -> None:
        with self.atomic():
            self._write("DELETE FROM optislot.projects WHERE id=%s", (pid,))
            for table in TABLES[1:]:
                self._write(sql.SQL("DELETE FROM optislot.{} WHERE project_id=%s").format(sql.Identifier(table)), (pid,))
