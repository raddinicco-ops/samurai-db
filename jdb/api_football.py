"""Client API-Football v3 con controllo del budget giornaliero."""
from __future__ import annotations

import datetime as dt
import gzip
import json
import logging
import time
from typing import Any, Iterator

import requests

from .db import source_id

log = logging.getLogger(__name__)


class ApiError(RuntimeError):
    pass


class BudgetExhausted(RuntimeError):
    pass


class ApiFootball:
    def __init__(self, db, settings, session: requests.Session | None = None):
        if not settings.api_key:
            raise SystemExit("API_FOOTBALL_KEY non impostata (vedi .env.example)")
        self.db = db
        self.s = settings
        self.session = session or requests.Session()
        self.session.headers.update({"x-apisports-key": settings.api_key})
        self.src = source_id(db, "api_football")
        self._last_call = 0.0
        self.calls_this_run = 0
        # oltre questo tempo non si avviano nuove richieste: il run si chiude in ordine prima
        # del limite di GitHub Actions e riprende al run successivo
        self.deadline = time.monotonic() + settings.run_time_limit_sec

    # -- budget -----------------------------------------------------------
    def used_today(self) -> int:
        v = self.db.val("SELECT requests FROM api_usage WHERE usage_date = (now() AT TIME ZONE 'UTC')::date "
                        "AND source_id = %s", (self.src,))
        return int(v or 0)

    def remaining(self, reserve: int = 0) -> int:
        return max(0, self.s.daily_budget - reserve - self.used_today())

    def _count(self, remaining_hdr: str | None) -> None:
        rem = int(remaining_hdr) if remaining_hdr and remaining_hdr.isdigit() else None
        self.db.exec("""INSERT INTO api_usage(usage_date, source_id, requests, last_remaining)
                        VALUES ((now() AT TIME ZONE 'UTC')::date, %s, 1, %s)
                        ON CONFLICT (usage_date, source_id) DO UPDATE
                        SET requests = api_usage.requests + 1,
                            last_remaining = COALESCE(EXCLUDED.last_remaining, api_usage.last_remaining)""",
                     (self.src, rem))
        self.db.commit()

    # -- chiamate ---------------------------------------------------------
    def get(self, endpoint: str, params: dict | None = None, reserve: int = 0) -> dict:
        params = params or {}
        if time.monotonic() > self.deadline:
            raise BudgetExhausted("tempo massimo del run raggiunto: si riprende al prossimo run")
        if self.remaining(reserve) <= 0:
            raise BudgetExhausted(f"budget giornaliero esaurito (riserva {reserve})")
        wait = self.s.min_interval_sec - (time.monotonic() - self._last_call)
        if wait > 0:
            time.sleep(wait)
        url = f"{self.s.api_base.rstrip('/')}/{endpoint.lstrip('/')}"
        for attempt in range(3):
            self._last_call = time.monotonic()
            try:
                r = self.session.get(url, params=params, timeout=40)
            except requests.RequestException as e:
                if attempt == 2:
                    raise ApiError(f"rete: {e}") from e
                time.sleep(5 * (attempt + 1))
                continue
            self._count(r.headers.get("x-ratelimit-requests-remaining"))
            self.calls_this_run += 1
            if r.status_code == 429:
                time.sleep(30)
                continue
            if r.status_code >= 500 and attempt < 2:
                time.sleep(10 * (attempt + 1))
                continue
            if r.status_code != 200:
                raise ApiError(f"HTTP {r.status_code} su {endpoint}: {r.text[:300]}")
            data = r.json()
            errors = data.get("errors")
            if errors:
                msg = json.dumps(errors, ensure_ascii=False)
                if isinstance(errors, dict) and ("requests" in errors or "token" in errors):
                    raise BudgetExhausted(msg)
                if isinstance(errors, dict) and "rateLimit" in errors and attempt < 2:
                    time.sleep(60)
                    continue
                raise ApiError(f"{endpoint} {params}: {msg}")
            if self.s.store_raw:
                self._store_raw(endpoint, params, data)
            return data
        raise ApiError(f"tentativi esauriti su {endpoint}")

    def get_all_pages(self, endpoint: str, params: dict, reserve: int = 0, max_pages: int = 50) -> Iterator[dict]:
        page = 1
        while page <= max_pages:
            p = dict(params)
            if page > 1:
                p["page"] = page
            data = self.get(endpoint, p, reserve=reserve)
            yield data
            paging = data.get("paging") or {}
            if int(paging.get("current", 1)) >= int(paging.get("total", 1)):
                break
            page += 1

    def _store_raw(self, endpoint: str, params: dict, data: dict) -> None:
        blob = gzip.compress(json.dumps(data, ensure_ascii=False).encode("utf-8"))
        self.db.exec("INSERT INTO raw_payloads(source_id, endpoint, params, payload_gz) VALUES (%s,%s,%s,%s)",
                     (self.src, endpoint, self.db.json(params), self.db.binary(blob)))
