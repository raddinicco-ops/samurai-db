"""Elo e regressione logistica. Le feature di ogni partita sono calcolate solo
con le partite precedenti (scansione cronologica), quindi niente leakage."""
from __future__ import annotations

from collections import defaultdict, deque
from dataclasses import dataclass, field

import numpy as np
import pandas as pd
from scipy.optimize import minimize
from scipy.special import expit

from .data import played_before

TIER_START = {"J1": 1550.0, "J2": 1450.0, "EC": 1300.0}


def compute_features(df: pd.DataFrame, k: float = 20.0, home_adv: float = 60.0,
                     season_regress: float = 0.2) -> pd.DataFrame:
    """Per ogni partita (anche future) restituisce Elo pre-partita e forma recente,
    usando solo le partite giocate prima del calcio d'inizio."""
    elo: dict[int, float] = {}
    last_season: dict[int, int] = {}
    hist: dict[int, deque] = defaultdict(lambda: deque(maxlen=10))
    out = []
    df = df.sort_values(["kickoff_utc", "match_id"])
    # le partite con lo stesso orario non devono vedersi a vicenda: aggiorniamo a blocchi
    for _, block in df.groupby("kickoff_utc", sort=True):
        updates = []
        for r in block.itertuples(index=False):
            for t in (r.home_team_id, r.away_team_id):
                if t not in elo:
                    elo[t] = TIER_START.get(r.competition_code, 1450.0)
                elif r.competition_kind == "league" and last_season.get(t) not in (None, r.season_id):
                    elo[t] = elo[t] * (1 - season_regress) + 1500.0 * season_regress
                if r.competition_kind == "league":
                    last_season[t] = r.season_id
            hh, ha = hist[r.home_team_id], hist[r.away_team_id]

            def agg(h, i):
                return np.mean([x[i] for x in h]) if h else np.nan
            out.append({
                "match_id": r.match_id,
                "elo_home": elo[r.home_team_id], "elo_away": elo[r.away_team_id],
                "elo_diff": elo[r.home_team_id] + (0 if r.competition_kind == "cup" else home_adv) - elo[r.away_team_id],
                "h_pts5": agg(list(hh)[-5:], 0), "a_pts5": agg(list(ha)[-5:], 0),
                "h_gf10": agg(hh, 1), "h_ga10": agg(hh, 2), "a_gf10": agg(ha, 1), "a_ga10": agg(ha, 2),
                "h_n": len(hh), "a_n": len(ha),
            })
            if r.usable:
                updates.append(r)
        for r in updates:
            gh, ga = r.reg_home, r.reg_away
            exp_h = 1 / (1 + 10 ** (-(elo[r.home_team_id] + home_adv - elo[r.away_team_id]) / 400))
            res = 1.0 if gh > ga else 0.5 if gh == ga else 0.0
            mult = np.log(abs(gh - ga) + 1) + 1 if gh != ga else 1.0
            delta = k * mult * (res - exp_h)
            elo[r.home_team_id] += delta
            elo[r.away_team_id] -= delta
            pts_h = 3 if gh > ga else 1 if gh == ga else 0
            pts_a = 3 if ga > gh else 1 if gh == ga else 0
            hist[r.home_team_id].append((pts_h, gh, ga))
            hist[r.away_team_id].append((pts_a, ga, gh))
    return pd.DataFrame(out).set_index("match_id")


def _outcome(df):
    return np.where(df["reg_home"] > df["reg_away"], 0, np.where(df["reg_home"] == df["reg_away"], 1, 2))


@dataclass
class EloModel:
    """Elo + logit ordinale (casa/pareggio/ospite) stimato sulle partite passate."""
    name: str = "elo"
    k: float = 20.0
    home_adv: float = 60.0
    params: np.ndarray | None = None
    feats: pd.DataFrame | None = None
    sample: dict = field(default_factory=dict)

    def fit(self, df: pd.DataFrame, as_of, feats: pd.DataFrame | None = None) -> "EloModel":
        self.feats = feats if feats is not None else compute_features(df, self.k, self.home_adv)
        tr = played_before(df, as_of).tail(3000)
        if len(tr) < 50:
            self.params = None
            return self
        x = self.feats.loc[tr["match_id"], "elo_diff"].to_numpy() / 100.0
        y = _outcome(tr)

        def nll(p):
            b, c1, gap = p
            c2 = c1 + abs(gap)
            p_a = expit(c1 - b * x)          # ospite
            p_ad = expit(c2 - b * x)         # ospite o pareggio
            probs = np.stack([1 - p_ad, p_ad - p_a, p_a], axis=1).clip(1e-9, 1)
            return -np.log(probs[np.arange(len(y)), y]).sum()

        self.params = minimize(nll, np.array([0.5, -0.8, 0.6]), method="Nelder-Mead").x
        self.sample = {"partite_stima": len(tr), "dati_fino_a": str(pd.Timestamp(as_of))}
        return self

    def predict_1x2(self, match_id: int) -> tuple[float, float, float] | None:
        if self.params is None or match_id not in self.feats.index:
            return None
        b, c1, gap = self.params
        x = self.feats.loc[match_id, "elo_diff"] / 100.0
        p_a = expit(c1 - b * x)
        p_ad = expit(c1 + abs(gap) - b * x)
        return float(1 - p_ad), float(p_ad - p_a), float(p_a)


FEATURES = ["elo_diff", "h_pts5", "a_pts5", "h_gf10", "h_ga10", "a_gf10", "a_ga10"]


@dataclass
class LogisticModel:
    """Regressione logistica multinomiale (1X2) + binaria (Over 2.5, Gol/NoGol)."""
    name: str = "logistica"
    C: float = 1.0
    models: dict = field(default_factory=dict)
    feats: pd.DataFrame | None = None
    sample: dict = field(default_factory=dict)

    def fit(self, df: pd.DataFrame, as_of, feats: pd.DataFrame | None = None) -> "LogisticModel":
        from sklearn.linear_model import LogisticRegression
        from sklearn.pipeline import make_pipeline
        from sklearn.preprocessing import StandardScaler

        self.feats = feats if feats is not None else compute_features(df)
        tr = played_before(df, as_of).tail(4000)
        X = self.feats.loc[tr["match_id"], FEATURES]
        ok = X.notna().all(axis=1).to_numpy()
        tr, X = tr[ok], X[ok]
        self.models = {}
        if len(tr) < 100:
            return self
        targets = {"1x2": _outcome(tr),
                   "over25": ((tr["reg_home"] + tr["reg_away"]) > 2.5).astype(int).to_numpy(),
                   "btts": ((tr["reg_home"] > 0) & (tr["reg_away"] > 0)).astype(int).to_numpy()}
        for key, y in targets.items():
            m = make_pipeline(StandardScaler(), LogisticRegression(C=self.C, max_iter=500))
            m.fit(X.to_numpy(), y)
            self.models[key] = m
        self.sample = {"partite_stima": len(tr), "dati_fino_a": str(pd.Timestamp(as_of))}
        return self

    def predict(self, match_id: int) -> dict | None:
        if not self.models or match_id not in self.feats.index:
            return None
        x = self.feats.loc[[match_id], FEATURES]
        if x.isna().any(axis=1).iloc[0]:
            return None
        x = x.to_numpy()
        out = {}
        p = self.models["1x2"].predict_proba(x)[0]
        classes = list(self.models["1x2"].classes_)
        out["1x2"] = tuple(float(p[classes.index(c)]) if c in classes else 0.0 for c in (0, 1, 2))
        out["over25"] = float(self.models["over25"].predict_proba(x)[0][1])
        out["btts"] = float(self.models["btts"].predict_proba(x)[0][1])
        return out
