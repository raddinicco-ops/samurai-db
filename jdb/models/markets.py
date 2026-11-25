"""Dalle distribuzioni dei modelli ai mercati di scommessa."""
from __future__ import annotations

import numpy as np
from scipy.stats import nbinom, poisson

GOAL_LINES = (1.5, 2.5, 3.5)
COUNT_LINES = {"corners": (7.5, 8.5, 9.5, 10.5, 11.5), "sot": (6.5, 7.5, 8.5, 9.5), "cards": (2.5, 3.5, 4.5, 5.5)}
MIN_AUX_SAMPLES = 8


def from_matrix(m: np.ndarray, ht: np.ndarray | None = None) -> dict:
    n = m.shape[0]
    i, j = np.indices(m.shape)
    tot = i + j
    ph, pd_, pa = float(m[i > j].sum()), float(np.trace(m)), float(m[i < j].sum())
    out = {
        "1X2": {"1": ph, "X": pd_, "2": pa},
        "Doppia chance": {"1X": ph + pd_, "12": ph + pa, "X2": pd_ + pa},
        "Gol/NoGol": {"Gol": float(m[1:, 1:].sum()), "NoGol": float(1 - m[1:, 1:].sum())},
    }
    for line in GOAL_LINES:
        over = float(m[tot > line].sum())
        out[f"Over/Under {line}"] = {"Over": over, "Under": 1 - over}
    flat = [((a, b), float(m[a, b])) for a in range(n) for b in range(n)]
    flat.sort(key=lambda x: -x[1])
    out["Risultato esatto (top 10)"] = {f"{a}-{b}": p for (a, b), p in flat[:10]}
    if ht is not None:
        hi, hj = np.indices(ht.shape)
        htot = hi + hj
        out["Gol primo tempo"] = {"Over 0.5": float(ht[htot > 0.5].sum()), "Over 1.5": float(ht[htot > 1.5].sum())}
        out["1X2 primo tempo"] = {"1": float(ht[hi > hj].sum()), "X": float(np.trace(ht)), "2": float(ht[hi < hj].sum())}
    return out


def total_count_dist(mean: float, dispersion: float, max_k: int = 40) -> np.ndarray:
    """Distribuzione del totale: Poisson se non c'è sovradispersione, altrimenti binomiale negativa."""
    k = np.arange(max_k + 1)
    if dispersion <= 1.05:
        p = poisson.pmf(k, mean)
    else:
        var = mean * dispersion
        r = mean ** 2 / (var - mean)
        p = nbinom.pmf(k, r, r / (r + mean))
    return p / p.sum()


def count_markets(aux: dict) -> tuple[dict, list[str], dict]:
    out, missing, expected = {}, [], {}
    labels = {"corners": "Calci d'angolo", "sot": "Tiri in porta", "cards": "Cartellini"}
    for key, a in aux.items():
        if min(a["samples"].values()) < MIN_AUX_SAMPLES:
            missing.append(f"{labels[key]}: meno di {MIN_AUX_SAMPLES} partite con statistiche per una squadra")
            continue
        mean = a["mean_home"] + a["mean_away"]
        p = total_count_dist(mean, a["dispersion"])
        k = np.arange(len(p))
        expected[labels[key]] = round(mean, 2)
        mk = {}
        for line in COUNT_LINES[key]:
            over = float(p[k > line].sum())
            mk[f"Over {line}"] = over
            mk[f"Under {line}"] = 1 - over
        out[f"{labels[key]} (totale)"] = mk
    return out, missing, expected


def from_1x2(p: tuple[float, float, float]) -> dict:
    ph, pd_, pa = p
    return {"1X2": {"1": ph, "X": pd_, "2": pa},
            "Doppia chance": {"1X": ph + pd_, "12": ph + pa, "X2": pd_ + pa}}
