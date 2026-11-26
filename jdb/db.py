"""Accesso al database PostgreSQL (psycopg 3) + migrazioni."""
from __future__ import annotations

import json
import os
import re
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


_NAMED = re.compile(r"%\((\w+)\)s|%s|%%")


def to_positional(sql: str, params: Any) -> tuple[str, tuple]:
    """Converte %(nome)s in %s (stile 'format' di pg8000) mantenendo l'ordine dei parametri."""
    if params is None:
        return sql, ()
    if isinstance(params, dict):
        out: list = []

        def sub(m):
            if m.group(0) == "%%":
                return "%%"
            if m.group(1) is None:
                raise ValueError("parametri misti %s e %(nome)s non supportati")
            out.append(params[m.group(1)])
            return "%s"
        return _NAMED.sub(sub, sql), tuple(out)
    return sql, tuple(params)


class PureDB(DB):
    """Alternativa 100% Python (pg8000) per quando psycopg non si può caricare,
    ad esempio perché il 'Controllo intelligente delle app' di Windows blocca le sue DLL."""

    def __init__(self, dsn: str):
        import ssl
        from urllib.parse import parse_qs, unquote, urlparse

        import pg8000.dbapi

        u = urlparse(dsn)
        host = u.hostname or "localhost"
        password = unquote(u.password or "")
        query = parse_qs(u.query)
        if host.endswith(".neon.tech"):
            # Neon riconosce il database dall'endpoint: lo passiamo nella password (metodo documentato da Neon)
            endpoint = host.split(".")[0]
            if endpoint.endswith("-pooler"):
                endpoint = endpoint[: -len("-pooler")]
            password = f"endpoint={endpoint}${password}"
        ssl_ctx = None
        if query.get("sslmode", ["prefer"])[0] in ("require", "verify-ca", "verify-full") or host.endswith(".neon.tech"):
            ssl_ctx = ssl.create_default_context()
        self.conn = pg8000.dbapi.connect(user=unquote(u.username or ""), password=password, host=host,
                                         port=u.port or 5432, database=(u.path or "/").lstrip("/") or None,
                                         ssl_context=ssl_ctx, timeout=60, application_name="samurai-db")

    def q(self, sql: str, params: Any = None) -> list[dict]:
        sql, args = to_positional(sql, params)
        cur = self.conn.cursor()
        try:
            cur.execute(sql, args)
            if not cur.description:
                return []
            cols = [d[0] for d in cur.description]
            return [dict(zip(cols, r)) for r in cur.fetchall()]
        finally:
            cur.close()

    def exec(self, sql: str, params: Any = None) -> None:
        self.q(sql, params)

    def exec_many(self, sql: str, rows: Sequence[Any]) -> None:
        for r in rows:
            self.q(sql, r)

    def run_script(self, sql: str) -> None:
        for stmt in filter(None, (x.strip() for x in sql.split(";\n"))):
            self.q(stmt.replace("%", "%%"))

    def json(self, obj: Any):
        return None if obj is None else json.dumps(obj, default=str)


def connect(dsn: str | None = None) -> DB:
    dsn = dsn or os.environ.get("DATABASE_URL")
    if not dsn:
        raise SystemExit("DATABASE_URL non impostata (vedi .env.example)")
    try:
        import psycopg  # noqa: F401
    except ImportError as e:
        try:
            import pg8000  # noqa: F401
        except ImportError:
            raise SystemExit(f"Impossibile caricare psycopg ({e}). Installa l'alternativa: pip install pg8000")
        return PureDB(dsn)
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
