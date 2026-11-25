"""Import di quote storiche da CSV (formato 'football-data' o simili) con
riconciliazione dei nomi squadra tramite alias."""
from __future__ import annotations

import csv
import datetime as dt
import io
from pathlib import Path

from .db import source_id
from .ingest import find_by_alias, norm_name

# (prefisso colonne, bookmaker, è chiusura)
TRIPLES = [
    ("PSC", "Pinnacle", True), ("PS", "Pinnacle", False),
    ("B365C", "Bet365", True), ("B365", "Bet365", False),
    ("MaxC", "Max mercato", True), ("Max", "Max mercato", False),
    ("AvgC", "Media mercato", True), ("Avg", "Media mercato", False),
    ("BFEC", "Betfair Exchange", True), ("BFE", "Betfair Exchange", False),
]


def _date(s: str) -> dt.date | None:
    for fmt in ("%d/%m/%Y", "%d/%m/%y", "%Y-%m-%d"):
        try:
            return dt.datetime.strptime(s.strip(), fmt).date()
        except ValueError:
            pass
    return None


def import_odds_csv(db, path: str | Path, competition: str | None = None) -> dict:
    src = source_id(db, "csv_odds")
    text = Path(path).read_text(encoding="utf-8-sig", errors="replace")
    reader = csv.DictReader(io.StringIO(text))
    stats = {"righe": 0, "importate": 0, "quote": 0, "squadre_sconosciute": set(), "partite_non_trovate": 0}
    for r in reader:
        stats["righe"] += 1
        home = r.get("Home") or r.get("HomeTeam")
        away = r.get("Away") or r.get("AwayTeam")
        d = _date(r.get("Date", ""))
        if not (home and away and d):
            continue
        h_id, a_id = find_by_alias(db, "team", home), find_by_alias(db, "team", away)
        if h_id is None:
            stats["squadre_sconosciute"].add(home)
        if a_id is None:
            stats["squadre_sconosciute"].add(away)
        if h_id is None or a_id is None:
            continue
        mid = db.val("""SELECT m.id FROM matches m JOIN seasons s ON s.id=m.season_id
                        JOIN competitions c ON c.id=s.competition_id
                        WHERE m.home_team_id=%s AND m.away_team_id=%s
                          AND abs((m.kickoff_utc AT TIME ZONE 'Asia/Tokyo')::date - %s::date) <= 1
                          AND (%s::text IS NULL OR c.code = %s::text)
                        ORDER BY abs(extract(epoch FROM (m.kickoff_utc - %s::date::timestamptz))) LIMIT 1""",
                     (h_id, a_id, d, competition, competition, d))
        if mid is None:
            stats["partite_non_trovate"] += 1
            continue
        kickoff = db.val("SELECT kickoff_utc FROM matches WHERE id=%s", (mid,))
        rows = []
        used = set()
        for prefix, book, closing in TRIPLES:
            cols = [f"{prefix}{x}" for x in ("H", "D", "A")]
            if not all(c in r and r[c] not in (None, "") for c in cols) or (book, closing) in used:
                continue
            used.add((book, closing))
            for sel, c in zip(("H", "D", "A"), cols):
                try:
                    price = float(r[c])
                except ValueError:
                    continue
                if price > 1:
                    rows.append((mid, book, "1X2", sel, None, price, closing, kickoff, src))
        db.exec_many("""INSERT INTO odds(match_id, bookmaker, market, selection, line, price, is_closing, fetched_at, source_id)
                        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""", rows)
        stats["importate"] += 1
        stats["quote"] += len(rows)
    db.commit()
    stats["squadre_sconosciute"] = sorted(stats["squadre_sconosciute"])
    return stats


def add_team_alias(db, alias: str, team_id: int) -> None:
    db.exec("""INSERT INTO name_aliases(entity_type, entity_id, alias_norm, alias_raw, source_id)
               VALUES ('team', %s, %s, %s, %s) ON CONFLICT DO NOTHING""",
            (team_id, norm_name(alias), alias, source_id(db, "manual")))
    db.commit()
