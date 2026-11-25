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
