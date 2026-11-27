"""Caricamento dati per i modelli: una riga per partita, con statistiche di casa e trasferta."""
from __future__ import annotations

import pandas as pd

MATCHES_SQL = """
SELECT vm.id AS match_id, vm.competition_code, vm.competition_kind, vm.season_id, vm.season_label,
       vm.kickoff_utc, vm.stage, vm.round_label, vm.status, vm.awarded,
       vm.home_team_id, vm.away_team_id, vm.home_team, vm.away_team,
       vm.reg_home, vm.reg_away, vm.ht_home, vm.ht_away, vm.home_goals, vm.away_goals,
       vm.winner_team_id, vm.is_played,
       hs.shots_total AS h_shots, as_.shots_total AS a_shots,
       hs.shots_on_target AS h_sot, as_.shots_on_target AS a_sot,
       hs.corners AS h_corners, as_.corners AS a_corners,
       hs.yellow_cards AS h_yellow, as_.yellow_cards AS a_yellow,
       hs.red_cards AS h_red, as_.red_cards AS a_red,
       hs.possession_pct AS h_poss, as_.possession_pct AS a_poss,
       hs.fouls AS h_fouls, as_.fouls AS a_fouls,
       hs.xg AS h_xg, as_.xg AS a_xg,
       h1.corners AS h_corners_1h, a1.corners AS a_corners_1h
FROM v_matches vm
LEFT JOIN team_match_stats hs ON hs.match_id = vm.id AND hs.team_id = vm.home_team_id AND hs.period = 'FT'
LEFT JOIN team_match_stats as_ ON as_.match_id = vm.id AND as_.team_id = vm.away_team_id AND as_.period = 'FT'
LEFT JOIN team_match_stats h1 ON h1.match_id = vm.id AND h1.team_id = vm.home_team_id AND h1.period = '1H'
LEFT JOIN team_match_stats a1 ON a1.match_id = vm.id AND a1.team_id = vm.away_team_id AND a1.period = '1H'
WHERE vm.kickoff_utc IS NOT NULL
ORDER BY vm.kickoff_utc, vm.id
"""

NUMERIC = ["reg_home", "reg_away", "ht_home", "ht_away", "home_goals", "away_goals",
           "h_shots", "a_shots", "h_sot", "a_sot", "h_corners", "a_corners", "h_yellow", "a_yellow",
           "h_red", "a_red", "h_poss", "a_poss", "h_fouls", "a_fouls", "h_xg", "a_xg",
           "h_corners_1h", "a_corners_1h"]


def load_matches(db) -> pd.DataFrame:
    df = pd.DataFrame(db.q(MATCHES_SQL))
    if df.empty:
        return pd.DataFrame(columns=["match_id", "kickoff_utc", *NUMERIC])
    return prepare(df)


def prepare(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    df["kickoff_utc"] = pd.to_datetime(df["kickoff_utc"], utc=True)
    for c in NUMERIC:
        if c in df:
            df[c] = pd.to_numeric(df[c], errors="coerce")
    if "awarded" in df:
        df["awarded"] = df["awarded"].fillna(False).astype(bool)
    df["is_played"] = df["is_played"].fillna(False).astype(bool)
    # Partita utilizzabile per i modelli: giocata, non a tavolino, con punteggio ai 90'
    df["usable"] = df["is_played"] & ~df["awarded"] & df["reg_home"].notna() & df["reg_away"].notna()
    df["h_cards"] = df["h_yellow"] + df["h_red"].fillna(0)
    df["a_cards"] = df["a_yellow"] + df["a_red"].fillna(0)
    return df.sort_values(["kickoff_utc", "match_id"]).reset_index(drop=True)


def played_before(df: pd.DataFrame, cutoff) -> pd.DataFrame:
    """Solo partite iniziate STRETTAMENTE prima di cutoff: è la barriera anti-leakage."""
    cutoff = pd.Timestamp(cutoff)
    if cutoff.tzinfo is None:
        cutoff = cutoff.tz_localize("UTC")
    return df[df["usable"] & (df["kickoff_utc"] < cutoff)]
