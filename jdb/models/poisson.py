"""Modelli a punteggio: Poisson attacco/difesa (Maher), Dixon-Coles, modello di forma recente.

Tutti producono una matrice di probabilità dei risultati (gol casa x gol ospite)
da cui si ricavano i mercati (vedi markets.py).
"""
from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd
from scipy.optimize import minimize, minimize_scalar
from scipy.stats import poisson

from .data import played_before

MAX_GOALS = 10


@dataclass
class CountFit:
    """Modello log-lineare: y_home ~ Pois(exp(mu + home + att_h + def_a)), y_away ~ Pois(exp(mu + att_a + def_h))."""
    teams: dict[int, int]
    mu: float
    home: float
    att: np.ndarray
    dfn: np.ndarray
    n_obs: int
    team_counts: dict[int, int]
    dispersion: float = 1.0

    def rates(self, home_id: int, away_id: int, neutral: bool = False) -> tuple[float, float, list[str]]:
        missing = []
        ih, ia = self.teams.get(home_id), self.teams.get(away_id)
        if ih is None:
            missing.append("squadra di casa senza partite nel periodo di stima")
        if ia is None:
            missing.append("squadra ospite senza partite nel periodo di stima")
        ah = self.att[ih] if ih is not None else 0.0
        dh = self.dfn[ih] if ih is not None else 0.0
        aa = self.att[ia] if ia is not None else 0.0
        da = self.dfn[ia] if ia is not None else 0.0
        hadv = 0.0 if neutral else self.home
        return float(np.exp(self.mu + hadv + ah + da)), float(np.exp(self.mu + aa + dh)), missing


def fit_counts(train: pd.DataFrame, ycol_h: str, ycol_a: str, as_of, xi: float = 0.0019,
               window_days: int = 730, l2: float = 2.0) -> CountFit | None:
    """Stima di massima verosimiglianza pesata nel tempo (peso = exp(-xi * giorni fa)), con
    penalità L2 che riporta verso la media le squadre con poche partite."""
    as_of = pd.Timestamp(as_of)
    d = train[train[ycol_h].notna() & train[ycol_a].notna()]
    age = (as_of - d["kickoff_utc"]).dt.total_seconds() / 86400.0
    d = d[age <= window_days]
    age = age[age <= window_days]
    if len(d) < 30:
        return None
    w = np.exp(-xi * age.to_numpy())
    team_ids = pd.unique(pd.concat([d["home_team_id"], d["away_team_id"]]))
    idx = {int(t): i for i, t in enumerate(team_ids)}
    h = d["home_team_id"].map(idx).to_numpy()
    a = d["away_team_id"].map(idx).to_numpy()
    yh = d[ycol_h].to_numpy(float)
    ya = d[ycol_a].to_numpy(float)
    n = len(idx)
    wsum = w.sum()

    def unpack(x):
        return x[0], x[1], x[2:2 + n], x[2 + n:]

    def f(x):
        mu, hm, att, dfn = unpack(x)
        eh = mu + hm + att[h] + dfn[a]
        ea = mu + att[a] + dfn[h]
        lh, la = np.exp(eh), np.exp(ea)
        nll = np.sum(w * (lh - yh * eh)) + np.sum(w * (la - ya * ea))
        pen = l2 * (np.sum(att ** 2) + np.sum(dfn ** 2))
        rh, ra = w * (lh - yh), w * (la - ya)
        g = np.zeros_like(x)
        g[0] = rh.sum() + ra.sum()
        g[1] = rh.sum()
        ga = np.bincount(h, rh, n) + np.bincount(a, ra, n)
        gd = np.bincount(a, rh, n) + np.bincount(h, ra, n)
        g[2:2 + n] = ga + 2 * l2 * att
        g[2 + n:] = gd + 2 * l2 * dfn
        return (nll + pen) / wsum, g / wsum

    mean = max((yh.mean() + ya.mean()) / 2, 0.05)
    x0 = np.zeros(2 + 2 * n)
    x0[0] = np.log(mean)
    res = minimize(f, x0, jac=True, method="L-BFGS-B")
    mu, hm, att, dfn = unpack(res.x)
    # dispersione (varianza/media dei residui): >1 = sovradispersione
    lh = np.exp(mu + hm + att[h] + dfn[a])
    la = np.exp(mu + att[a] + dfn[h])
    disp = float(np.average(np.concatenate([(yh - lh) ** 2 / lh, (ya - la) ** 2 / la]),
                            weights=np.concatenate([w, w])))
    counts = pd.concat([d["home_team_id"], d["away_team_id"]]).value_counts()
    return CountFit(teams=idx, mu=float(mu), home=float(hm), att=att.copy(), dfn=dfn.copy(), n_obs=len(d),
                    team_counts={int(k): int(v) for k, v in counts.items()}, dispersion=disp)


def poisson_matrix(lh: float, la: float, max_goals: int = MAX_GOALS) -> np.ndarray:
    g = np.arange(max_goals + 1)
    m = np.outer(poisson.pmf(g, lh), poisson.pmf(g, la))
    return m / m.sum()


def dc_tau(m: np.ndarray, lh: float, la: float, rho: float) -> np.ndarray:
    m = m.copy()
    m[0, 0] *= 1 - lh * la * rho
    m[0, 1] *= 1 + lh * rho
    m[1, 0] *= 1 + la * rho
    m[1, 1] *= 1 - rho
    m = np.clip(m, 0, None)
    return m / m.sum()


def fit_rho(fit: CountFit, train: pd.DataFrame, as_of, xi: float, window_days: int) -> float:
    """Parametro di correlazione Dixon-Coles per i punteggi bassi (stima a due passi)."""
    as_of = pd.Timestamp(as_of)
    age = (as_of - train["kickoff_utc"]).dt.total_seconds() / 86400.0
    d = train[(age <= window_days)]
    d = d[(d["reg_home"] <= 1) & (d["reg_away"] <= 1)]
    if len(d) < 20:
        return 0.0
    w = np.exp(-xi * ((as_of - d["kickoff_utc"]).dt.total_seconds() / 86400.0).to_numpy())
    lam = np.array([fit.rates(int(r.home_team_id), int(r.away_team_id))[:2]
                    for r in d[["home_team_id", "away_team_id"]].itertuples()])
    lh, la = lam[:, 0], lam[:, 1]
    x, y = d["reg_home"].to_numpy(), d["reg_away"].to_numpy()

    def nll(rho):
        t = np.where((x == 0) & (y == 0), 1 - lh * la * rho,
            np.where((x == 0) & (y == 1), 1 + lh * rho,
            np.where((x == 1) & (y == 0), 1 + la * rho, 1 - rho)))
        if np.any(t <= 0):
            return 1e9
        return -np.sum(w * np.log(t))

    return float(minimize_scalar(nll, bounds=(-0.25, 0.25), method="bounded").x)


# ---------------------------------------------------------------------------
# Modelli pronti all'uso: ognuno espone fit(df, as_of) e predict(home, away)
# ---------------------------------------------------------------------------
def corner_share(train: pd.DataFrame, min_matches: int = 30) -> float | None:
    """Quota dei corner battuti nel 1° tempo, se ci sono abbastanza partite con statistiche per tempo."""
    if "h_corners_1h" not in train:
        return None
    d = train[train["h_corners_1h"].notna() & train["a_corners_1h"].notna() & train["h_corners"].notna()].tail(3000)
    tot = (d["h_corners"] + d["a_corners"]).sum()
    if len(d) < min_matches or tot <= 0:
        return None
    return float(min(0.6, max(0.3, (d["h_corners_1h"] + d["a_corners_1h"]).sum() / tot)))


@dataclass
class ScoreModel:
    name: str = "poisson"
    xi: float = 0.0019
    window_days: int = 730
    l2: float = 2.0
    dixon_coles: bool = False
    fit_: CountFit | None = None
    rho: float = 0.0
    first_half_share: float = 0.44
    corner_share: float | None = None
    aux: dict = field(default_factory=dict)
    sample: dict = field(default_factory=dict)

    def fit(self, df: pd.DataFrame, as_of) -> "ScoreModel":
        train = played_before(df, as_of)
        self.fit_ = fit_counts(train, "reg_home", "reg_away", as_of, self.xi, self.window_days, self.l2)
        if self.fit_ and self.dixon_coles:
            self.rho = fit_rho(self.fit_, train, as_of, self.xi, self.window_days)
        ht = train[train["ht_home"].notna()].tail(3000)
        tot = (ht["reg_home"] + ht["reg_away"]).sum()
        if tot > 50:
            self.first_half_share = float((ht["ht_home"] + ht["ht_away"]).sum() / tot)
        self.corner_share = corner_share(train)
        # modelli ausiliari per corner, tiri in porta, cartellini (solo se ci sono dati)
        for key, (ch, ca) in {"corners": ("h_corners", "a_corners"), "sot": ("h_sot", "a_sot"),
                              "cards": ("h_cards", "a_cards")}.items():
            self.aux[key] = fit_counts(train, ch, ca, as_of, self.xi, self.window_days, self.l2)
        self.sample = {"partite_stima": self.fit_.n_obs if self.fit_ else 0,
                       "finestra_giorni": self.window_days, "decadimento_xi": self.xi,
                       "dati_fino_a": str(pd.Timestamp(as_of))}
        return self

    def predict(self, home_id: int, away_id: int, neutral: bool = False) -> dict | None:
        if self.fit_ is None:
            return None
        lh, la, missing = self.fit_.rates(home_id, away_id, neutral)
        m = poisson_matrix(lh, la)
        if self.dixon_coles:
            m = dc_tau(m, lh, la, self.rho)
        s = self.first_half_share
        out = {"matrix": m, "lambda_home": lh, "lambda_away": la, "missing": missing,
               "ht_matrix": poisson_matrix(lh * s, la * s),
               "team_samples": {"casa": self.fit_.team_counts.get(home_id, 0),
                                "ospite": self.fit_.team_counts.get(away_id, 0)},
               "aux": {}}
        for key, f in self.aux.items():
            if f is None:
                out["missing"].append(f"statistiche '{key}' insufficienti per stimare il mercato")
                continue
            ah, aa, _ = f.rates(home_id, away_id, neutral)
            out["aux"][key] = {"mean_home": ah, "mean_away": aa, "dispersion": f.dispersion,
                               "samples": {"casa": f.team_counts.get(home_id, 0), "ospite": f.team_counts.get(away_id, 0)},
                               "n_obs": f.n_obs}
        return out


@dataclass
class FormModel:
    """Modello di forma recente: medie gol fatti/subiti nelle ultime n partite (casa/trasferta)."""
    name: str = "forma"
    n: int = 10
    stats: dict = field(default_factory=dict)
    league_avg: tuple[float, float] = (1.4, 1.1)
    sample: dict = field(default_factory=dict)
    first_half_share: float = 0.44

    def fit(self, df: pd.DataFrame, as_of) -> "FormModel":
        self.train = played_before(df, as_of).tail(4000)
        t = self.train.tail(1500)
        if len(t):
            self.league_avg = (float(t["reg_home"].mean()), float(t["reg_away"].mean()))
        self.sample = {"partite_per_squadra": self.n, "dati_fino_a": str(pd.Timestamp(as_of))}
        return self

    def _team(self, team_id: int):
        tr = self.train
        h = tr[tr["home_team_id"] == team_id][["kickoff_utc", "reg_home", "reg_away"]].rename(
            columns={"reg_home": "gf", "reg_away": "ga"})
        a = tr[tr["away_team_id"] == team_id][["kickoff_utc", "reg_away", "reg_home"]].rename(
            columns={"reg_away": "gf", "reg_home": "ga"})
        return pd.concat([h, a]).sort_values("kickoff_utc").tail(self.n)

    def predict(self, home_id: int, away_id: int, neutral: bool = False) -> dict | None:
        th, ta = self._team(home_id), self._team(away_id)
        missing = []
        lh_avg, la_avg = self.league_avg
        base = (lh_avg + la_avg) / 2
        if len(th) < 3 or len(ta) < 3:
            missing.append("meno di 3 partite recenti per almeno una squadra")
            if len(th) == 0 or len(ta) == 0:
                return None
        # forza relativa rispetto alla media, combinata in modo moltiplicativo
        att_h, def_h = th["gf"].mean() / base, th["ga"].mean() / base
        att_a, def_a = ta["gf"].mean() / base, ta["ga"].mean() / base
        hf = 1.0 if neutral else lh_avg / base
        af = 1.0 if neutral else la_avg / base
        lh = max(0.05, base * hf * att_h * def_a)
        la = max(0.05, base * af * att_a * def_h)
        s = self.first_half_share
        return {"matrix": poisson_matrix(lh, la), "ht_matrix": poisson_matrix(lh * s, la * s),
                "lambda_home": lh, "lambda_away": la, "missing": missing,
                "team_samples": {"casa": len(th), "ospite": len(ta)}, "aux": {}}
