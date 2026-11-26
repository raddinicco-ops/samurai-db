"""Analisi pre-partita: forma, casa/trasferta, medie, primo/secondo tempo, confronti diretti.
Sempre e solo con partite precedenti alla data indicata."""
from __future__ import annotations

import numpy as np
import pandas as pd

from .models.data import played_before


def team_perspective(df: pd.DataFrame, team_id: int) -> pd.DataFrame:
    h = df[df["home_team_id"] == team_id]
    a = df[df["away_team_id"] == team_id]

    def side(d, me, op, venue):
        return pd.DataFrame({
            "match_id": d["match_id"], "data": d["kickoff_utc"], "comp": d["competition_code"],
            "stagione": d["season_label"], "turno": d["round_label"], "campo": venue,
            "avversario": d[f"{op}_team"], "gf": d[f"reg_{me}"], "gs": d[f"reg_{op}"],
            "gf_1t": d[f"ht_{me}"], "gs_1t": d[f"ht_{op}"],
            "tiri": d[f"{me[0]}_shots"], "tiri_porta": d[f"{me[0]}_sot"],
            "tiri_subiti": d[f"{op[0]}_shots"], "tiri_porta_subiti": d[f"{op[0]}_sot"],
            "corner": d[f"{me[0]}_corners"], "corner_subiti": d[f"{op[0]}_corners"],
            "cartellini": d[f"{me[0]}_cards"], "cartellini_avv": d[f"{op[0]}_cards"],
            "possesso": d[f"{me[0]}_poss"], "xg": d[f"{me[0]}_xg"],
        })
    out = pd.concat([side(h, "home", "away", "C"), side(a, "away", "home", "T")])
    out["gf_2t"] = out["gf"] - out["gf_1t"]
    out["gs_2t"] = out["gs"] - out["gs_1t"]
    out["esito"] = np.select([out["gf"] > out["gs"], out["gf"] == out["gs"]], ["V", "N"], "P")
    out["risultato"] = out["gf"].astype("Int64").astype(str) + "-" + out["gs"].astype("Int64").astype(str)
    return out.sort_values("data", ascending=False)


def recent(df: pd.DataFrame, team_id: int, before, n: int | None = 10, venue: str | None = None,
           competitions: list[str] | None = None) -> pd.DataFrame:
    p = team_perspective(played_before(df, before), team_id)
    if competitions:
        p = p[p["comp"].isin(competitions)]
    if venue:
        p = p[p["campo"] == venue]
    return p.head(n) if n else p


def summary(p: pd.DataFrame) -> dict:
    """Medie e percentuali su un insieme di partite (NULL esclusi dalle medie, con conteggio)."""
    n = len(p)
    if n == 0:
        return {"partite": 0}

    def avg(c):
        s = p[c].dropna()
        return (round(float(s.mean()), 2), int(len(s))) if len(s) else (None, 0)
    tot = p["gf"] + p["gs"]
    out = {
        "partite": n,
        "% vittorie": round(100 * (p["esito"] == "V").mean(), 1),
        "% pareggi": round(100 * (p["esito"] == "N").mean(), 1),
        "% sconfitte": round(100 * (p["esito"] == "P").mean(), 1),
        "gol fatti (media)": round(float(p["gf"].mean()), 2),
        "gol subiti (media)": round(float(p["gs"].mean()), 2),
        "gol totali (media)": round(float(tot.mean()), 2),
        "% over 1.5": round(100 * (tot > 1.5).mean(), 1),
        "% over 2.5": round(100 * (tot > 2.5).mean(), 1),
        "% over 3.5": round(100 * (tot > 3.5).mean(), 1),
        "% gol/gol": round(100 * ((p["gf"] > 0) & (p["gs"] > 0)).mean(), 1),
        "% porta inviolata": round(100 * (p["gs"] == 0).mean(), 1),
        "% senza segnare": round(100 * (p["gf"] == 0).mean(), 1),
        "punti (media)": round(float(((p["esito"] == "V") * 3 + (p["esito"] == "N")).mean()), 2),
    }
    for label, col in (("gol fatti 1T", "gf_1t"), ("gol subiti 1T", "gs_1t"), ("gol fatti 2T", "gf_2t"),
                       ("gol subiti 2T", "gs_2t"), ("tiri", "tiri"), ("tiri in porta", "tiri_porta"),
                       ("tiri subiti", "tiri_subiti"), ("tiri in porta subiti", "tiri_porta_subiti"),
                       ("corner", "corner"), ("corner subiti", "corner_subiti"), ("cartellini", "cartellini"),
                       ("possesso %", "possesso"), ("xG", "xg")):
        v, k = avg(col)
        out[f"{label} (media)"] = v
        if k < n:
            out[f"{label}: partite con dato"] = k
    ht_tot = (p["gf_1t"] + p["gs_1t"]).dropna()
    if len(ht_tot):
        out["% gol nel 1T"] = round(100 * (ht_tot > 0).mean(), 1)
    return out


def head_to_head(df: pd.DataFrame, home_id: int, away_id: int, before, n: int = 10) -> pd.DataFrame:
    d = played_before(df, before)
    m = d[((d["home_team_id"] == home_id) & (d["away_team_id"] == away_id)) |
          ((d["home_team_id"] == away_id) & (d["away_team_id"] == home_id))]
    m = m.sort_values("kickoff_utc", ascending=False).head(n)
    return pd.DataFrame({"data": m["kickoff_utc"], "comp": m["competition_code"], "stagione": m["season_label"],
                         "casa": m["home_team"], "ospite": m["away_team"],
                         "risultato": m["reg_home"].astype("Int64").astype(str) + "-" + m["reg_away"].astype("Int64").astype(str),
                         "1T": m["ht_home"].astype("Int64").astype(str) + "-" + m["ht_away"].astype("Int64").astype(str)})


def pre_match(df: pd.DataFrame, match: dict) -> dict:
    before = match["kickoff_utc"]
    h, a = int(match["home_team_id"]), int(match["away_team_id"])
    out = {"forma": {}, "casa_trasferta": {}, "h2h": head_to_head(df, h, a, before)}
    for n in (5, 10, 20):
        out["forma"][n] = {"casa": summary(recent(df, h, before, n)), "ospite": summary(recent(df, a, before, n))}
    out["casa_trasferta"] = {"casa_in_casa": summary(recent(df, h, before, 10, "C")),
                             "ospite_in_trasferta": summary(recent(df, a, before, 10, "T"))}
    out["ultime_casa"] = recent(df, h, before, 10)
    out["ultime_ospite"] = recent(df, a, before, 10)
    return out


# ---------------------------------------------------------------------------
# Arbitri
# ---------------------------------------------------------------------------
REFEREE_SQL = """
WITH m AS (
  SELECT vm.id, vm.referee_id, vm.referee_name, vm.competition_code, vm.kickoff_utc, vm.has_events,
         vm.reg_home, vm.reg_away,
         hs.yellow_cards + as_.yellow_cards AS gialli, hs.red_cards + as_.red_cards AS rossi,
         hs.fouls + as_.fouls AS falli, hs.yellow_cards AS gialli_casa, as_.yellow_cards AS gialli_ospite
  FROM v_matches vm
  LEFT JOIN team_match_stats hs ON hs.match_id = vm.id AND hs.team_id = vm.home_team_id AND hs.period = 'FT'
  LEFT JOIN team_match_stats as_ ON as_.match_id = vm.id AND as_.team_id = vm.away_team_id AND as_.period = 'FT'
  WHERE vm.is_played AND NOT vm.awarded AND vm.referee_id IS NOT NULL
    AND (%(comp)s::text IS NULL OR vm.competition_code = %(comp)s::text)
    AND (%(since)s::timestamptz IS NULL OR vm.kickoff_utc >= %(since)s::timestamptz)
    AND (%(before)s::timestamptz IS NULL OR vm.kickoff_utc < %(before)s::timestamptz)
    AND (%(ref)s::int IS NULL OR vm.referee_id = %(ref)s::int)
),
pens AS (
  SELECT e.match_id, count(*) AS rigori
  FROM match_events e JOIN m ON m.id = e.match_id
  WHERE e.kind = 'goal' AND e.detail IN ('Penalty', 'Missed Penalty')
    AND COALESCE(e.comments, '') NOT ILIKE '%%shootout%%' AND COALESCE(e.minute, 0) <= 120
  GROUP BY e.match_id
)
SELECT m.referee_id, m.referee_name AS arbitro, count(*) AS partite,
       count(m.gialli) AS partite_con_statistiche,
       round(avg(m.gialli)::numeric, 2) AS gialli_media,
       round(avg(m.rossi)::numeric, 2) AS rossi_media,
       round(avg(m.falli)::numeric, 2) AS falli_media,
       round(avg(m.gialli_casa)::numeric, 2) AS gialli_casa_media,
       round(avg(m.gialli_ospite)::numeric, 2) AS gialli_ospite_media,
       round(100.0 * avg(CASE WHEN m.gialli IS NULL THEN NULL WHEN m.gialli > 3.5 THEN 1 ELSE 0 END), 1) AS perc_over_3_5_gialli,
       count(*) FILTER (WHERE m.has_events) AS partite_con_eventi,
       round(sum(COALESCE(p.rigori, 0)) FILTER (WHERE m.has_events)::numeric
             / NULLIF(count(*) FILTER (WHERE m.has_events), 0), 2) AS rigori_per_partita,
       round(avg(m.reg_home + m.reg_away)::numeric, 2) AS gol_media,
       round(100.0 * avg(CASE WHEN m.reg_home > m.reg_away THEN 1 ELSE 0 END), 1) AS perc_vittorie_casa,
       round(100.0 * avg(CASE WHEN m.reg_home = m.reg_away THEN 1 ELSE 0 END), 1) AS perc_pareggi,
       round(100.0 * avg(CASE WHEN m.reg_home + m.reg_away > 2.5 THEN 1 ELSE 0 END), 1) AS perc_over_2_5,
       max(m.kickoff_utc) AS ultima_partita
FROM m LEFT JOIN pens p ON p.match_id = m.id
GROUP BY m.referee_id, m.referee_name
ORDER BY partite DESC
"""


def referee_stats(db, competition: str | None = None, since=None, before=None, referee_id: int | None = None):
    """Statistiche per arbitro. Le medie escludono le partite senza statistiche (vedi le colonne 'partite_con_...')."""
    rows = db.q(REFEREE_SQL, {"comp": competition, "since": since, "before": before,
                              "ref": None if referee_id is None else int(referee_id)})
    df = pd.DataFrame(rows)
    for c in df.columns:
        if c not in ("arbitro", "ultima_partita"):
            df[c] = pd.to_numeric(df[c], errors="coerce")
    return df


def referee_matches(db, referee_id: int, limit: int = 30) -> pd.DataFrame:
    return pd.DataFrame(db.q("""
        SELECT vm.kickoff_jst AS data, vm.competition_code AS comp, vm.home_team AS casa, vm.away_team AS ospite,
               vm.home_goals::text || '-' || vm.away_goals::text AS risultato,
               hs.yellow_cards AS gialli_casa, as_.yellow_cards AS gialli_ospite,
               hs.red_cards AS rossi_casa, as_.red_cards AS rossi_ospite, hs.fouls + as_.fouls AS falli
        FROM v_matches vm
        LEFT JOIN team_match_stats hs ON hs.match_id = vm.id AND hs.team_id = vm.home_team_id AND hs.period = 'FT'
        LEFT JOIN team_match_stats as_ ON as_.match_id = vm.id AND as_.team_id = vm.away_team_id AND as_.period = 'FT'
        WHERE vm.referee_id = %s AND vm.is_played ORDER BY vm.kickoff_utc DESC LIMIT %s""", (int(referee_id), limit)))


def referee_danger(rs: pd.DataFrame, min_matches: int = 5, prior_weight: float = 10.0) -> pd.DataFrame:
    """Indice di pericolosità 1-10 basato sui cartellini.

    punti cartellino a partita = gialli + 2 x rossi. Per non premiare/punire chi ha poche partite,
    la media viene avvicinata a quella generale (media ponderata con 10 partite 'fittizie' nella media).
    Poi si confronta con gli altri arbitri: 10 = tra il 10% più severo, 1 = tra il 10% più permissivo.
    Serve un minimo di partite con statistiche, altrimenti l'indice non viene calcolato."""
    rs = rs.copy()
    if rs.empty or "gialli_media" not in rs:
        rs["pericolosita"] = pd.Series(dtype="object")
        rs["punti_cartellino_media"] = pd.Series(dtype="float")
        rs["media_generale_punti_cartellino"] = pd.Series(dtype="float")
        return rs
    rs["punti_cartellino_media"] = rs["gialli_media"] + 2 * rs["rossi_media"].fillna(0)
    n = rs["partite_con_statistiche"].fillna(0)
    ok = (n >= min_matches) & rs["punti_cartellino_media"].notna()
    rs["pericolosita"] = pd.NA
    rs["media_generale_punti_cartellino"] = pd.NA
    if ok.sum() == 0:
        return rs
    league = (rs.loc[ok, "punti_cartellino_media"] * n[ok]).sum() / n[ok].sum()
    adj = (n * rs["punti_cartellino_media"] + prior_weight * league) / (n + prior_weight)
    pct = adj[ok].rank(pct=True, method="average")
    rs.loc[ok, "pericolosita"] = np.clip(np.ceil(pct * 10), 1, 10).astype(int)
    rs["media_generale_punti_cartellino"] = round(float(league), 2)
    return rs
