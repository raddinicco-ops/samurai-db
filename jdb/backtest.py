"""Backtest walk-forward senza leakage.

- Le partite di test sono divise in blocchi settimanali; il modello viene stimato
  solo con partite iniziate prima dell'inizio del blocco.
- I parametri (es. decadimento temporale) si scelgono su stagioni di TUNING che
  devono finire prima dell'inizio delle stagioni di TEST: mai sulle stesse partite.
- ROI/yield solo se ci sono quote reali rilevate prima del calcio d'inizio.
"""
from __future__ import annotations

import itertools
import math
from collections import defaultdict

import numpy as np
import pandas as pd

from .models.ratings import compute_features
from .predict import fit_model, predict_row

GRIDS = {
    "poisson": [{"xi": x} for x in (0.0, 0.001, 0.0019, 0.003)],
    "dixon_coles": [{"xi": x} for x in (0.0, 0.001, 0.0019, 0.003)],
    "elo": [{"k": k} for k in (15.0, 20.0, 30.0)],
    "logistica": [{"C": c} for c in (0.1, 1.0, 10.0)],
    "forma": [{"n": n} for n in (5, 10, 20)],
    "ensemble": [{}],
}
EPS = 1e-12


def _blocks(test: pd.DataFrame):
    week = test["kickoff_utc"].dt.tz_convert("Asia/Tokyo").dt.tz_localize(None).dt.to_period("W")
    for _, g in test.groupby(week, sort=True):
        yield g["kickoff_utc"].min(), g


def walk_forward(df: pd.DataFrame, model: str, params: dict, test: pd.DataFrame, feats=None) -> pd.DataFrame:
    rows = []
    if model in ("elo", "logistica", "ensemble"):
        feats = compute_features(df, **({"k": params.get("k", 20.0)} if model == "elo" else {}))
    for start, block in _blocks(test):
        m = fit_model(df, model, start, params, feats=feats)
        for r in block.to_dict("records"):
            pr = predict_row(m, df, r, start)
            mk = pr["markets"]
            if "1X2" not in mk:
                continue
            rows.append({"match_id": r["match_id"], "competition_code": r["competition_code"],
                         "season_label": r["season_label"], "kickoff_utc": r["kickoff_utc"],
                         "gh": r["reg_home"], "ga": r["reg_away"],
                         "p1": mk["1X2"]["1"], "pX": mk["1X2"]["X"], "p2": mk["1X2"]["2"],
                         "pO25": (mk.get("Over/Under 2.5") or {}).get("Over"),
                         "pBTTS": (mk.get("Gol/NoGol") or {}).get("Gol"),
                         "reliability": pr["reliability"]})
    return pd.DataFrame(rows)


def metrics(pred: pd.DataFrame, base: np.ndarray | None = None) -> dict:
    if pred.empty:
        return {"partite": 0}
    y = np.where(pred["gh"] > pred["ga"], 0, np.where(pred["gh"] == pred["ga"], 1, 2))
    P = pred[["p1", "pX", "p2"]].to_numpy()
    P = P / P.sum(axis=1, keepdims=True)
    onehot = np.eye(3)[y]
    out = {
        "partite": int(len(pred)),
        "1X2_accuratezza": float((P.argmax(1) == y).mean()),
        "1X2_brier": float(((P - onehot) ** 2).sum(1).mean()),
        "1X2_logloss": float(-np.log(np.clip(P[np.arange(len(y)), y], EPS, 1)).mean()),
        "1X2_brier_riferimento": None,
    }
    # riferimento ingenuo: frequenze 1/X/2 storiche (precedenti al test), uguali per ogni partita
    if base is None:
        base = onehot.mean(0)
    out["1X2_brier_riferimento"] = float(((base - onehot) ** 2).sum(1).mean())
    for col, target, name in (("pO25", (pred["gh"] + pred["ga"]) > 2.5, "Over2.5"),
                              ("pBTTS", (pred["gh"] > 0) & (pred["ga"] > 0), "GolNoGol")):
        ok = pred[col].notna()
        if ok.sum() == 0:
            continue
        p = pred.loc[ok, col].to_numpy(float).clip(EPS, 1 - EPS)
        t = target[ok].to_numpy(float)
        out[f"{name}_accuratezza"] = float(((p > 0.5) == t).mean())
        out[f"{name}_brier"] = float(((p - t) ** 2).mean())
        out[f"{name}_logloss"] = float(-(t * np.log(p) + (1 - t) * np.log(1 - p)).mean())
    return out


def betting(db, pred: pd.DataFrame, min_edge: float = 0.05, bankroll: float = 100.0) -> dict:
    """Puntata fissa di 1 unità su ogni esito 1X2 / Over-Under 2.5 con valore atteso > min_edge,
    alla quota media dei bookmaker rilevata prima del calcio d'inizio."""
    if pred.empty:
        return {"nota": "nessuna previsione"}
    ids = [int(x) for x in pred["match_id"]]
    rows = db.q("""
        SELECT o.match_id, o.market, o.selection, o.line, AVG(o.price) AS price
        FROM (SELECT DISTINCT ON (od.match_id, od.bookmaker, od.market, od.selection, COALESCE(od.line,-1))
                     od.* FROM odds od JOIN matches m ON m.id = od.match_id
              WHERE od.match_id = ANY(%s) AND (od.fetched_at <= m.kickoff_utc OR od.is_closing)
              ORDER BY od.match_id, od.bookmaker, od.market, od.selection, COALESCE(od.line,-1), od.fetched_at DESC) o
        WHERE (o.market = '1X2') OR (o.market = 'OU' AND o.line = 2.5)
        GROUP BY o.match_id, o.market, o.selection, o.line""", (ids,))
    if not rows:
        return {"nota": "nessuna quota storica disponibile: ROI e yield non calcolabili (non vengono inventate quote)"}
    od = pd.DataFrame(rows)
    od["price"] = pd.to_numeric(od["price"])
    pm = pred.set_index("match_id")
    bets = []
    for r in od.itertuples():
        if r.match_id not in pm.index:
            continue
        p = pm.loc[r.match_id]
        if r.market == "1X2":
            prob = {"H": p.p1, "D": p.pX, "A": p.p2}[r.selection]
            win = {"H": p.gh > p.ga, "D": p.gh == p.ga, "A": p.gh < p.ga}[r.selection]
        else:
            if p.pO25 is None or (isinstance(p.pO25, float) and math.isnan(p.pO25)):
                continue
            prob = p.pO25 if r.selection == "Over" else 1 - p.pO25
            win = (p.gh + p.ga > 2.5) == (r.selection == "Over")
        ev = prob * r.price - 1
        if ev > min_edge:
            bets.append({"match_id": r.match_id, "mercato": r.market, "esito": r.selection, "quota": r.price,
                         "prob": prob, "ev": ev, "profitto": (r.price - 1) if win else -1.0})
    if not bets:
        return {"scommesse": 0, "nota": f"nessun esito con valore atteso > {min_edge:.0%}"}
    b = pd.DataFrame(bets)
    profit = float(b["profitto"].sum())
    return {"scommesse": int(len(b)), "puntata_totale": float(len(b)), "profitto_unita": profit,
            "yield": profit / len(b),                      # profitto / somma puntata
            "roi_su_bankroll": profit / bankroll,          # profitto / bankroll iniziale (100 unità)
            "quota_media": float(b["quota"].mean()), "soglia_valore": min_edge,
            "partite_con_quote": int(od["match_id"].nunique())}


def run_backtest(db, df: pd.DataFrame, model: str, test_seasons: list[int], tune_seasons: list[int] | None = None,
                 params: dict | None = None, min_edge: float = 0.05, save: bool = True) -> dict:
    test = df[df["season_id"].isin(test_seasons) & df["usable"]]
    if test.empty:
        raise ValueError("nessuna partita giocata nelle stagioni di test")
    chosen, tuning = dict(params or {}), []
    if tune_seasons:
        if set(tune_seasons) & set(test_seasons):
            raise ValueError("le stagioni di tuning e di test devono essere diverse")
        tune = df[df["season_id"].isin(tune_seasons) & df["usable"]]
        if tune.empty:
            raise ValueError("nessuna partita nelle stagioni di tuning")
        if tune["kickoff_utc"].max() >= test["kickoff_utc"].min():
            raise ValueError("le stagioni di tuning devono terminare prima dell'inizio di quelle di test")
        best = None
        for grid_p in GRIDS.get(model, [{}]):
            p = {**chosen, **grid_p}
            mt = metrics(walk_forward(df, model, p, tune))
            tuning.append({"params": p, "logloss": mt.get("1X2_logloss")})
            if mt.get("1X2_logloss") is not None and (best is None or mt["1X2_logloss"] < best[0]):
                best = (mt["1X2_logloss"], p)
        chosen = best[1] if best else chosen
    pred = walk_forward(df, model, chosen, test)
    hist = df[df["usable"] & (df["kickoff_utc"] < test["kickoff_utc"].min())]
    base = None
    if len(hist) >= 50:
        base = np.array([(hist["reg_home"] > hist["reg_away"]).mean(), (hist["reg_home"] == hist["reg_away"]).mean(),
                         (hist["reg_home"] < hist["reg_away"]).mean()])
    res = {"modello": model, "parametri": chosen, "tuning": tuning, "globale": metrics(pred, base),
           "per_competizione": {k: metrics(g, base) for k, g in pred.groupby("competition_code")},
           "per_stagione": {f"{c} {s}": metrics(g, base)
                            for (c, s), g in pred.groupby(["competition_code", "season_label"])},
           "scommesse": betting(db, pred, min_edge)}
    if save:
        db.exec("""INSERT INTO backtest_runs(model, params, tune_seasons, test_seasons, metrics, n_matches)
                   VALUES (%s,%s,%s,%s,%s,%s)""",
                (model, db.json(chosen), db.json(tune_seasons), db.json(test_seasons),
                 db.json({k: v for k, v in res.items() if k != "modello"}), int(len(pred))))
        db.commit()
    res["_pred"] = pred
    return res
