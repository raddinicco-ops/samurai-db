"""Pronostici: probabilità per mercato + dati usati, campione, affidabilità, dati mancanti,
e confronto con le quote (probabilità implicita del mercato)."""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

import numpy as np
import pandas as pd

from .models.data import played_before
from .models.markets import count_markets, extended, from_1x2, from_matrix
from .models.poisson import FormModel, ScoreModel
from .models.ratings import EloModel, LogisticModel, compute_features

MODEL_NAMES = {
    "ensemble": "Ensemble (Dixon-Coles + Elo + logistica)",
    "dixon_coles": "Dixon-Coles",
    "poisson": "Poisson attacco/difesa",
    "elo": "Elo + logit ordinale",
    "logistica": "Regressione logistica",
    "forma": "Forma recente (ultime N)",
}
DEFAULT_PARAMS = {
    "ensemble": {},
    "dixon_coles": {"xi": 0.0019, "window_days": 730},
    "poisson": {"xi": 0.0019, "window_days": 730},
    "elo": {"k": 20.0},
    "logistica": {"C": 1.0},
    "forma": {"n": 10},
}
DISCLAIMER = ("Stime statistiche, non certezze: nessun modello garantisce profitti. "
              "Le probabilità dipendono dalla qualità e quantità dei dati disponibili.")


class EnsembleModel:
    """Media dei modelli: Dixon-Coles per tutti i mercati, con 1X2 / Over 2.5 / Gol-NoGol mediati
    con Elo e regressione logistica. Mediare modelli diversi riduce gli errori di ciascuno."""
    name = "ensemble"

    def __init__(self, **_):
        self.dc = ScoreModel(name="dixon_coles", dixon_coles=True, **DEFAULT_PARAMS["dixon_coles"])
        self.elo = EloModel(**DEFAULT_PARAMS["elo"])
        self.lr = LogisticModel(**DEFAULT_PARAMS["logistica"])
        self.sample = {}

    def fit(self, df, as_of, feats=None):
        feats = feats if feats is not None else compute_features(df)
        self.dc.fit(df, as_of)
        self.elo.fit(df, as_of, feats=feats)
        self.lr.fit(df, as_of, feats=feats)
        self.sample = {**self.dc.sample, "modelli": "Dixon-Coles + Elo + logistica"}
        return self


def make_model(name: str, params: dict | None = None):
    p = {**DEFAULT_PARAMS.get(name, {}), **(params or {})}
    if name == "ensemble":
        return EnsembleModel()
    if name == "poisson":
        return ScoreModel(name=name, dixon_coles=False, **p)
    if name == "dixon_coles":
        return ScoreModel(name=name, dixon_coles=True, **p)
    if name == "forma":
        return FormModel(**p)
    if name == "elo":
        return EloModel(**p)
    if name == "logistica":
        return LogisticModel(**p)
    raise ValueError(f"modello sconosciuto: {name}")


def is_neutral(row) -> bool:
    return row.get("competition_kind") == "cup" and "final" == str(row.get("round_label") or "").strip().lower()


def fit_model(df: pd.DataFrame, name: str, as_of, params: dict | None = None, feats: pd.DataFrame | None = None):
    m = make_model(name, params)
    if name in ("elo", "logistica", "ensemble"):
        if feats is None:
            feats = compute_features(df, **({"k": m.k} if name == "elo" else {}))
        if name == "ensemble":
            return m.fit(df, as_of, feats=feats)
        return m.fit(df, as_of, feats=feats)
    return m.fit(df, as_of)


def team_sample(df: pd.DataFrame, team_id: int, as_of, days: int = 365) -> int:
    tr = played_before(df, as_of)
    tr = tr[tr["kickoff_utc"] >= pd.Timestamp(as_of) - pd.Timedelta(days=days)]
    return int(((tr["home_team_id"] == team_id) | (tr["away_team_id"] == team_id)).sum())


def reliability(min_sample: int, missing: list[str]) -> str:
    if any("senza partite" in m for m in missing) or min_sample < 6:
        return "bassa"
    if min_sample < 15:
        return "media"
    return "alta"


def _apply_absences(r: dict, adj: dict | None, dixon_coles: bool, rho: float, share: float) -> dict:
    if not adj or (adj["casa"] == 1 and adj["ospite"] == 1):
        return r
    from .models.poisson import dc_tau, poisson_matrix
    lh, la = r["lambda_home"] * adj["casa"], r["lambda_away"] * adj["ospite"]
    m = poisson_matrix(lh, la)
    if dixon_coles:
        m = dc_tau(m, lh, la, rho)
    return {**r, "lambda_home": lh, "lambda_away": la, "matrix": m,
            "ht_matrix": poisson_matrix(lh * share, la * share)}


def _add_extended(out: dict, r: dict, share: float, corner_share: float | None) -> None:
    """Mercati estesi (tempi, squadre, multigol, handicap, corner per tempo...) dalla stessa stima dei gol."""
    from .models.poisson import poisson_matrix
    lh, la = r["lambda_home"], r["lambda_away"]
    h1 = poisson_matrix(lh * share, la * share)
    h2 = poisson_matrix(lh * (1 - share), la * (1 - share))
    mk, notes = extended(r["matrix"], h1, h2, lh, la, r.get("aux"), corner_share)
    for k, v in mk.items():
        out["markets"].setdefault(k, v)
    out["missing"] += notes
    out["half_share"] = share


def predict_row(model, df: pd.DataFrame, row: dict, as_of, absences: dict | None = None) -> dict:
    """Pronostico per una partita (riga di load_matches) con un modello già stimato.
    absences: correzione dei gol attesi per gli indisponibili (vedi absence_adjustment)."""
    home, away = int(row["home_team_id"]), int(row["away_team_id"])
    out = {"model": model.name, "markets": {}, "missing": [], "lambdas": None}
    if isinstance(model, EnsembleModel):
        r = model.dc.predict(home, away, neutral=is_neutral(row))
        if r is None:
            out["missing"].append("dati insufficienti per stimare il modello")
        else:
            r = _apply_absences(r, absences, True, model.dc.rho, model.dc.first_half_share)
            out["markets"] = from_matrix(r["matrix"])
            out["matrix"] = r["matrix"]
            out["missing"] += r["missing"]
            _add_extended(out, r, model.dc.first_half_share, model.dc.corner_share)
            cm, miss, exp = count_markets(r.get("aux") or {})
            out["markets"].update(cm)
            out["missing"] += miss
            out["attesi"] = {"Gol casa": round(r["lambda_home"], 2), "Gol ospite": round(r["lambda_away"], 2), **exp}
            out["lambdas"] = (r["lambda_home"], r["lambda_away"])
            one = [tuple(out["markets"]["1X2"].values())]
            pe = model.elo.predict_1x2(int(row["match_id"]))
            pl = model.lr.predict(int(row["match_id"]))
            if pe:
                one.append(pe)
            if pl:
                one.append(pl["1x2"])
                for key, mk, sel in (("over25", "Over/Under 2.5", "Over"), ("btts", "Gol/NoGol", "Gol")):
                    other = "Under" if sel == "Over" else "NoGol"
                    v = (out["markets"][mk][sel] + pl[key]) / 2
                    out["markets"][mk] = {sel: v, other: 1 - v}
            avg = [sum(x[i] for x in one) / len(one) for i in range(3)]
            out["markets"].update(from_1x2(tuple(avg)))
            if len(one) < 3:
                out["missing"].append(f"ensemble con {len(one)} modelli su 3 (feature mancanti)")
    elif isinstance(model, (ScoreModel, FormModel)):
        r = model.predict(home, away, neutral=is_neutral(row))
        if r is not None:
            r = _apply_absences(r, absences, getattr(model, "dixon_coles", False), getattr(model, "rho", 0.0),
                                model.first_half_share)
        if r is None:
            out["missing"].append("dati insufficienti per stimare il modello")
        else:
            out["markets"] = from_matrix(r["matrix"])
            out["lambdas"] = (r["lambda_home"], r["lambda_away"])
            out["missing"] += r["missing"]
            _add_extended(out, r, model.first_half_share, getattr(model, "corner_share", None))
            cm, miss, exp = count_markets(r.get("aux") or {})
            out["markets"].update(cm)
            out["attesi"] = {"Gol casa": round(r["lambda_home"], 2), "Gol ospite": round(r["lambda_away"], 2), **exp}
            out["missing"] += miss
            out["matrix"] = r["matrix"]
    elif isinstance(model, EloModel):
        p = model.predict_1x2(int(row["match_id"]))
        if p is None:
            out["missing"].append("dati insufficienti per il modello Elo")
        else:
            out["markets"] = from_1x2(p)
            out["missing"].append("Elo stima solo 1X2 e doppia chance")
    elif isinstance(model, LogisticModel):
        p = model.predict(int(row["match_id"]))
        if p is None:
            out["missing"].append("feature mancanti (servono almeno 5-10 partite recenti per squadra)")
        else:
            out["markets"] = from_1x2(p["1x2"])
            out["markets"]["Over/Under 2.5"] = {"Over": p["over25"], "Under": 1 - p["over25"]}
            out["markets"]["Gol/NoGol"] = {"Gol": p["btts"], "NoGol": 1 - p["btts"]}
    if absences and absences.get("dettaglio"):
        out["assenti"] = absences
    sh, sa = team_sample(df, home, as_of), team_sample(df, away, as_of)
    out["sample"] = {**getattr(model, "sample", {}), "partite_casa_ultimo_anno": sh, "partite_ospite_ultimo_anno": sa}
    out["reliability"] = reliability(min(sh, sa), out["missing"])
    out["disclaimer"] = DISCLAIMER
    return out


def absence_adjustment(db, match_id: int) -> dict | None:
    """Correzione dei gol attesi per gli indisponibili ufficiali della partita.

    Attacco: per ogni assente, quota dei gol della squadra (gol + mezzo assist) nelle ultime 365 giorni;
    la squadra perde il 60% di quella quota (un sostituto produce comunque qualcosa). Massimo -30%.
    Difesa: portiere/difensori assenti con molti minuti aumentano i gol attesi dell'avversario. Massimo +15%.
    'Questionable' (in dubbio) conta la metà."""
    m = db.one("SELECT home_team_id, away_team_id, kickoff_utc FROM matches WHERE id=%s", (match_id,))
    if not m:
        return None
    rows = db.q("""
        WITH abs AS (
          SELECT u.team_id, u.player_id, p.name, u.kind,
                 CASE WHEN u.kind ILIKE 'questionable%%' THEN 0.5 ELSE 1.0 END AS w
          FROM unavailable_players u JOIN players p ON p.id = u.player_id WHERE u.match_id = %(m)s
        ),
        hist AS (
          SELECT s.team_id, s.player_id, s.position, s.minutes, s.goals, s.assists
          FROM player_match_stats s JOIN matches mm ON mm.id = s.match_id
          WHERE mm.kickoff_utc < %(k)s::timestamptz AND mm.kickoff_utc >= %(k)s::timestamptz - interval '365 days'
            AND s.team_id IN (%(h)s, %(a)s)
        ),
        team AS (
          SELECT team_id, NULLIF(SUM(COALESCE(goals,0) + 0.5*COALESCE(assists,0)), 0) AS contrib,
                 NULLIF(SUM(minutes) FILTER (WHERE position IN ('G','D')), 0) AS def_minutes
          FROM hist GROUP BY team_id
        ),
        pl AS (
          SELECT player_id, team_id, max(position) AS pos,
                 SUM(COALESCE(goals,0) + 0.5*COALESCE(assists,0)) AS contrib,
                 SUM(minutes) FILTER (WHERE position IN ('G','D')) AS def_minutes, count(*) AS presenze
          FROM hist GROUP BY player_id, team_id
        )
        SELECT abs.team_id, abs.name, abs.kind, abs.w, pl.pos, pl.presenze,
               COALESCE(pl.contrib / team.contrib, 0) AS quota_gol,
               COALESCE(pl.def_minutes / team.def_minutes, 0) AS quota_difesa
        FROM abs LEFT JOIN pl ON pl.player_id = abs.player_id AND pl.team_id = abs.team_id
        LEFT JOIN team ON team.team_id = abs.team_id""",
                {"m": match_id, "k": m["kickoff_utc"], "h": m["home_team_id"], "a": m["away_team_id"]})
    if not rows:
        return None
    att = {m["home_team_id"]: 0.0, m["away_team_id"]: 0.0}
    dfn = {m["home_team_id"]: 0.0, m["away_team_id"]: 0.0}
    det = []
    for r in rows:
        w, qg, qd = float(r["w"]), float(r["quota_gol"] or 0), float(r["quota_difesa"] or 0)
        att[r["team_id"]] = att.get(r["team_id"], 0) + w * 0.6 * qg
        dfn[r["team_id"]] = dfn.get(r["team_id"], 0) + w * 0.6 * qd * 0.25
        det.append({"squadra": "casa" if r["team_id"] == m["home_team_id"] else "ospite", "giocatore": r["name"],
                    "stato": r["kind"], "quota_gol_squadra": round(qg, 3), "peso_in_difesa": round(qd, 3)})
    h, a = m["home_team_id"], m["away_team_id"]
    mult_h = (1 - min(0.30, att[h])) * (1 + min(0.15, dfn[a]))
    mult_a = (1 - min(0.30, att[a])) * (1 + min(0.15, dfn[h]))
    return {"casa": mult_h, "ospite": mult_a, "dettaglio": det}


def predict_match(db, match_id: int, model_name: str = "dixon_coles", params: dict | None = None,
                  df: pd.DataFrame | None = None) -> dict:
    from .models.data import load_matches
    df = load_matches(db) if df is None else df
    row = df[df["match_id"] == match_id]
    if row.empty:
        raise ValueError("partita non trovata")
    row = row.iloc[0].to_dict()
    as_of = row["kickoff_utc"]  # solo dati precedenti al calcio d'inizio
    model = fit_model(df, model_name, as_of, params)
    absences = absence_adjustment(db, match_id)
    res = predict_row(model, df, row, as_of, absences)
    res["match"] = {k: row.get(k) for k in ("match_id", "home_team", "away_team", "competition_code",
                                              "season_label", "kickoff_utc", "round_label")}
    res["odds"] = compare_with_odds(db, match_id, res["markets"], before=as_of)
    return res


def save_prediction(db, res: dict) -> None:
    clean = {k: v for k, v in res["markets"].items()}
    db.exec("""INSERT INTO predictions(match_id, model, data_cutoff, markets, sample_info, reliability, missing)
               VALUES (%s,%s,%s,%s,%s,%s,%s)""",
            (int(res["match"]["match_id"]), res["model"], pd.Timestamp(res["match"]["kickoff_utc"]).to_pydatetime(),
             db.json(clean), db.json(res["sample"]), res["reliability"], db.json(res["missing"])))
    db.commit()


# ---------------------------------------------------------------------------
# Quote
# ---------------------------------------------------------------------------
def _odds_key(market: str, selection: str, line) -> tuple[str, str] | None:
    from .bets import odds_to_bet, prediction_key
    line = None if line is None or (isinstance(line, float) and np.isnan(line)) else float(line)
    b = odds_to_bet(market, selection, line)
    return None if b is None else prediction_key(*b)


def load_odds(db, match_id: int, before=None) -> pd.DataFrame:
    """Ultima quota di ogni bookmaker per selezione, rilevata prima di `before` (anti-leakage)."""
    rows = db.q("""
        SELECT DISTINCT ON (bookmaker, market, selection, COALESCE(line, -1))
               bookmaker, market, selection, line, price, fetched_at, is_closing
        FROM odds WHERE match_id = %s AND (%s::timestamptz IS NULL OR fetched_at <= %s::timestamptz OR is_closing)
        ORDER BY bookmaker, market, selection, COALESCE(line, -1), fetched_at DESC""",
                (match_id, before, before))
    df = pd.DataFrame(rows)
    if df.empty:
        return df
    df["price"] = pd.to_numeric(df["price"])
    df["line"] = pd.to_numeric(df["line"])
    return df


def compare_with_odds(db, match_id: int, markets: dict, before=None) -> list[dict]:
    if before is not None:
        before = pd.Timestamp(before).to_pydatetime()
    od = load_odds(db, match_id, before)
    if od.empty:
        return []
    # probabilità implicita senza margine (metodo di Shin) per bookmaker e mercato
    from .models.odds_math import shin
    od["grp"] = od["market"] + "|" + od["line"].fillna(-1).astype(str) + "|" + od["bookmaker"]
    od["implied"] = 0.0
    for _, g in od.groupby("grp"):
        if g["market"].iloc[0] == "DC" or len(g) < 2:      # doppia chance: esiti sovrapposti, solo 1/quota
            od.loc[g.index, "implied"] = (1 / g["price"]).clip(upper=1)
        else:
            od.loc[g.index, "implied"] = shin(g["price"].tolist())
    out = []
    for (market, selection, line), g in od.groupby(["market", "selection", od["line"].fillna(-1)]):
        key = _odds_key(market, selection, None if line == -1 else line)
        if not key or key[0] not in markets or key[1] not in markets[key[0]]:
            continue
        p = markets[key[0]][key[1]]
        avg, best = float(g["price"].mean()), float(g["price"].max())
        implied = float(g["implied"].mean())
        out.append({"mercato": key[0], "esito": key[1], "prob_modello": p, "prob_implicita": implied,
                    "differenza": p - implied, "quota_media": avg, "quota_migliore": best,
                    "valore_atteso_quota_media": p * avg - 1, "bookmaker": len(g)})
    return sorted(out, key=lambda x: -x["valore_atteso_quota_media"])
