"""Pronostici: probabilità per mercato + dati usati, campione, affidabilità, dati mancanti,
e confronto con le quote (probabilità implicita del mercato)."""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

import numpy as np
import pandas as pd

from .models.data import played_before
from .models.markets import count_markets, from_1x2, from_matrix
from .models.poisson import FormModel, ScoreModel
from .models.ratings import EloModel, LogisticModel, compute_features

MODEL_NAMES = {
    "dixon_coles": "Dixon-Coles",
    "poisson": "Poisson attacco/difesa",
    "elo": "Elo + logit ordinale",
    "logistica": "Regressione logistica",
    "forma": "Forma recente (ultime N)",
}
DEFAULT_PARAMS = {
    "dixon_coles": {"xi": 0.0019, "window_days": 730},
    "poisson": {"xi": 0.0019, "window_days": 730},
    "elo": {"k": 20.0},
    "logistica": {"C": 1.0},
    "forma": {"n": 10},
}
DISCLAIMER = ("Stime statistiche, non certezze: nessun modello garantisce profitti. "
              "Le probabilità dipendono dalla qualità e quantità dei dati disponibili.")


def make_model(name: str, params: dict | None = None):
    p = {**DEFAULT_PARAMS.get(name, {}), **(params or {})}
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
    if name in ("elo", "logistica"):
        if feats is None:
            feats = compute_features(df, **({"k": m.k} if name == "elo" else {}))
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


def predict_row(model, df: pd.DataFrame, row: dict, as_of) -> dict:
    """Pronostico per una partita (riga di load_matches) con un modello già stimato."""
    home, away = int(row["home_team_id"]), int(row["away_team_id"])
    out = {"model": model.name, "markets": {}, "missing": [], "lambdas": None}
    if isinstance(model, (ScoreModel, FormModel)):
        r = model.predict(home, away, neutral=is_neutral(row))
        if r is None:
            out["missing"].append("dati insufficienti per stimare il modello")
        else:
            out["markets"] = from_matrix(r["matrix"], r.get("ht_matrix"))
            out["lambdas"] = (r["lambda_home"], r["lambda_away"])
            out["missing"] += r["missing"]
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
    sh, sa = team_sample(df, home, as_of), team_sample(df, away, as_of)
    out["sample"] = {**getattr(model, "sample", {}), "partite_casa_ultimo_anno": sh, "partite_ospite_ultimo_anno": sa}
    out["reliability"] = reliability(min(sh, sa), out["missing"])
    out["disclaimer"] = DISCLAIMER
    return out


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
    res = predict_row(model, df, row, as_of)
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
    line = None if line is None or (isinstance(line, float) and np.isnan(line)) else float(line)
    if market == "1X2":
        return "1X2", {"H": "1", "D": "X", "A": "2"}[selection]
    if market == "DC":
        return "Doppia chance", selection
    if market == "BTTS":
        return "Gol/NoGol", {"Yes": "Gol", "No": "NoGol"}[selection]
    if market == "OU" and line is not None:
        return f"Over/Under {line}", selection
    if market == "OU_1H" and selection == "Over" and line is not None:
        return "Gol primo tempo", f"Over {line}"
    if market == "CORNERS_OU" and line is not None:
        return "Calci d'angolo (totale)", f"{selection} {line}"
    return None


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
    # probabilità implicita normalizzata (senza margine) per bookmaker e mercato
    od["inv"] = 1 / od["price"]
    od["grp"] = od["market"] + "|" + od["line"].fillna(-1).astype(str) + "|" + od["bookmaker"]
    od["implied"] = od["inv"] / od.groupby("grp")["inv"].transform("sum")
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
