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


# ---------------------------------------------------------------------------
# Mercati estesi: tempi, squadre, multigol, handicap, primo/ultimo gol, corner per tempo
# ---------------------------------------------------------------------------
HALVES = ("1° tempo", "2° tempo")
MULTIGOL = ("1-2", "1-3", "1-4", "1-5", "1-6", "2-3", "2-4", "2-5", "2-6", "3-4", "3-5", "3-6", "4-5", "4-6", "5-6", "7+")
MULTIGOL_TEAM = ("0-1", "1-2", "1-3", "1-4", "2-3", "2-4", "3-5")
MULTIGOL_HALF = ("0-1", "1-2", "1-3", "2-3", "2-4")
HANDICAPS = (-2, -1, 1, 2)
TEAM_LINES = (0.5, 1.5, 2.5)
HALF_LINES = (0.5, 1.5, 2.5)
CORNER_TEAM_LINES = (3.5, 4.5, 5.5, 6.5)
CORNER_HALF_LINES = (3.5, 4.5, 5.5)
CORNER_BOTH_HALVES = (3, 4, 5)
DEFAULT_CORNER_SHARE = 0.47      # quota media dei corner nel 1° tempo se mancano i dati per tempo


def parse_range(r: str) -> tuple[int, int]:
    """'2-4' -> (2, 4); '7+' -> (7, 99)."""
    if r.endswith("+"):
        return int(r[:-1]), 99
    a, b = r.split("-")
    return int(a), int(b)


def _yn(p: float) -> dict:
    return {"Sì": float(p), "No": float(1 - p)}


def _x12(m: np.ndarray) -> dict:
    i, j = np.indices(m.shape)
    return {"1": float(m[i > j].sum()), "X": float(np.trace(m)), "2": float(m[i < j].sum())}


def _ranges(p: np.ndarray, ranges) -> dict:
    k = np.arange(len(p))
    out = {}
    for r in ranges:
        a, b = parse_range(r)
        out[r] = float(p[(k >= a) & (k <= b)].sum())
    return out


def _over(p: np.ndarray, line: float) -> dict:
    k = np.arange(len(p))
    o = float(p[k > line].sum())
    return {"Over": o, "Under": 1 - o}


def _marg(m: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Distribuzioni: gol casa, gol ospite, gol totali."""
    n = m.shape[0]
    i, j = np.indices(m.shape)
    tot = np.bincount((i + j).ravel(), weights=m.ravel(), minlength=2 * n - 1)
    return m.sum(1), m.sum(0), tot


def _count_pmf(mean: float, dispersion: float, max_k: int = 30) -> np.ndarray:
    return total_count_dist(max(mean, 1e-6), dispersion, max_k)


def extended(m: np.ndarray, h1: np.ndarray, h2: np.ndarray, lh: float, la: float,
             aux: dict | None = None, corner_share: float | None = None) -> tuple[dict, list[str]]:
    """m: matrice risultato finale (90'); h1/h2: matrici dei gol nel 1° e 2° tempo (indipendenti tra loro);
    lh/la: gol attesi. Restituisce (mercati, note sui dati mancanti)."""
    out: dict[str, dict] = {}
    notes: list[str] = []
    ph, pa, ptot = _marg(m)
    i, j = np.indices(m.shape)

    # --- gol totali e per squadra ---
    out["Over/Under 0.5"] = _over(ptot, 0.5)
    out["Over/Under 4.5"] = _over(ptot, 4.5)
    out["Multigol"] = _ranges(ptot, MULTIGOL)
    for name, p in (("casa", ph), ("ospite", pa)):
        out[f"Multigol {name}"] = _ranges(p, MULTIGOL_TEAM)
        for line in TEAM_LINES:
            out[f"Over/Under {name} {line}"] = _over(p, line)
        out[f"{name.capitalize()} segna"] = _yn(1 - p[0])
    for n_ in (2, 3):
        out[f"Entrambe segnano almeno {n_}"] = _yn(float(m[n_:, n_:].sum()))

    # --- handicap europeo (1X2 con handicap sulla squadra di casa) ---
    for hcp in HANDICAPS:
        d = i + hcp - j
        out[f"Handicap 1X2 casa {hcp:+d}"] = {"1": float(m[d > 0].sum()), "X": float(m[d == 0].sum()),
                                             "2": float(m[d < 0].sum())}

    # --- primo e ultimo gol (processo di Poisson con intensità costanti) ---
    p0 = float(m[0, 0])
    share_h = lh / (lh + la) if lh + la > 0 else 0.5
    team_first = {"Casa": (1 - p0) * share_h, "Ospite": (1 - p0) * (1 - share_h), "Nessun gol": p0}
    out["Primo gol"] = team_first
    out["Ultimo gol"] = dict(team_first)

    # --- tempi ---
    for half, hm in zip(HALVES, (h1, h2)):
        hh, ha, ht = _marg(hm)
        out[f"1X2 {half}"] = _x12(hm)
        for line in HALF_LINES:
            out[f"Over/Under {half} {line}"] = _over(ht, line)
        out[f"Gol/NoGol {half}"] = {"Gol": float(hm[1:, 1:].sum()), "NoGol": float(1 - hm[1:, 1:].sum())}
        out[f"Multigol {half}"] = _ranges(ht, MULTIGOL_HALF)
        out[f"Casa segna {half}"] = _yn(1 - hh[0])
        out[f"Ospite segna {half}"] = _yn(1 - ha[0])
    h1h, h1a, h1t = _marg(h1)
    h2h, h2a, h2t = _marg(h2)
    out["Casa segna in entrambi i tempi"] = _yn((1 - h1h[0]) * (1 - h2h[0]))
    out["Ospite segna in entrambi i tempi"] = _yn((1 - h1a[0]) * (1 - h2a[0]))
    out["Gol in entrambi i tempi"] = _yn((1 - h1t[0]) * (1 - h2t[0]))
    # tempo con più gol
    joint = np.outer(h1t, h2t)
    a_, b_ = np.indices(joint.shape)
    out["Tempo con più gol"] = {"1° tempo": float(joint[a_ > b_].sum()), "2° tempo": float(joint[a_ < b_].sum()),
                                "Uguale": float(np.trace(joint))}
    # parziale/finale: risultato al 45' e al 90' (somma dei due tempi)
    n = h1.shape[0]
    pf = {f"{x}/{y}": 0.0 for x in "1X2" for y in "1X2"}
    s = lambda a, b: "1" if a > b else ("X" if a == b else "2")
    for a1 in range(n):
        for b1 in range(n):
            p1 = h1[a1, b1]
            if p1 < 1e-9:
                continue
            for a2 in range(n):
                for b2 in range(n):
                    p2 = h2[a2, b2]
                    if p2 < 1e-9:
                        continue
                    pf[f"{s(a1, b1)}/{s(a1 + a2, b1 + b2)}"] += p1 * p2
    tot_pf = sum(pf.values())
    out["Parziale/Finale"] = {k: float(v / tot_pf) for k, v in pf.items()}

    # --- corner per squadra, per tempo, 1X2 corner ---
    c = (aux or {}).get("corners")
    if c and min(c["samples"].values()) >= MIN_AUX_SAMPLES:
        disp = c["dispersion"]
        mh, ma = c["mean_home"], c["mean_away"]
        if corner_share is None:
            corner_share = DEFAULT_CORNER_SHARE
            notes.append("corner per tempo: quota del 1° tempo stimata (mancano statistiche per tempo)")
        pch, pca = _count_pmf(mh, disp), _count_pmf(ma, disp)
        out["Corner casa"] = {f"{k} {line}": v for line in CORNER_TEAM_LINES for k, v in _over(pch, line).items()}
        out["Corner ospite"] = {f"{k} {line}": v for line in CORNER_TEAM_LINES for k, v in _over(pca, line).items()}
        cm = np.outer(pch, pca)
        out["Corner 1X2"] = _x12(cm)
        tot = mh + ma
        p1 = _count_pmf(tot * corner_share, disp)
        p2 = _count_pmf(tot * (1 - corner_share), disp)
        out["Corner 1° tempo"] = {f"{k} {line}": v for line in CORNER_HALF_LINES for k, v in _over(p1, line).items()}
        out["Corner 2° tempo"] = {f"{k} {line}": v for line in CORNER_HALF_LINES for k, v in _over(p2, line).items()}
        k = np.arange(len(p1))
        for n_ in CORNER_BOTH_HALVES:
            out[f"Corner in entrambi i tempi almeno {n_}"] = _yn(float(p1[k >= n_].sum() * p2[k >= n_].sum()))
    return out, notes
