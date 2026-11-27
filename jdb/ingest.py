"""Trasformazione dei dati API-Football nel modello relazionale + riconciliazione ID.

Principio: ciò che la fonte non fornisce resta NULL. Nessun valore inventato.
"""
from __future__ import annotations

import datetime as dt
import re
import unicodedata
from typing import Any

# ---------------------------------------------------------------------------
# Normalizzazione nomi e riconciliazione
# ---------------------------------------------------------------------------
_STOP = {"fc", "sc", "cf", "afc"}


def norm_name(name: str | None) -> str:
    if not name:
        return ""
    s = unicodedata.normalize("NFKD", name)
    s = "".join(ch for ch in s if not unicodedata.combining(ch)).lower()
    s = re.sub(r"[^a-z0-9぀-ヿ一-鿿 ]+", " ", s)
    toks = [t for t in s.split() if t not in _STOP]
    return "".join(toks)


# Cache per run: ogni comando al database da GitHub (USA) a Neon (Europa) costa ~0,1 s,
# quindi gli ID già noti si tengono in memoria invece di richiederli ogni volta.
class _Cache:
    def __init__(self):
        self.ext: dict[tuple, int] = {}          # (src, tipo, id esterno) -> id interno
        self.preloaded: set[tuple] = set()       # (src, tipo) caricati per intero
        self.done: set[tuple] = set()            # operazioni già fatte in questo run


def cache(db) -> _Cache:
    c = getattr(db, "_jdb_cache", None)
    if c is None:
        c = _Cache()
        db._jdb_cache = c
    return c


def clear_cache(db) -> None:
    db._jdb_cache = _Cache()


def preload(db, src: int, *entity_types: str) -> None:
    """Carica in memoria con UNA query tutti gli ID esterni di questi tipi."""
    c = cache(db)
    todo = [t for t in entity_types if (src, t) not in c.preloaded]
    if not todo:
        return
    for r in db.q("SELECT entity_type, external_id, entity_id FROM external_ids WHERE source_id=%s "
                  "AND entity_type = ANY(%s)", (src, todo)):
        c.ext[(src, r["entity_type"], str(r["external_id"]))] = int(r["entity_id"])
    c.preloaded.update((src, t) for t in todo)


def find_external(db, entity_type: str, src: int, ext_id) -> int | None:
    if ext_id is None:
        return None
    c = cache(db)
    key = (src, entity_type, str(ext_id))
    if key in c.ext:
        return c.ext[key]
    if (src, entity_type) in c.preloaded:
        return None
    v = db.val("SELECT entity_id FROM external_ids WHERE source_id=%s AND entity_type=%s AND external_id=%s",
               (src, entity_type, str(ext_id)))
    if v is not None:
        c.ext[key] = int(v)
    return None if v is None else int(v)


def link_external(db, entity_type: str, entity_id: int, src: int, ext_id) -> None:
    if ext_id is None:
        return
    db.exec("""INSERT INTO external_ids(entity_type, entity_id, source_id, external_id)
               VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
            (entity_type, entity_id, src, str(ext_id)))
    cache(db).ext[(src, entity_type, str(ext_id))] = entity_id


def add_alias(db, entity_type: str, entity_id: int, raw: str | None, src: int | None = None) -> None:
    n = norm_name(raw)
    if not n:
        return
    key = ("alias", entity_type, entity_id, n)
    c = cache(db)
    if key in c.done:
        return
    db.exec("""INSERT INTO name_aliases(entity_type, entity_id, alias_norm, alias_raw, source_id)
               VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""", (entity_type, entity_id, n, raw, src))
    c.done.add(key)


def _create_with_ext(db, table: str, cols: tuple, vals: tuple, entity_type: str, src: int, ext_id,
                     alias: str | None = None) -> int:
    """Crea entità + ID esterno + alias in un solo comando (un solo viaggio verso il database)."""
    ph = ", ".join(["%s"] * len(cols))
    n = norm_name(alias) if alias else ""
    sql = (f"WITH ins AS (INSERT INTO {table}({', '.join(cols)}) VALUES ({ph}) RETURNING id), "
           f"ext AS (INSERT INTO external_ids(entity_type, entity_id, source_id, external_id) "
           f"SELECT %s, id, %s, %s FROM ins ON CONFLICT DO NOTHING)")
    params = [*vals, entity_type, src, str(ext_id)]
    if n:
        sql += (", al AS (INSERT INTO name_aliases(entity_type, entity_id, alias_norm, alias_raw, source_id) "
                "SELECT %s, id, %s, %s, %s FROM ins ON CONFLICT DO NOTHING)")
        params += [entity_type, n, alias, src]
    sql += " SELECT id FROM ins"
    new_id = int(db.val(sql, params))
    c = cache(db)
    c.ext[(src, entity_type, str(ext_id))] = new_id
    if n:
        c.done.add(("alias", entity_type, new_id, n))
    return new_id


def find_by_alias(db, entity_type: str, raw: str | None) -> int | None:
    """Restituisce l'entità solo se il nome normalizzato è univoco (mai indovinare tra omonimi)."""
    n = norm_name(raw)
    if not n:
        return None
    rows = db.q("SELECT DISTINCT entity_id FROM name_aliases WHERE entity_type=%s AND alias_norm=%s",
                (entity_type, n))
    return int(rows[0]["entity_id"]) if len(rows) == 1 else None


# ---------------------------------------------------------------------------
# Anagrafiche
# ---------------------------------------------------------------------------
def upsert_team(db, src: int, t: dict) -> int | None:
    if not t or t.get("id") is None:
        return None
    tid = find_external(db, "team", src, t["id"])
    if tid is None:
        return _create_with_ext(db, "teams", ("name", "logo_url"), (t.get("name") or f"team {t['id']}", t.get("logo")),
                                "team", src, t["id"], t.get("name"))
    c = cache(db)
    if ("team_upd", tid) not in c.done and t.get("name"):
        db.exec("UPDATE teams SET name=COALESCE(%s,name), logo_url=COALESCE(%s,logo_url), updated_at=now() WHERE id=%s",
                (t.get("name"), t.get("logo"), tid))
        add_alias(db, "team", tid, t.get("name"), src)
        c.done.add(("team_upd", tid))
    return tid


def upsert_venue(db, src: int, v: dict | None) -> int | None:
    if not v or not v.get("name"):
        return None
    c = cache(db)
    key = ("venue_name", norm_name(v["name"]))
    if not v.get("id") and key in c.ext:
        return c.ext[key]
    vid = find_external(db, "venue", src, v.get("id")) if v.get("id") else None
    if vid is None and not v.get("id"):
        vid = find_by_alias(db, "venue", v["name"])
    if vid is None:
        if v.get("id"):
            return _create_with_ext(db, "venues", ("name", "city"), (v["name"], v.get("city")), "venue", src,
                                    v["id"], v["name"])
        vid = int(db.val("INSERT INTO venues(name, city) VALUES (%s,%s) RETURNING id", (v["name"], v.get("city"))))
    elif ("venue_upd", vid) not in c.done:
        db.exec("UPDATE venues SET city=COALESCE(%s, city) WHERE id=%s", (v.get("city"), vid))
        c.done.add(("venue_upd", vid))
    add_alias(db, "venue", vid, v["name"], src)
    if not v.get("id"):
        c.ext[key] = vid
    return vid


def upsert_referee(db, src: int, raw: str | None) -> int | None:
    """API-Football fornisce l'arbitro come testo 'Nome Cognome, Nazione' senza ID."""
    if not raw or not raw.strip():
        return None
    name, _, nat = raw.partition(",")
    name = name.strip()
    c = cache(db)
    key = ("referee_name", norm_name(name))
    if key in c.ext:
        return c.ext[key]
    rid = find_by_alias(db, "referee", name)
    if rid is None:
        rid = int(db.val("INSERT INTO referees(name, nationality) VALUES (%s,%s) RETURNING id",
                         (name, nat.strip() or None)))
        add_alias(db, "referee", rid, name, src)
    c.ext[key] = rid
    return rid


def upsert_player(db, src: int, p: dict) -> int | None:
    if not p or p.get("id") is None:
        return None
    pid = find_external(db, "player", src, p["id"])
    if pid is None:
        return _create_with_ext(db, "players", ("name", "photo_url"),
                                (p.get("name") or f"player {p['id']}", p.get("photo")), "player", src, p["id"],
                                p.get("name"))
    return pid


def upsert_coach(db, src: int, c: dict | None) -> int | None:
    if not c or c.get("id") is None:
        return None
    cid = find_external(db, "coach", src, c["id"])
    if cid is None:
        cid = _create_with_ext(db, "coaches", ("name", "photo_url"), (c.get("name") or f"coach {c['id']}", c.get("photo")),
                               "coach", src, c["id"])
    return cid


# ---------------------------------------------------------------------------
# Competizioni / stagioni
# ---------------------------------------------------------------------------
def _d(s: str | None) -> dt.date | None:
    try:
        return dt.date.fromisoformat(s) if s else None
    except ValueError:
        return None


def season_label(year: int, start: dt.date | None, end: dt.date | None, league_name: str) -> str:
    if "100 year vision" in league_name.lower():
        return f"{year} speciale"
    if start and end and end.year > start.year:
        return f"{start.year}/{str(end.year)[2:]}"
    return str(year)


def upsert_season(db, src: int, competition_code: str, league: dict, s: dict) -> int:
    comp_id = int(db.val("SELECT id FROM competitions WHERE code=%s", (competition_code,)))
    start, end = _d(s.get("start")), _d(s.get("end"))
    label = season_label(int(s["year"]), start, end, league.get("name", ""))
    ext = f"{league['id']}:{s['year']}"
    sid = find_external(db, "season", src, ext)
    fmt = "Torneo speciale di transizione verso il calendario autunno-primavera" \
        if "100 year vision" in league.get("name", "").lower() else None
    if sid is None:
        sid = db.val("SELECT id FROM seasons WHERE competition_id=%s AND label=%s", (comp_id, label))
    if sid is None:
        sid = int(db.val("""INSERT INTO seasons(competition_id,label,source_year,source_league_name,start_date,end_date,
                                                is_current,format_notes,coverage)
                            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
                         (comp_id, label, s["year"], league.get("name"), start, end, bool(s.get("current")),
                          fmt, db.json(s.get("coverage")))))
    else:
        sid = int(sid)
        db.exec("""UPDATE seasons SET start_date=%s, end_date=%s, is_current=%s, coverage=%s,
                          source_year=%s, source_league_name=%s, format_notes=COALESCE(format_notes,%s) WHERE id=%s""",
                (start, end, bool(s.get("current")), db.json(s.get("coverage")), s["year"], league.get("name"), fmt, sid))
    link_external(db, "season", sid, src, ext)
    return sid


# ---------------------------------------------------------------------------
# Partite
# ---------------------------------------------------------------------------
STATUS_MAP = {
    "TBD": "tbd", "NS": "scheduled", "1H": "live_1h", "HT": "halftime", "2H": "live_2h",
    "ET": "live_et", "BT": "break_et", "P": "penalties", "SUSP": "suspended", "INT": "interrupted",
    "FT": "finished", "AET": "finished_aet", "PEN": "finished_pen", "PST": "postponed",
    "CANC": "cancelled", "ABD": "abandoned", "AWD": "awarded", "WO": "walkover", "LIVE": "live_2h",
}
FINISHED = ("finished", "finished_aet", "finished_pen")
LIVE = ("live_1h", "halftime", "live_2h", "live_et", "break_et", "penalties", "interrupted")


def parse_round(r: str | None) -> tuple[str | None, int | None]:
    if not r:
        return None, None
    if " - " in r:
        stage, _, rest = r.rpartition(" - ")
        m = re.fullmatch(r"\d+", rest.strip())
        if m:
            return stage.strip(), int(rest)
        return r.strip(), None
    return r.strip(), None


def _ts(s: str | None) -> dt.datetime | None:
    if not s:
        return None
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00")).astimezone(dt.timezone.utc)


def upsert_fixture(db, src: int, item: dict, season_id: int, null_as_zero: bool = True) -> int:
    fx, teams, score, goals = item["fixture"], item["teams"], item.get("score") or {}, item.get("goals") or {}
    st = fx.get("status") or {}
    status = STATUS_MAP.get(st.get("short") or "", "scheduled")
    home_id = upsert_team(db, src, teams["home"])
    away_id = upsert_team(db, src, teams["away"])
    c = cache(db)
    for tid in (home_id, away_id):
        if ("st", season_id, tid) not in c.done:
            db.exec("INSERT INTO season_teams(season_id, team_id) VALUES (%s,%s) ON CONFLICT DO NOTHING",
                    (season_id, tid))
            c.done.add(("st", season_id, tid))
    venue_id = upsert_venue(db, src, fx.get("venue"))
    ref_id = upsert_referee(db, src, fx.get("referee"))
    stage, rnd = parse_round((item.get("league") or {}).get("round"))
    winner = home_id if teams["home"].get("winner") is True else away_id if teams["away"].get("winner") is True else None

    def sc(part, side):
        return (score.get(part) or {}).get(side)

    awarded = status in ("awarded", "walkover")
    # recupero: API-Football lo espone (status.extra) solo durante/alla fine del tempo in corso
    extra = st.get("extra")
    row = dict(season_id=season_id, stage=stage, round_label=(item.get("league") or {}).get("round"),
               round_number=rnd, kickoff_utc=_ts(fx.get("date")), venue_id=venue_id, referee_id=ref_id,
               home=home_id, away=away_id, status=status, status_source=st.get("short"), elapsed=st.get("elapsed"),
               hg=goals.get("home"), ag=goals.get("away"), hth=sc("halftime", "home"), hta=sc("halftime", "away"),
               fth=sc("fulltime", "home"), fta=sc("fulltime", "away"), eth=sc("extratime", "home"),
               eta=sc("extratime", "away"), ph=sc("penalty", "home"), pa=sc("penalty", "away"),
               winner=winner, awarded=awarded,
               x1=extra if st.get("short") == "HT" else None,
               x2=extra if st.get("short") in ("FT", "AET", "PEN") else None)
    mid = find_external(db, "match", src, fx["id"])
    if mid is None:
        row["src"], row["ext"] = src, str(fx["id"])
        mid = int(db.val("""
            WITH ins AS (INSERT INTO matches(season_id, stage, round_label, round_number, kickoff_utc, venue_id, referee_id,
                home_team_id, away_team_id, status, status_source, elapsed, home_goals, away_goals, ht_home, ht_away,
                ft_home, ft_away, et_home, et_away, pen_home, pen_away, winner_team_id, awarded,
                added_time_1h, added_time_2h)
            VALUES (%(season_id)s, %(stage)s, %(round_label)s, %(round_number)s, %(kickoff_utc)s, %(venue_id)s,
                %(referee_id)s, %(home)s, %(away)s, %(status)s, %(status_source)s, %(elapsed)s, %(hg)s, %(ag)s,
                %(hth)s, %(hta)s, %(fth)s, %(fta)s, %(eth)s, %(eta)s, %(ph)s, %(pa)s, %(winner)s, %(awarded)s,
                %(x1)s, %(x2)s)
            RETURNING id),
            ext AS (INSERT INTO external_ids(entity_type, entity_id, source_id, external_id)
                    SELECT 'match', id, %(src)s, %(ext)s FROM ins ON CONFLICT DO NOTHING)
            SELECT id FROM ins""", row))
        cache(db).ext[(src, "match", str(fx["id"]))] = mid
    else:
        row["id"] = mid
        db.exec("""
            UPDATE matches SET season_id=%(season_id)s, stage=%(stage)s, round_label=%(round_label)s,
                round_number=%(round_number)s, kickoff_utc=%(kickoff_utc)s, venue_id=COALESCE(%(venue_id)s, venue_id),
                referee_id=COALESCE(%(referee_id)s, referee_id), home_team_id=%(home)s, away_team_id=%(away)s,
                status=%(status)s, status_source=%(status_source)s, elapsed=%(elapsed)s,
                home_goals=%(hg)s, away_goals=%(ag)s, ht_home=%(hth)s, ht_away=%(hta)s, ft_home=%(fth)s,
                ft_away=%(fta)s, et_home=%(eth)s, et_away=%(eta)s, pen_home=%(ph)s, pen_away=%(pa)s,
                winner_team_id=%(winner)s, awarded=%(awarded)s,
                added_time_1h=COALESCE(%(x1)s, added_time_1h), added_time_2h=COALESCE(%(x2)s, added_time_2h),
                updated_at=now()
            WHERE id=%(id)s""", row)
    if any(k in item for k in ("events", "lineups", "statistics", "players")):
        ingest_details(db, src, mid, item, {teams["home"]["id"]: home_id, teams["away"]["id"]: away_id},
                       null_as_zero=null_as_zero)
    return mid


# ---------------------------------------------------------------------------
# Dettagli partita
# ---------------------------------------------------------------------------
STAT_MAP = {
    "shots on goal": "shots_on_target", "shots off goal": "shots_off_target", "total shots": "shots_total",
    "blocked shots": "shots_blocked", "shots insidebox": "shots_inside_box", "shots outsidebox": "shots_outside_box",
    "fouls": "fouls", "corner kicks": "corners", "offsides": "offsides", "ball possession": "possession_pct",
    "yellow cards": "yellow_cards", "red cards": "red_cards", "goalkeeper saves": "saves",
    "total passes": "passes_total", "passes accurate": "passes_accurate", "passes %": "passes_pct",
    "expected_goals": "xg", "goals_prevented": "goals_prevented", "big chances": "big_chances",
    "big chances missed": "big_chances_missed", "free kicks": "free_kicks",
}
COUNT_COLS = {"shots_on_target", "shots_off_target", "shots_total", "shots_blocked", "shots_inside_box",
              "shots_outside_box", "fouls", "corners", "offsides", "yellow_cards", "red_cards", "saves"}
STAT_COLS = list(dict.fromkeys(STAT_MAP.values()))


def _num(v):
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return v
    s = str(v).strip().rstrip("%")
    try:
        return float(s) if "." in s else int(s)
    except ValueError:
        return None


def upsert_team_stats(db, src: int, match_id: int, tid: int, stats: list, period: str, null_as_zero: bool) -> bool:
    """Salva un blocco di statistiche di squadra (FT, 1H o 2H). False se il blocco è vuoto."""
    vals: dict[str, Any] = {c: None for c in STAT_COLS}
    extra = {}
    for st in stats or []:
        key = (st.get("type") or "").strip().lower()
        col = STAT_MAP.get(key)
        if col:
            vals[col] = _num(st.get("value"))
        else:
            extra[st.get("type")] = st.get("value")
    if sum(v is not None for v in vals.values()) == 0:
        return False
    if null_as_zero and vals.get("shots_total") is not None:
        # convenzione della fonte: conteggio assente = 0 quando il blocco statistico esiste
        for c in COUNT_COLS:
            if vals[c] is None:
                vals[c] = 0
        extra["_null_as_zero"] = True
    cols = ", ".join(STAT_COLS)
    ph = ", ".join(["%s"] * len(STAT_COLS))
    upd = ", ".join(f"{c}=EXCLUDED.{c}" for c in STAT_COLS)
    db.exec(f"""INSERT INTO team_match_stats(match_id, team_id, period, {cols}, extra, source_id)
                VALUES (%s,%s,%s,{ph},%s,%s)
                ON CONFLICT (match_id, team_id, period) DO UPDATE SET {upd}, extra=EXCLUDED.extra""",
            (match_id, tid, period, *[vals[c] for c in STAT_COLS], db.json(extra or None), src))
    return True


def _half_of(key: str) -> str | None:
    k = key.lower()
    if "1h" in k or "first" in k or k.endswith("_1") or "1st" in k:
        return "1H"
    if "2h" in k or "second" in k or k.endswith("_2") or "2nd" in k:
        return "2H"
    return None


def ingest_half_stats(db, src: int, match_id: int, payload: dict, null_as_zero: bool = True) -> int:
    """Statistiche per tempo (fixtures/statistics con half=true). Accetta le varianti di formato note:
    chiavi separate per tempo (es. 'statistics_1h') oppure un dizionario {'1h': [...], '2h': [...]}."""
    n = 0
    for block in payload.get("response") or []:
        ext = (block.get("team") or {}).get("id")
        tid = find_external(db, "team", src, ext) if ext is not None else None
        if tid is None:
            continue
        parts = []
        for k, v in block.items():
            if k in ("team",):
                continue
            if isinstance(v, dict):
                parts += [(kk, vv) for kk, vv in v.items() if isinstance(vv, list)]
            elif isinstance(v, list) and k != "statistics":
                parts.append((k, v))
        for k, v in parts:
            period = _half_of(k)
            if period and upsert_team_stats(db, src, match_id, tid, v, period, null_as_zero):
                n += 1
    return n


def ingest_details(db, src: int, match_id: int, item: dict, team_map: dict, null_as_zero: bool = True) -> None:
    def team(ext):
        return team_map.get(ext) if ext in team_map else upsert_team(db, src, {"id": ext})

    flags = {}
    # --- eventi (si riscrivono interamente: durante il live cambiano) ---
    if "events" in item:
        evs = item.get("events") or []
        db.exec("DELETE FROM match_events WHERE match_id=%s", (match_id,))
        rows = []
        for i, e in enumerate(evs):
            kind = {"goal": "goal", "card": "card", "subst": "subst", "var": "var"}.get((e.get("type") or "").lower(), "other")
            t = (e.get("team") or {}).get("id")
            rows.append((match_id, i + 1, team(t) if t else None,
                         upsert_player(db, src, e.get("player") or {}),
                         upsert_player(db, src, e.get("assist") or {}),
                         (e.get("time") or {}).get("elapsed"), (e.get("time") or {}).get("extra"),
                         kind, e.get("detail"), e.get("comments")))
        db.exec_many("""INSERT INTO match_events(match_id, seq, team_id, player_id, related_player_id, minute,
                        extra_minute, kind, detail, comments) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""", rows)
        flags["has_events"] = bool(evs)

    # --- formazioni ---
    if "lineups" in item:
        lus = item.get("lineups") or []
        for lu in lus:
            tid = team((lu.get("team") or {}).get("id"))
            coach = upsert_coach(db, src, lu.get("coach"))
            db.exec("""INSERT INTO lineups(match_id, team_id, formation, coach_id, source_id, fetched_at)
                       VALUES (%s,%s,%s,%s,%s,now())
                       ON CONFLICT (match_id, team_id) DO UPDATE SET formation=EXCLUDED.formation,
                         coach_id=EXCLUDED.coach_id, fetched_at=now()""",
                    (match_id, tid, lu.get("formation"), coach, src))
            db.exec("DELETE FROM lineup_players WHERE match_id=%s AND team_id=%s", (match_id, tid))
            rows = []
            for starter, key in ((True, "startXI"), (False, "substitutes")):
                for entry in lu.get(key) or []:
                    p = entry.get("player") or {}
                    pid = upsert_player(db, src, p)
                    if pid:
                        rows.append((match_id, tid, pid, starter, p.get("number"), p.get("pos"), p.get("grid")))
            db.exec_many("""INSERT INTO lineup_players(match_id, team_id, player_id, is_starter, shirt_number,
                            position, grid) VALUES (%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""", rows)
        flags["has_lineups"] = any((lu.get("startXI") or []) for lu in lus)

    # --- statistiche di squadra ---
    if "statistics" in item:
        sts = item.get("statistics") or []
        any_stats = False
        for block in sts:
            tid = team((block.get("team") or {}).get("id"))
            if upsert_team_stats(db, src, match_id, tid, block.get("statistics") or [], "FT", null_as_zero):
                any_stats = True
        flags["has_team_stats"] = any_stats

    # --- statistiche individuali ---
    if "players" in item:
        blocks = item.get("players") or []
        rows, caps = [], []
        for block in blocks:
            tid = team((block.get("team") or {}).get("id"))
            for pe in block.get("players") or []:
                pid = upsert_player(db, src, pe.get("player") or {})
                if not pid:
                    continue
                s = (pe.get("statistics") or [{}])[0]
                g, sh, gl = s.get("games") or {}, s.get("shots") or {}, s.get("goals") or {}
                pa, tk, du = s.get("passes") or {}, s.get("tackles") or {}, s.get("duels") or {}
                dr, fo, ca, pe_ = s.get("dribbles") or {}, s.get("fouls") or {}, s.get("cards") or {}, s.get("penalty") or {}
                rows.append((match_id, pid, tid, g.get("minutes"), g.get("number"), g.get("position"),
                             _num(g.get("rating")), g.get("captain"), g.get("substitute"),
                             gl.get("total"), gl.get("assists"), gl.get("conceded"), gl.get("saves"),
                             sh.get("total"), sh.get("on"), s.get("offsides"),
                             pa.get("total"), pa.get("key"), _num(pa.get("accuracy")),
                             tk.get("total"), tk.get("blocks"), tk.get("interceptions"),
                             du.get("total"), du.get("won"), dr.get("attempts"), dr.get("success"), dr.get("past"),
                             fo.get("drawn"), fo.get("committed"), ca.get("yellow"), ca.get("red"),
                             pe_.get("won"), pe_.get("commited", pe_.get("committed")), pe_.get("scored"),
                             pe_.get("missed"), pe_.get("saved")))
                if g.get("captain") is not None:
                    caps.append((bool(g.get("captain")), match_id, pid))
        db.exec_many("""INSERT INTO player_match_stats(match_id, player_id, team_id, minutes, shirt_number, position,
                rating, is_captain, is_substitute, goals, assists, goals_conceded, saves, shots_total,
                shots_on_target, offsides, passes_total, passes_key, passes_accuracy, tackles, blocks,
                interceptions, duels_total, duels_won, dribbles_attempts, dribbles_success, dribbled_past,
                fouls_drawn, fouls_committed, yellow_cards, red_cards, penalties_won, penalties_committed,
                penalties_scored, penalties_missed, penalties_saved)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
            ON CONFLICT (match_id, player_id) DO UPDATE SET minutes=EXCLUDED.minutes, rating=EXCLUDED.rating,
                is_captain=EXCLUDED.is_captain, goals=EXCLUDED.goals, assists=EXCLUDED.assists,
                shots_total=EXCLUDED.shots_total, shots_on_target=EXCLUDED.shots_on_target,
                passes_total=EXCLUDED.passes_total, passes_key=EXCLUDED.passes_key,
                yellow_cards=EXCLUDED.yellow_cards, red_cards=EXCLUDED.red_cards,
                tackles=EXCLUDED.tackles, duels_won=EXCLUDED.duels_won, fouls_drawn=EXCLUDED.fouls_drawn,
                fouls_committed=EXCLUDED.fouls_committed, saves=EXCLUDED.saves,
                goals_conceded=EXCLUDED.goals_conceded""", rows)
        db.exec_many("UPDATE lineup_players SET is_captain=%s WHERE match_id=%s AND player_id=%s", caps)
        flags["has_player_stats"] = bool(rows)

    sets = ", ".join(f"{k}=%s" for k in flags)
    db.exec(f"UPDATE matches SET {sets + ', ' if sets else ''}details_fetched_at=now(), updated_at=now() WHERE id=%s",
            (*flags.values(), match_id))


# ---------------------------------------------------------------------------
# Classifiche, quote, indisponibili, trasferimenti
# ---------------------------------------------------------------------------
def ingest_standings(db, src: int, season_id: int, payload: dict, snapshot: dt.date) -> int:
    n = 0
    for entry in payload.get("response") or []:
        for group in (entry.get("league") or {}).get("standings") or []:
            for r in group:
                tid = upsert_team(db, src, r.get("team") or {})
                a = r.get("all") or {}
                g = a.get("goals") or {}
                db.exec("""INSERT INTO standings_snapshots(season_id, snapshot_date, group_name, team_id, rank, points,
                              played, won, drawn, lost, goals_for, goals_against, form, description)
                           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                           ON CONFLICT (season_id, snapshot_date, group_name, team_id) DO UPDATE SET
                              rank=EXCLUDED.rank, points=EXCLUDED.points, played=EXCLUDED.played, won=EXCLUDED.won,
                              drawn=EXCLUDED.drawn, lost=EXCLUDED.lost, goals_for=EXCLUDED.goals_for,
                              goals_against=EXCLUDED.goals_against, form=EXCLUDED.form, description=EXCLUDED.description""",
                        (season_id, snapshot, r.get("group") or "", tid, r.get("rank"), r.get("points"), a.get("played"),
                         a.get("win"), a.get("draw"), a.get("lose"), g.get("for"), g.get("against"), r.get("form"),
                         r.get("description")))
                n += 1
    return n


_HDA = {"home": "H", "draw": "D", "away": "A"}
_YN = {"yes": "Yes", "no": "No"}
_TEAM = {"home": "Casa", "away": "Ospite", "draw": "Nessun gol", "no goal": "Nessun gol", "none": "Nessun gol"}
ODDS_MARKETS = {
    "match winner": ("1X2", _HDA),
    "goals over/under": ("OU", None),
    "both teams score": ("BTTS", _YN),
    "double chance": ("DC", {"home/draw": "1X", "home/away": "12", "draw/away": "X2"}),
    "corners over under": ("CORNERS_OU", None),
    "goals over/under first half": ("OU_1H", None),
    "goals over/under - second half": ("OU_2H", None),
    "total - home": ("OU_HOME", None),
    "total - away": ("OU_AWAY", None),
    "first half winner": ("1X2_1H", _HDA),
    "second half winner": ("1X2_2H", _HDA),
    "both teams score - first half": ("BTTS_1H", _YN),
    "both teams to score - second half": ("BTTS_2H", _YN),
    "home corners over/under": ("CORNERS_HOME", None),
    "away corners over/under": ("CORNERS_AWAY", None),
    "total corners (1st half)": ("CORNERS_1H", None),
    "corners 1x2": ("CORNERS_1X2", _HDA),
    "ht/ft double": ("HTFT", "htft"),
    "team to score first": ("FIRST_TEAM", _TEAM),
    "team to score last": ("LAST_TEAM", _TEAM),
    "highest scoring half": ("HSH", {"1st half": "1° tempo", "2nd half": "2° tempo", "draw": "Uguale",
                                     "first half": "1° tempo", "second half": "2° tempo", "equal": "Uguale"}),
}


def _htft(raw: str) -> str | None:
    parts = [x.strip().lower() for x in raw.split("/")]
    conv = {"home": "1", "draw": "X", "away": "2"}
    if len(parts) != 2 or any(x not in conv for x in parts):
        return None
    return f"{conv[parts[0]]}/{conv[parts[1]]}"


def ingest_odds(db, src: int, payload: dict) -> int:
    n = 0
    for it in payload.get("response") or []:
        mid = find_external(db, "match", src, (it.get("fixture") or {}).get("id"))
        if mid is None:
            continue
        fetched = _ts(it.get("update")) or dt.datetime.now(dt.timezone.utc)
        rows = []
        for bk in it.get("bookmakers") or []:
            for bet in bk.get("bets") or []:
                m = ODDS_MARKETS.get((bet.get("name") or "").strip().lower())
                if not m:
                    continue
                market, sel_map = m
                for v in bet.get("values") or []:
                    raw, price = str(v.get("value")), _num(v.get("odd"))
                    if not price or price <= 1:
                        continue
                    line = None
                    if sel_map is None:
                        mm = re.match(r"(Over|Under)\s+([\d.]+)", raw)
                        if not mm:
                            continue
                        sel, line = mm.group(1), float(mm.group(2))
                    elif sel_map == "htft":
                        sel = _htft(raw)
                        if not sel:
                            continue
                    else:
                        sel = sel_map.get(raw.lower())
                        if not sel:
                            continue
                    rows.append((mid, bk.get("name"), market, sel, line, price, fetched, src))
        db.exec_many("""INSERT INTO odds(match_id, bookmaker, market, selection, line, price, fetched_at, source_id)
                        VALUES (%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""", rows)
        n += len(rows)
    return n


def ingest_injuries(db, src: int, payload: dict) -> int:
    n = 0
    for it in payload.get("response") or []:
        mid = find_external(db, "match", src, (it.get("fixture") or {}).get("id"))
        if mid is None:
            continue
        tid = upsert_team(db, src, it.get("team") or {})
        p = it.get("player") or {}
        pid = upsert_player(db, src, p)
        if not pid:
            continue
        db.exec("""INSERT INTO unavailable_players(match_id, team_id, player_id, kind, reason) VALUES (%s,%s,%s,%s,%s)
                   ON CONFLICT (match_id, player_id) DO UPDATE SET kind=EXCLUDED.kind, reason=EXCLUDED.reason""",
                (mid, tid, pid, p.get("type"), p.get("reason")))
        n += 1
    return n


def ingest_transfers(db, src: int, payload: dict) -> int:
    n = 0
    for it in payload.get("response") or []:
        pid = upsert_player(db, src, it.get("player") or {})
        if not pid:
            continue
        for tr in it.get("transfers") or []:
            teams = tr.get("teams") or {}
            t_in = upsert_team(db, src, teams.get("in") or {})
            t_out = upsert_team(db, src, teams.get("out") or {})
            db.exec("""INSERT INTO transfers(player_id, transfer_date, from_team_id, to_team_id, kind, source_id)
                       VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
                    (pid, _d(tr.get("date")), t_out, t_in, tr.get("type"), src))
            n += 1
    return n
