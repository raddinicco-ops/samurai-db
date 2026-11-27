"""Marcatori: probabilità che un giocatore segni (anche entrando dalla panchina), doppietta, primo/ultimo marcatore.

Metodo (semplice e verificabile):
1. Gol attesi della squadra dal modello del risultato (lambda casa/ospite).
2. Quota dei gol della squadra che spetta al giocatore = suoi gol / gol della squadra mentre era in campo,
   corretta verso un valore tipico del ruolo (attaccante, centrocampista, difensore) quando ha giocato poco.
3. Minuti attesi: con la formazione ufficiale (titolare / panchina) oppure, prima della formazione, dalla media
   delle ultime partite della squadra; indisponibili = 0 minuti.
4. Gol attesi del giocatore = lambda squadra × quota × minuti/90; P(segna) = 1 - e^-gol attesi.
Autogol esclusi. Partite usate: solo quelle iniziate prima del calcio d'inizio (niente dati dal futuro)."""
from __future__ import annotations

import math

ROLE_PRIOR = {"F": 0.20, "M": 0.08, "D": 0.03, "G": 0.0}
PRIOR_WEIGHT = 4.0          # "gol di squadra" equivalenti del valore tipico del ruolo
LOOKBACK_DAYS = 400
RECENT_TEAM_MATCHES = 10

PLAYERS_SQL = """
WITH tm AS (   -- ultime partite giocate dalla squadra prima di questa
  SELECT m.id, m.kickoff_utc,
         CASE WHEN m.home_team_id = %(t)s THEN COALESCE(m.reg_home, m.home_goals) ELSE COALESCE(m.reg_away, m.away_goals) END AS team_goals
  FROM v_matches m
  WHERE (m.home_team_id = %(t)s OR m.away_team_id = %(t)s) AND m.is_played
    AND m.kickoff_utc < %(k)s::timestamptz AND m.kickoff_utc >= %(k)s::timestamptz - %(days)s * interval '1 day'
),
recent AS (SELECT id FROM tm ORDER BY kickoff_utc DESC LIMIT %(n)s),
ps AS (
  SELECT p.player_id, p.match_id, COALESCE(p.minutes, 0) AS minutes, COALESCE(p.is_substitute, false) AS sub,
         p.position, COALESCE(p.goals, 0) AS goals, COALESCE(p.penalties_scored, 0) AS pens,
         tm.team_goals
  FROM player_match_stats p JOIN tm ON tm.id = p.match_id
  WHERE p.team_id = %(t)s
)
SELECT ps.player_id, pl.name, max(ps.position) AS position,
       sum(ps.minutes) AS minutes, sum(ps.goals) AS goals, sum(ps.pens) AS pens,
       sum(ps.team_goals * ps.minutes / 90.0) AS team_goals_on,
       count(*) FILTER (WHERE ps.minutes > 0) AS apps,
       count(*) FILTER (WHERE ps.minutes > 0 AND NOT ps.sub) AS starts,
       avg(ps.minutes) FILTER (WHERE ps.minutes > 0 AND NOT ps.sub) AS min_start,
       avg(ps.minutes) FILTER (WHERE ps.minutes > 0 AND ps.sub) AS min_sub,
       count(*) FILTER (WHERE ps.sub) AS bench,
       count(*) FILTER (WHERE ps.sub AND ps.minutes > 0) AS bench_used,
       sum(ps.minutes) FILTER (WHERE ps.match_id IN (SELECT id FROM recent)) AS recent_minutes
FROM ps JOIN players pl ON pl.id = ps.player_id
GROUP BY ps.player_id, pl.name
"""


def _pos(p: str | None) -> str:
    p = (p or "").upper()[:1]
    return p if p in ROLE_PRIOR else "M"


def team_scorers(db, match_id: int, team_id: int, team_lambda: float, kickoff, side: str) -> list[dict]:
    rows = db.q(PLAYERS_SQL, {"t": team_id, "k": kickoff, "days": LOOKBACK_DAYS, "n": RECENT_TEAM_MATCHES})
    n_recent = db.val("""SELECT count(*) FROM (SELECT 1 FROM v_matches m WHERE (m.home_team_id=%(t)s OR m.away_team_id=%(t)s)
                         AND m.is_played AND m.kickoff_utc < %(k)s::timestamptz
                         AND m.kickoff_utc >= %(k)s::timestamptz - %(days)s * interval '1 day'
                         ORDER BY m.kickoff_utc DESC LIMIT %(n)s) x""",
                      {"t": team_id, "k": kickoff, "days": LOOKBACK_DAYS, "n": RECENT_TEAM_MATCHES}) or 0
    lineup = {int(r["player_id"]): bool(r["is_starter"]) for r in db.q(
        "SELECT player_id, is_starter FROM lineup_players WHERE match_id=%s AND team_id=%s", (match_id, team_id))}
    out_ = {int(r["player_id"]) for r in db.q(
        "SELECT player_id FROM unavailable_players WHERE match_id=%s AND team_id=%s", (match_id, team_id))}
    has_lineup = bool(lineup)
    res = []
    for r in rows:
        pid = int(r["player_id"])
        pos = _pos(r["position"])
        if pos == "G":
            continue
        goals = float(r["goals"] or 0)
        on = float(r["team_goals_on"] or 0)
        share = (goals + PRIOR_WEIGHT * ROLE_PRIOR[pos]) / (on + PRIOR_WEIGHT)
        if has_lineup:
            if pid not in lineup:
                continue
            if lineup[pid]:
                exp_min, ruolo = float(r["min_start"] or 80.0), "titolare"
            else:
                used = (float(r["bench_used"] or 0) + 1) / (float(r["bench"] or 0) + 2)   # stima prudente
                exp_min, ruolo = used * float(r["min_sub"] or 20.0), "panchina"
        else:
            if pid in out_:
                continue
            exp_min = float(r["recent_minutes"] or 0) / max(1, int(n_recent))
            ruolo = "probabile" if exp_min >= 45 else "rotazione"
        exp_min = min(exp_min, 95.0)
        lam = team_lambda * share * exp_min / 90.0
        if lam <= 0.005:
            continue
        res.append({"player_id": pid, "giocatore": r["name"], "squadra": side, "ruolo": ruolo, "pos": pos,
                    "gol_stagione": int(goals), "minuti_attesi": round(exp_min), "gol_attesi": lam,
                    "Marcatore": 1 - math.exp(-lam), "Doppietta": 1 - math.exp(-lam) * (1 + lam)})
    return res


def scorers(db, match_id: int, lambdas: tuple[float, float]) -> dict:
    m = db.one("SELECT home_team_id, away_team_id, kickoff_utc FROM matches WHERE id=%s", (match_id,))
    if not m or not lambdas or lambdas[0] is None:
        return {"giocatori": [], "nota": "servono i gol attesi del modello"}
    lh, la = lambdas
    players = (team_scorers(db, match_id, int(m["home_team_id"]), lh, m["kickoff_utc"], "casa")
               + team_scorers(db, match_id, int(m["away_team_id"]), la, m["kickoff_utc"], "ospite"))
    tot = lh + la
    p_goal = 1 - math.exp(-tot) if tot > 0 else 0.0
    for p in players:
        # primo / ultimo marcatore: quota del giocatore sul totale dei gol attesi della partita
        p["Primo marcatore"] = p["gol_attesi"] / tot * p_goal if tot > 0 else 0.0
        p["Ultimo marcatore"] = p["Primo marcatore"]
        p["Marcatore NO"] = 1 - p["Marcatore"]
    players.sort(key=lambda p: -p["Marcatore"])
    has_lineup = any(p["ruolo"] in ("titolare", "panchina") for p in players)
    nota = ("formazioni ufficiali: titolari e panchina" if has_lineup else
            "formazioni non ancora uscite: minuti stimati dalle ultime partite (si aggiorna quando escono)")
    return {"giocatori": players, "nota": nota}
