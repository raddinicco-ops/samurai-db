"""Accesso al database PostgreSQL (psycopg 3) + migrazioni."""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Iterable, Sequence

SQL_DIR = Path(__file__).resolve().parent.parent / "sql"


class DB:
    """Piccolo wrapper su psycopg 3 con risultati come dict."""

    def __init__(self, dsn: str):
        import psycopg
        from psycopg.rows import dict_row

        self._psycopg = psycopg
        self.conn = psycopg.connect(dsn, row_factory=dict_row, autocommit=False,
                                    connect_timeout=20, application_name="samurai-db")

    # -- query helpers -------------------------------------------------
    def q(self, sql: str, params: Any = None) -> list[dict]:
        with self.conn.cursor() as cur:
            cur.execute(sql, params)
            return cur.fetchall() if cur.description else []

    def one(self, sql: str, params: Any = None) -> dict | None:
        rows = self.q(sql, params)
        return rows[0] if rows else None

    def val(self, sql: str, params: Any = None) -> Any:
        row = self.one(sql, params)
        return None if row is None else next(iter(row.values()))

    def exec(self, sql: str, params: Any = None) -> None:
        with self.conn.cursor() as cur:
            cur.execute(sql, params)

    def exec_many(self, sql: str, rows: Sequence[Any]) -> None:
        if not rows:
            return
        with self.conn.cursor() as cur:
            cur.executemany(sql, rows)

    def run_script(self, sql: str) -> None:
        with self.conn.cursor() as cur:
            cur.execute(sql)

    def json(self, obj: Any):
        from psycopg.types.json import Jsonb
        return None if obj is None else Jsonb(obj)

    def binary(self, data: bytes):
        return data

    def commit(self) -> None:
        self.conn.commit()

    def rollback(self) -> None:
        self.conn.rollback()

    def close(self) -> None:
        self.conn.close()


def connect(dsn: str | None = None) -> DB:
    dsn = dsn or os.environ.get("DATABASE_URL")
    if not dsn:
        raise SystemExit("DATABASE_URL non impostata (vedi .env.example)")
    return DB(dsn)


def migrate(db) -> list[str]:
    """Applica i file sql/NNN_*.sql non ancora applicati. Le viste (002) si
    riapplicano sempre perché sono CREATE OR REPLACE."""
    db.run_script("CREATE TABLE IF NOT EXISTS schema_migrations "
                  "(version TEXT PRIMARY KEY, applied_at TIMESTAMPTZ NOT NULL DEFAULT now())")
    db.commit()
    done = {r["version"] for r in db.q("SELECT version FROM schema_migrations")}
    applied = []
    for path in sorted(SQL_DIR.glob("*.sql")):
        always = "views" in path.stem
        if path.stem in done and not always:
            continue
        db.run_script(path.read_text(encoding="utf-8"))
        if path.stem not in done:
            db.exec("INSERT INTO schema_migrations(version) VALUES (%s)", (path.stem,))
        applied.append(path.stem)
    db.commit()
    return applied


def source_id(db, code: str) -> int:
    sid = db.val("SELECT id FROM data_sources WHERE code = %s", (code,))
    if sid is None:
        raise RuntimeError(f"fonte dati sconosciuta: {code}")
    return int(sid)


def get_state(db, key: str, default: Any = None) -> Any:
    v = db.val("SELECT value FROM sync_state WHERE key = %s", (key,))
    if v is None:
        return default
    # psycopg restituisce già il JSON decodificato: una stringa JSON arriva come str normale
    # (es. una data ISO), quindi si decodifica solo se è davvero JSON non ancora interpretato
    if isinstance(v, str):
        try:
            return json.loads(v)
        except ValueError:
            return v
    return v


def set_state(db, key: str, value: Any) -> None:
    db.exec("""INSERT INTO sync_state(key, value, updated_at) VALUES (%s, %s, now())
               ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = now()""",
            (key, db.json(value)))
