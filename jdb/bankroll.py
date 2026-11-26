"""Gestione cassa: criterio di Kelly frazionato, limiti di puntata, stop-loss e CLV.

Kelly: frazione ottimale della cassa = (p * quota - 1) / (quota - 1).
Si usa una FRAZIONE di Kelly (es. 25%) perché le probabilità del modello sono stime con errore:
Kelly pieno con probabilità sovrastimate porta a perdite pesanti."""
from __future__ import annotations

import datetime as dt

from .db import get_state, set_state

DEFAULTS = {"cassa_iniziale": 100.0, "frazione_kelly": 0.25, "puntata_max_perc": 0.05,
            "stop_loss_settimanale_perc": 0.15, "puntata_min": 1.0}


def get_settings(db) -> dict:
    s = get_state(db, "bankroll_settings") or {}
    return {**DEFAULTS, **{k: float(v) for k, v in s.items() if k in DEFAULTS}}


def save_settings(db, settings: dict) -> None:
    set_state(db, "bankroll_settings", {k: float(settings[k]) for k in DEFAULTS if k in settings})
    db.commit()


def status(db) -> dict:
    """Cassa attuale = iniziale + profitto delle giocate chiuse - puntate ancora in gioco."""
    s = get_settings(db)
    r = db.one("""SELECT COALESCE(SUM(payout - stake) FILTER (WHERE status <> 'pending'), 0) AS profitto,
                         COALESCE(SUM(stake) FILTER (WHERE status = 'pending'), 0) AS in_gioco,
                         COALESCE(SUM(payout - stake) FILTER (WHERE status <> 'pending'
                             AND COALESCE(settled_at, placed_at) >= date_trunc('week', now())), 0) AS settimana
                  FROM bets""")
    profit, in_play, week = (float(r[k]) for k in ("profitto", "in_gioco", "settimana"))
    cassa = s["cassa_iniziale"] + profit
    limit = -s["stop_loss_settimanale_perc"] * s["cassa_iniziale"]
    return {"cassa": cassa, "disponibile": cassa - in_play, "in_gioco": in_play, "risultato_settimana": week,
            "stop_loss": limit, "stop_loss_raggiunto": week <= limit, "impostazioni": s}


def kelly_fraction(p: float, odds: float) -> float:
    if odds is None or odds <= 1 or not 0 < p < 1:
        return 0.0
    return max(0.0, (p * odds - 1) / (odds - 1))


def suggested_stake(p: float, odds: float | None, st: dict) -> tuple[float, str]:
    s = st["impostazioni"]
    if st["stop_loss_raggiunto"]:
        return 0.0, "stop-loss settimanale raggiunto: meglio fermarsi fino a lunedì"
    if odds is None:
        return 0.0, "serve la quota reale per calcolare la puntata"
    f = kelly_fraction(p, odds)
    if f <= 0:
        return 0.0, "valore atteso negativo a questa quota: Kelly dice di non giocare"
    stake = min(f * s["frazione_kelly"] * st["cassa"], s["puntata_max_perc"] * st["cassa"], st["disponibile"])
    if stake < s["puntata_min"]:
        return 0.0, f"puntata consigliata sotto il minimo ({s['puntata_min']:.2f} €): vantaggio troppo piccolo"
    capped = stake >= s["puntata_max_perc"] * st["cassa"] - 1e-9
    why = f"Kelly {f:.1%} × {s['frazione_kelly']:.0%} della cassa"
    if capped:
        why += f", limitata al {s['puntata_max_perc']:.0%} della cassa"
    return round(stake, 2), why


# ---------------------------------------------------------------------------
# CLV: quota presa vs quota di chiusura
# ---------------------------------------------------------------------------
_MAP = {"1X2": ("1X2", {"1": "H", "X": "D", "2": "A"}), "Doppia chance": ("DC", None),
        "Over/Under": ("OU", None), "Gol/NoGol": ("BTTS", {"Gol": "Yes", "NoGol": "No"}),
        "Gol primo tempo": ("OU_1H", None), "Calci d'angolo (totale)": ("CORNERS_OU", None)}

CLV_SQL = """
WITH sel AS (
  SELECT s.id, s.bet_id, s.match_id, s.odds, s.market, s.selection, s.line, m.kickoff_utc
  FROM bet_selections s JOIN matches m ON m.id = s.match_id
),
last_odds AS (   -- ultima quota di ogni bookmaker prima del calcio d'inizio
  SELECT DISTINCT ON (o.match_id, o.bookmaker, o.market, o.selection, COALESCE(o.line, -1))
         o.match_id, o.bookmaker, o.market, o.selection, o.line, o.price
  FROM odds o JOIN matches m ON m.id = o.match_id
  WHERE o.fetched_at <= m.kickoff_utc OR o.is_closing
  ORDER BY o.match_id, o.bookmaker, o.market, o.selection, COALESCE(o.line, -1), o.is_closing DESC, o.fetched_at DESC
)
SELECT sel.id, sel.bet_id, sel.odds, sel.market, sel.selection, sel.line, lo.market AS o_market,
       lo.selection AS o_sel, lo.line AS o_line, lo.price
FROM sel JOIN last_odds lo ON lo.match_id = sel.match_id
"""


def clv(db) -> dict[int, dict]:
    """Per ogni selezione: quota di chiusura media e CLV% = quota presa / chiusura - 1.
    Positivo = hai preso una quota migliore di quella finale del mercato (segno di buone scelte)."""
    out: dict[int, list[float]] = {}
    meta = {}
    for r in db.q(CLV_SQL):
        mp = _MAP.get(r["market"])
        if not mp or mp[0] != r["o_market"]:
            continue
        sel = mp[1].get(r["selection"], r["selection"]) if mp[1] else r["selection"]
        if sel != r["o_sel"]:
            continue
        if (r["line"] is None) != (r["o_line"] is None) or (r["line"] is not None and float(r["line"]) != float(r["o_line"])):
            continue
        out.setdefault(int(r["id"]), []).append(float(r["price"]))
        meta[int(r["id"])] = (int(r["bet_id"]), float(r["odds"]))
    res = {}
    for sid, prices in out.items():
        close = sum(prices) / len(prices)
        bet_id, taken = meta[sid]
        res[sid] = {"bet_id": bet_id, "quota_presa": taken, "quota_chiusura": round(close, 3),
                    "clv": taken / close - 1, "bookmaker_chiusura": len(prices)}
    return res
