"""Job di aggiornamento: scoperta competizioni, calendario, live, dettagli, backfill.

Tutto è guidato dallo stato del database: se un run salta (PC spento, cron
in ritardo) il run successivo recupera ciò che manca.
"""
from __future__ import annotations

import contextlib
import datetime as dt
import logging
import re
import time
import traceback

from . import ingest
from .api_football import ApiError, ApiFootball, BudgetExhausted
from .config import LEAGUE_NAME_PATTERNS, Settings
from .db import get_state, set_state, source_id

log = logging.getLogger(__name__)
UTC = dt.timezone.utc
FINAL = ("finished", "finished_aet", "finished_pen", "awarded", "walkover", "cancelled", "abandoned")


def now() -> dt.datetime:
    return dt.datetime.now(UTC)


def as_dt(v) -> dt.datetime | None:
    if v is None or isinstance(v, dt.datetime):
        return v
    return dt.datetime.fromisoformat(str(v))


class Job:
    """Registra ogni job in update_log (inizio, fine, richieste usate, esito)."""

    def __init__(self, db, api: ApiFootball | None, name: str):
        self.db, self.api, self.name = db, api, name
        self.rows = 0
        self.details: dict = {}
        self.status = "ok"
        self.message = None

    def __enter__(self):
        self.start_calls = self.api.calls_this_run if self.api else 0
        self.id = self.db.val("INSERT INTO update_log(job) VALUES (%s) RETURNING id", (self.name,))
        self.db.commit()
        return self

    def __exit__(self, et, ev, tb):
        if et is BudgetExhausted:
            self.status, self.message = "partial", f"budget: {ev}"
        elif et is not None:
            self.status, self.message = "error", "".join(traceback.format_exception_only(et, ev)).strip()[:2000]
            self.db.rollback()
            ingest.clear_cache(self.db)
        used = (self.api.calls_this_run if self.api else 0) - self.start_calls
        self.db.exec("""UPDATE update_log SET finished_at=now(), status=%s, requests_used=%s, rows_written=%s,
                        message=%s, details=%s WHERE id=%s""",
                     (self.status, used, self.rows, self.message, self.db.json(self.details or None), self.id))
        self.db.commit()
        if et is not None:
            log.warning("job %s: %s", self.name, self.message)
        return et in (BudgetExhausted, ApiError)  # questi errori non fermano gli altri job


class Sync:
    def __init__(self, db, settings: Settings, api: ApiFootball | None = None):
        self.db, self.s = db, settings
        self.api = api or ApiFootball(db, settings)
        self.src = source_id(db, "api_football")
        ingest.clear_cache(db)
        ingest.preload(db, self.src, "team", "player", "match", "venue", "coach", "season")

    # ------------------------------------------------------------------
    # 1. Scoperta competizioni e stagioni
    # ------------------------------------------------------------------
    def discover(self) -> None:
        with Job(self.db, self.api, "discover") as job:
            data = self.api.get("leagues", {"country": "Japan"})
            overrides = self.s.league_overrides()
            found: dict[str, list[int]] = {}
            for entry in data.get("response") or []:
                lg = entry.get("league") or {}
                code = None
                for c, ids in overrides.items():
                    if lg.get("id") in ids:
                        code = c
                if code is None and not overrides:
                    for c, pats in LEAGUE_NAME_PATTERNS.items():
                        if any(re.search(p, lg.get("name", ""), re.I) for p in pats):
                            code = c
                if code is None:
                    continue
                found.setdefault(code, []).append(lg["id"])
                for s in entry.get("seasons") or []:
                    if int(s["year"]) < self.s.backfill_from_year:
                        continue
                    ingest.upsert_season(self.db, self.src, code, lg, s)
                    job.rows += 1
            set_state(self.db, "leagues", found)
            job.details = {"leagues": found}
            self.db.commit()

    def blocked_seasons(self) -> list[int]:
        return [int(x) for x in (get_state(self.db, "plan_blocked") or {})]

    def _plan_error(self, e: Exception, season_ids) -> bool:
        """Il piano API non copre questa stagione: lo registriamo e non sprechiamo altre richieste."""
        if '"plan"' not in str(e):
            return False
        blocked = get_state(self.db, "plan_blocked") or {}
        for sid in season_ids:
            blocked[str(sid)] = str(e)[:300]
        set_state(self.db, "plan_blocked", blocked)
        self.db.commit()
        log.warning("stagioni %s non accessibili con il piano attuale: %s", list(season_ids), e)
        return True

    def _season_ext(self, season_id: int) -> tuple[int, int] | None:
        ext = self.db.val("SELECT external_id FROM external_ids WHERE entity_type='season' AND source_id=%s "
                          "AND entity_id=%s", (self.src, season_id))
        if not ext:
            return None
        lid, _, year = ext.partition(":")
        return int(lid), int(year)

    # ------------------------------------------------------------------
    # 2. Calendario/risultati di una stagione (1 richiesta per stagione)
    # ------------------------------------------------------------------
    def refresh_fixtures(self, season_id: int, reserve: int = 0) -> int:
        ext = self._season_ext(season_id)
        if not ext:
            return 0
        try:
            data = self.api.get("fixtures", {"league": ext[0], "season": ext[1]}, reserve=reserve)
        except ApiError as e:
            if self._plan_error(e, [season_id]):
                return 0
            raise
        n = 0
        for item in data.get("response") or []:
            ingest.upsert_fixture(self.db, self.src, item, season_id, self.s.stats_null_as_zero)
            n += 1
        set_state(self.db, f"fixtures_refreshed:{season_id}", now().isoformat())
        self.db.commit()
        return n

    # ------------------------------------------------------------------
    # 3. Dettagli completi (eventi, formazioni, statistiche) 20 partite/richiesta
    # ------------------------------------------------------------------
    def fetch_details(self, match_ids: list[int], reserve: int = 0) -> int:
        n = 0
        if not match_ids:
            return 0
        rows = self.db.q("""SELECT e.external_id, m.id, m.season_id FROM matches m
                            JOIN external_ids e ON e.entity_type='match' AND e.entity_id=m.id AND e.source_id=%s
                            WHERE m.id = ANY(%s)""", (self.src, list(match_ids)))
        season_of = {r["external_id"]: r["season_id"] for r in rows}
        ext_ids = list(season_of)
        for i in range(0, len(ext_ids), 20):
            chunk = ext_ids[i:i + 20]
            try:
                data = self.api.get("fixtures", {"ids": "-".join(chunk)}, reserve=reserve)
            except ApiError as e:
                if self._plan_error(e, {season_of[c] for c in chunk}):
                    continue
                raise
            for item in data.get("response") or []:
                sid = season_of.get(str(item["fixture"]["id"]))
                if sid:
                    ingest.upsert_fixture(self.db, self.src, item, sid, self.s.stats_null_as_zero)
                    n += 1
            self.db.commit()
        return n

    # ------------------------------------------------------------------
    # 4. Live: solo se ci sono partite in corso o appena iniziate (0 richieste altrimenti)
    # ------------------------------------------------------------------
    def live_candidates(self) -> list[int]:
        rows = self.db.q("""
            SELECT id FROM matches
            WHERE (status IN ('live_1h','halftime','live_2h','live_et','break_et','penalties','interrupted')
                   AND kickoff_utc > now() - interval '1 day')
               OR (status IN ('scheduled','tbd','suspended')
                   AND kickoff_utc BETWEEN now() - interval '200 minutes' AND now() + interval '75 minutes')
               OR (status IN ('finished','finished_aet','finished_pen')
                   AND kickoff_utc > now() - interval '6 hours'
                   AND (details_fetched_at IS NULL OR details_fetched_at < kickoff_utc + interval '150 minutes'))
            ORDER BY kickoff_utc LIMIT 60""")
        return [int(r["id"]) for r in rows]

    def settle_bets(self) -> None:
        """Aggiorna l'esito delle giocate del bet history (nessuna richiesta API)."""
        from .bets import settle_all
        try:
            settle_all(self.db)
        except Exception as e:  # il bet history non deve mai bloccare gli aggiornamenti
            log.warning("bet history: %s", e)
            self.db.rollback()

    def notify(self, value: bool = False) -> None:
        """Notifiche Telegram (se configurate): formazioni, esiti delle giocate, giocate di valore."""
        from .telegram import Telegram, notify_bets, notify_lineups, notify_value
        tg = Telegram()
        if not tg.enabled:
            return
        for fn in (notify_lineups, notify_bets) + ((notify_value,) if value else ()):
            try:
                fn(self.db, tg)
            except Exception as e:   # Telegram non deve mai bloccare gli aggiornamenti
                log.warning("telegram %s: %s", fn.__name__, e)
                self.db.rollback()

    def live(self) -> None:
        ids = self.live_candidates()
        if not ids:
            log.info("live: nessuna partita in corso")
            return
        with Job(self.db, self.api, "live") as job:
            job.rows = self.fetch_details(ids, reserve=0)
            job.details = {"matches": len(ids)}
        self.settle_bets()
        self.notify()

    def live_reserve(self) -> int:
        """Richieste da tenere da parte per il live di oggi (giorno UTC = finestra JST intera)."""
        n = self.db.val("""SELECT COUNT(DISTINCT date_trunc('hour', kickoff_utc)) FROM matches
                           WHERE status IN ('scheduled','tbd') AND kickoff_utc > now()
                             AND kickoff_utc < date_trunc('day', now() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC' + interval '1 day'""")
        return min(self.s.live_reserve, int(n or 0) * 9)

    # ------------------------------------------------------------------
    # 5. Manutenzione completa (cron ogni poche ore, o all'avvio del PC)
    # ------------------------------------------------------------------
    def current_seasons(self) -> list[int]:
        return [int(r["id"]) for r in self.db.q(
            """SELECT id FROM seasons WHERE is_current
               OR (start_date <= current_date + 30 AND end_date >= current_date - 7) ORDER BY id""")]

    def refresh_current(self, reserve: int) -> None:
        with Job(self.db, self.api, "fixtures_current") as job:
            for sid in self.current_seasons():
                if sid in self.blocked_seasons():
                    continue
                last = get_state(self.db, f"fixtures_refreshed:{sid}")
                if last and now() - as_dt(last) < dt.timedelta(hours=self.s.fixtures_refresh_hours):
                    continue
                job.rows += self.refresh_fixtures(sid, reserve=reserve)

    def due_details(self, limit: int) -> list[int]:
        """Partite finite senza dettagli; prima le recenti. Salta stagioni in cui la fonte
        dichiara di non avere né eventi né formazioni né statistiche."""
        rows = self.db.q("""
            SELECT m.id FROM matches m JOIN seasons s ON s.id = m.season_id
            WHERE m.status IN ('finished','finished_aet','finished_pen')
              AND (m.details_fetched_at IS NULL
                   OR (m.kickoff_utc > now() - interval '4 days'
                       AND m.details_fetched_at < m.kickoff_utc + interval '6 hours'
                       AND m.details_fetched_at < now() - interval '3 hours'))
              AND NOT (COALESCE((s.coverage->'fixtures'->>'events')::boolean, true) = false
                   AND COALESCE((s.coverage->'fixtures'->>'lineups')::boolean, true) = false
                   AND COALESCE((s.coverage->'fixtures'->>'statistics_fixtures')::boolean, true) = false)
              AND NOT (m.season_id = ANY(%s))
            ORDER BY m.kickoff_utc DESC LIMIT %s""", (self.blocked_seasons() or [0], limit))
        return [int(r["id"]) for r in rows]

    def details_job(self, reserve: int, max_requests: int | None = None) -> None:
        with Job(self.db, self.api, "details") as job:
            budget = self.api.remaining(reserve)
            if max_requests is not None:
                budget = min(budget, max_requests)
            ids = self.due_details(limit=budget * 20)
            job.details = {"queued": len(ids)}
            job.rows = self.fetch_details(ids, reserve=reserve)

    def standings_job(self, reserve: int) -> None:
        with Job(self.db, self.api, "standings") as job:
            for sid in self.current_seasons():
                kind = self.db.val("SELECT c.kind FROM seasons s JOIN competitions c ON c.id=s.competition_id "
                                   "WHERE s.id=%s", (sid,))
                if kind != "league":
                    continue
                last_fin = self.db.val("SELECT max(updated_at) FROM matches WHERE season_id=%s AND status IN "
                                       "('finished','finished_aet','finished_pen','awarded')", (sid,))
                last_snap = get_state(self.db, f"standings_at:{sid}")
                if last_fin is None:
                    continue
                last_fin = as_dt(last_fin)
                if last_snap and as_dt(last_snap) > last_fin:
                    continue
                ext = self._season_ext(sid)
                data = self.api.get("standings", {"league": ext[0], "season": ext[1]}, reserve=reserve)
                job.rows += ingest.ingest_standings(self.db, self.src, sid, data, now().date())
                set_state(self.db, f"standings_at:{sid}", now().isoformat())
                self.db.commit()

    def _upcoming_dates(self, days: int = 2) -> list[tuple[int, dt.date]]:
        rows = self.db.q("""SELECT DISTINCT season_id, (kickoff_utc AT TIME ZONE 'Asia/Tokyo')::date AS d FROM matches
                            WHERE status IN ('scheduled','tbd') AND kickoff_utc BETWEEN now() AND now() + %s * interval '1 day'
                            ORDER BY d""", (days,))
        return [(int(r["season_id"]), r["d"] if isinstance(r["d"], dt.date) else dt.date.fromisoformat(r["d"]))
                for r in rows]

    def odds_job(self, reserve: int) -> None:
        if not self.s.odds_enabled:
            return
        with Job(self.db, self.api, "odds") as job:
            for sid, d in self._upcoming_dates(2):
                key = f"odds_at:{sid}:{d}"
                last = get_state(self.db, key)
                if last and now() - as_dt(last) < dt.timedelta(hours=10):
                    continue
                ext = self._season_ext(sid)
                if not ext:
                    continue
                for page in self.api.get_all_pages("odds", {"league": ext[0], "season": ext[1], "date": d.isoformat(),
                                                            "timezone": "Asia/Tokyo"}, reserve=reserve, max_pages=5):
                    job.rows += ingest.ingest_odds(self.db, self.src, page)
                set_state(self.db, key, now().isoformat())
                self.db.commit()

    def injuries_job(self, reserve: int) -> None:
        if not self.s.injuries_enabled:
            return
        with Job(self.db, self.api, "injuries") as job:
            for sid, d in self._upcoming_dates(2):
                key = f"injuries_at:{sid}:{d}"
                if get_state(self.db, key):
                    continue
                ext = self._season_ext(sid)
                if not ext:
                    continue
                data = self.api.get("injuries", {"league": ext[0], "season": ext[1], "date": d.isoformat(),
                                                 "timezone": "Asia/Tokyo"}, reserve=reserve)
                job.rows += ingest.ingest_injuries(self.db, self.src, data)
                set_state(self.db, key, now().isoformat())
                self.db.commit()

    def transfers_job(self, reserve: int) -> None:
        if not self.s.transfers_enabled:
            return
        with Job(self.db, self.api, "transfers") as job:
            teams = self.db.q("""SELECT DISTINCT e.external_id, t.id FROM season_teams st
                                 JOIN teams t ON t.id = st.team_id
                                 JOIN external_ids e ON e.entity_type='team' AND e.entity_id=t.id AND e.source_id=%s
                                 WHERE st.season_id = ANY(%s) ORDER BY t.id""", (self.src, self.current_seasons()))
            if not teams:
                return
            cursor = int(get_state(self.db, "transfers_cursor", 0))
            for k in range(min(self.s.transfers_per_run, len(teams))):
                t = teams[(cursor + k) % len(teams)]
                data = self.api.get("transfers", {"team": t["external_id"]}, reserve=reserve)
                job.rows += ingest.ingest_transfers(self.db, self.src, data)
                set_state(self.db, "transfers_cursor", (cursor + k + 1) % len(teams))
                self.db.commit()

    def backfill_job(self, reserve: int) -> None:
        """Carica il calendario delle stagioni passate non ancora caricate (le più recenti prima).
        I dettagli vengono poi presi dal details_job con il budget avanzato."""
        with Job(self.db, self.api, "backfill") as job:
            seasons = self.db.q("SELECT id, label FROM seasons ORDER BY start_date DESC NULLS LAST, id DESC")
            loaded = []
            for s in seasons:
                if get_state(self.db, f"fixtures_refreshed:{s['id']}") or int(s["id"]) in self.blocked_seasons():
                    continue
                if self.api.remaining(reserve) <= 2:
                    break
                job.rows += self.refresh_fixtures(int(s["id"]), reserve=reserve)
                loaded.append(s["label"])
            job.details = {"loaded": loaded}

    def news_job(self, session=None) -> None:
        """Notizie (Google News RSS): al massimo ogni 3 ore, non usa richieste API-Football."""
        if not self.s.news_enabled:
            return
        last = get_state(self.db, "news_at")
        if last and now() - as_dt(last) < dt.timedelta(hours=2, minutes=50):
            return
        from .news import fetch_news
        with Job(self.db, None, "news") as job:
            try:
                job.rows = fetch_news(self.db, session)
            except Exception as e:      # le notizie non devono mai bloccare l'aggiornamento dei dati
                job.status, job.message = "partial", str(e)[:500]
                self.db.rollback()
            set_state(self.db, "news_at", now().isoformat())
            self.db.commit()

    def half_stats_job(self, reserve: int, max_requests: int = 30) -> None:
        """Statistiche per tempo (corner del 1° e 2° tempo) delle partite finite negli ultimi 10 giorni.
        1 richiesta per partita. Se la fonte non le fornisce per 10 partite di fila si smette di chiederle."""
        if not self.s.half_stats_enabled or get_state(self.db, "half_stats_unsupported"):
            return
        rows = self.db.q("""
            SELECT m.id, e.external_id FROM matches m
            JOIN external_ids e ON e.entity_type='match' AND e.entity_id=m.id AND e.source_id=%s
            WHERE m.status IN ('finished','finished_aet','finished_pen') AND m.has_team_stats
              AND m.kickoff_utc > now() - interval '10 days'
              AND NOT EXISTS (SELECT 1 FROM team_match_stats t WHERE t.match_id=m.id AND t.period='1H')
            ORDER BY m.kickoff_utc DESC LIMIT %s""", (self.src, max_requests))
        tried = set(get_state(self.db, "half_stats_tried") or [])
        rows = [r for r in rows if str(r["id"]) not in tried]
        if not rows:
            return
        with Job(self.db, self.api, "half_stats") as job:
            misses = int(get_state(self.db, "half_stats_misses") or 0)
            for r in rows:
                data = self.api.get("fixtures/statistics", {"fixture": r["external_id"], "half": "true"},
                                    reserve=reserve)
                n = ingest.ingest_half_stats(self.db, self.src, int(r["id"]), data, self.s.stats_null_as_zero)
                job.rows += n
                tried.add(str(r["id"]))
                misses = 0 if n else misses + 1
                if misses >= 10:
                    set_state(self.db, "half_stats_unsupported", True)
                    job.message = "la fonte non fornisce statistiche per tempo: richieste sospese"
                    break
                self.db.commit()
            set_state(self.db, "half_stats_misses", misses)
            set_state(self.db, "half_stats_tried", sorted(tried, key=int)[-500:])
            self.db.commit()

    def tipsters_job(self, session=None) -> None:
        """Pronostici di J-pred e del nostro modello: al massimo ogni 6 ore. Nessuna richiesta API-Football."""
        if not self.s.tipsters_enabled:
            return
        from . import tipsters as T
        last = get_state(self.db, "tipsters_at")
        if not (last and now() - as_dt(last) < dt.timedelta(hours=5, minutes=50)):
            with Job(self.db, None, "tipsters") as job:
                msgs = []
                try:
                    st = T.fetch_jpred(self.db, session)
                    job.rows += st.get("salvati", 0)
                    if st.get("non_collegati"):
                        msgs.append("J-pred non collegati: " + ", ".join(st["non_collegati"][:8]))
                except Exception as e:      # un sito esterno non deve mai bloccare l'aggiornamento
                    self.db.rollback()
                    msgs.append(f"J-pred: {e}"[:300])
                try:
                    job.rows += T.save_model_picks(self.db)
                except ImportError:
                    msgs.append("modello non installato in questo ambiente")
                except Exception as e:
                    self.db.rollback()
                    msgs.append(f"modello: {e}"[:300])
                if msgs:
                    job.status, job.message = "partial", " | ".join(msgs)[:500]
                set_state(self.db, "tipsters_at", now().isoformat())
                self.db.commit()
        T.settle_picks(self.db)

    def prune(self) -> None:
        self.db.exec("DELETE FROM raw_payloads WHERE fetched_at < now() - %s * interval '1 day'",
                     (self.s.raw_retention_days,))
        self.db.exec("DELETE FROM update_log WHERE started_at < now() - interval '180 days'")
        self.db.commit()

    def auto(self) -> None:
        """Ciclo completo, in ordine di priorità. Ogni passo rispetta il budget giornaliero."""
        self.db.exec("""UPDATE update_log SET status='error', finished_at=now(),
                          message=COALESCE(message, 'interrotto (tempo massimo del run superato)')
                        WHERE status='running' AND started_at < now() - interval '40 minutes'""")
        self.db.commit()
        if not get_state(self.db, "leagues"):
            self.discover()
        self.live()
        r = self.live_reserve()
        self.refresh_current(r)
        self.details_job(r, max_requests=10)        # prima i dettagli recenti
        self.standings_job(r)
        self.odds_job(r)
        self.injuries_job(r)
        self.transfers_job(r)
        self.backfill_job(r)                        # poi lo storico
        self.details_job(r)                         # e i dettagli storici con quel che resta
        self.half_stats_job(r)
        self.news_job()
        self.tipsters_job()
        self.settle_bets()
        self.notify(value=True)
        self.prune()
