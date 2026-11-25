"""Driver di test che parla con un PostgreSQL reale tramite il client `psql`.

Serve solo per eseguire i test in ambienti dove psycopg non è installabile.
In produzione si usa jdb.db.DB (psycopg 3). Stessa interfaccia.
"""
from __future__ import annotations

import datetime as dt
import decimal
import json
import re
import subprocess
from typing import Any, Sequence

_PARAM = re.compile(r"%\((\w+)\)s|%s|%%")
_TS = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?([+-]\d{2}:?\d{2}|Z)?$")
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class _Json:
    def __init__(self, obj):
        self.obj = obj


def _lit(v: Any) -> str:
    if v is None:
        return "NULL"
    if isinstance(v, _Json):
        return "'" + json.dumps(v.obj, default=str).replace("'", "''") + "'::jsonb"
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, (int, float, decimal.Decimal)):
        if isinstance(v, float) and v != v:
            return "NULL"
        return repr(v) if not isinstance(v, decimal.Decimal) else str(v)
    if isinstance(v, (bytes, bytearray, memoryview)):
        return "'\\x" + bytes(v).hex() + "'::bytea"
    if isinstance(v, dt.datetime):
        return "'" + v.isoformat() + "'"
    if isinstance(v, dt.date):
        return "'" + v.isoformat() + "'"
    if isinstance(v, (list, tuple)):
        return "ARRAY[" + ",".join(_lit(x) for x in v) + "]"
    return "'" + str(v).replace("'", "''") + "'"


def render(sql: str, params: Any) -> str:
    if params is None:
        return sql.replace("%%", "%")
    seq = iter(params) if isinstance(params, (list, tuple)) else None

    def sub(m):
        if m.group(0) == "%%":
            return "%"
        if m.group(1):
            return _lit(params[m.group(1)])
        return _lit(next(seq))
    return _PARAM.sub(sub, sql)


def _conv(v):
    if isinstance(v, str):
        if _TS.match(v):
            return dt.datetime.fromisoformat(v.replace("Z", "+00:00"))
        if _DATE.match(v):
            return dt.date.fromisoformat(v)
    return v


class PsqlDB:
    def __init__(self, host="/tmp", port=5433, user="jdb", dbname="jdb_test"):
        self.args = ["psql", "-X", "-q", "-A", "-t", "-v", "ON_ERROR_STOP=1",
                     "-h", str(host), "-p", str(port), "-U", user, "-d", dbname]

    _proc = None

    def _start(self):
        import tempfile
        self._err = tempfile.TemporaryFile(mode="w+")
        self._proc = subprocess.Popen(self.args, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                      stderr=self._err, text=True, bufsize=1)
        self._proc.stdin.write("SET client_min_messages = warning;\n")

    roundtrips = 0

    def _run(self, sql: str) -> str:
        PsqlDB.roundtrips += 1
        if self._proc is None or self._proc.poll() is not None:
            self._start()
        marker = "__JDB_EOF__"
        sql = sql.rstrip()
        if not sql.endswith(";"):
            sql += ";"
        self._proc.stdin.write(sql + "\n\\echo " + marker + "\n")
        self._proc.stdin.flush()
        out = []
        while True:
            line = self._proc.stdout.readline()
            if line == "":  # psql terminato per errore (ON_ERROR_STOP)
                self._proc.wait()
                self._err.seek(0)
                err = self._err.read()[-3000:]
                self._proc = None
                raise RuntimeError(err.strip() + "\nSQL: " + sql[:1500])
            if line.rstrip("\n") == marker:
                return "".join(out)
            out.append(line)

    def q(self, sql: str, params: Any = None) -> list[dict]:
        s = render(sql, params).strip().rstrip(";")
        head = s.lstrip().upper()
        returns = head.startswith("SELECT") or head.startswith("WITH") or " RETURNING " in s.upper()
        if not returns:
            self._run(s + ";")
            return []
        if head.startswith("WITH") and re.search(r"\b(INSERT|UPDATE|DELETE)\b", s, re.I):
            # un WITH che modifica dati non può stare dentro un altro WITH: output CSV con intestazione
            import csv, io
            out = self._run("\\pset format csv\n\\pset tuples_only off\n" + s +
                            ";\n\\pset format unaligned\n\\pset tuples_only on\nSELECT 1 WHERE false;")
            rows = list(csv.DictReader(io.StringIO(out)))
            return [{k: (int(v) if v.lstrip("-").isdigit() else (None if v == "" else v)) for k, v in r.items()}
                    for r in rows]
        out = self._run(f"WITH __t AS ({s}) SELECT COALESCE(json_agg(__t), '[]') FROM __t;")
        rows = json.loads(out.strip() or "[]")
        return [{k: _conv(v) for k, v in r.items()} for r in rows]

    def one(self, sql, params=None):
        r = self.q(sql, params)
        return r[0] if r else None

    def val(self, sql, params=None):
        r = self.one(sql, params)
        return None if r is None else next(iter(r.values()))

    def exec(self, sql, params=None):
        self._run(render(sql, params).strip().rstrip(";") + ";")

    def exec_many(self, sql: str, rows: Sequence[Any]):
        if not rows:
            return
        stmts = [render(sql, r).strip().rstrip(";") + ";" for r in rows]
        for i in range(0, len(stmts), 500):
            self._run("\n".join(stmts[i:i + 500]))

    def run_script(self, sql: str):
        self._run(sql)

    def json(self, obj):
        return None if obj is None else _Json(obj)

    def binary(self, data: bytes):
        return data

    def commit(self):
        pass

    def rollback(self):
        pass

    def close(self):
        pass
