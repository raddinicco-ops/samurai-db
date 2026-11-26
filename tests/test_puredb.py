"""Verifica l'adattatore pg8000 con un finto modulo (pg8000 reale non serve per questo test)."""
import sys
import types

from jdb.db import to_positional


def test_to_positional():
    assert to_positional("SELECT %s, %s", (1, 2)) == ("SELECT %s, %s", (1, 2))
    sql, args = to_positional("UPDATE t SET a=%(a)s, b=%(b)s WHERE id=%(a)s AND x LIKE 'z%%'", {"a": 1, "b": 2, "c": 3})
    assert sql == "UPDATE t SET a=%s, b=%s WHERE id=%s AND x LIKE 'z%%'" and args == (1, 2, 1)
    assert to_positional("SELECT 1", None) == ("SELECT 1", ())


def test_puredb_with_fake_driver(monkeypatch):
    calls = {}

    class Cur:
        description = [("id",), ("name",)]

        def execute(self, sql, args):
            calls["sql"], calls["args"] = sql, args

        def fetchall(self):
            return [(1, "Kashima")]

        def close(self):
            pass

    class Conn:
        def cursor(self):
            return Cur()

    def fake_connect(**kw):
        calls["connect"] = kw
        return Conn()
    pg = types.ModuleType("pg8000")
    dbapi = types.ModuleType("pg8000.dbapi")
    dbapi.connect = fake_connect
    pg.dbapi = dbapi
    monkeypatch.setitem(sys.modules, "pg8000", pg)
    monkeypatch.setitem(sys.modules, "pg8000.dbapi", dbapi)
    monkeypatch.setitem(sys.modules, "psycopg", None)   # simula il blocco di Windows
    from jdb.db import PureDB, connect
    db = connect("postgresql://neondb_owner:pa%24s@ep-abc-123-pooler.c-10.eu-central-1.aws.neon.tech/neondb"
                 "?sslmode=require&channel_binding=require")
    assert isinstance(db, PureDB)
    kw = calls["connect"]
    assert kw["password"] == "endpoint=ep-abc-123$pa$s" and kw["database"] == "neondb"
    assert kw["host"].startswith("ep-abc-123-pooler") and kw["ssl_context"] is not None and kw["port"] == 5432
    rows = db.q("SELECT id, name FROM teams WHERE id = %(i)s", {"i": 1})
    assert rows == [{"id": 1, "name": "Kashima"}] and calls["args"] == (1,)
