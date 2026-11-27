"""Mercati estesi, esiti automatici e lettura dei tipster (senza database)."""
import numpy as np

from jdb import bets as B
from jdb.models.markets import extended
from jdb.models.poisson import dc_tau, poisson_matrix
from jdb.tipsters import parse_jpred


def _mk(lh=1.5, la=1.0, s=0.44):
    m = dc_tau(poisson_matrix(lh, la), lh, la, -0.07)
    h1, h2 = poisson_matrix(lh * s, la * s), poisson_matrix(lh * (1 - s), la * (1 - s))
    aux = {"corners": {"mean_home": 5.0, "mean_away": 4.5, "dispersion": 1.15, "samples": {"casa": 30, "ospite": 30}}}
    return extended(m, h1, h2, lh, la, aux, 0.46)


def test_extended_markets_are_coherent():
    out, notes = _mk()
    assert notes == []
    for k, v in out.items():
        if k.startswith(("Multigol", "Corner casa", "Corner ospite", "Corner 1°", "Corner 2°")):
            continue
        assert abs(sum(v.values()) - 1) < 1e-6, k
    assert abs(out["Casa segna"]["Sì"] - out["Over/Under casa 0.5"]["Over"]) < 1e-12
    # multigol: 0 gol + "1-6" + "7+" = 1
    assert abs(out["Over/Under 0.5"]["Under"] + out["Multigol"]["1-6"] + out["Multigol"]["7+"] - 1) < 1e-6
    # handicap: casa -1 vince solo se vince con 2+ gol di scarto -> meno probabile dell'1 secco
    assert out["Handicap 1X2 casa -1"]["1"] < out["Handicap 1X2 casa +1"]["1"]
    # entrambi i tempi: più difficile che segnare in un tempo solo
    assert out["Casa segna in entrambi i tempi"]["Sì"] < out["Casa segna 2° tempo"]["Sì"]
    for k in ("Corner casa", "Corner 1° tempo"):
        for line in (3.5, 4.5):
            assert abs(out[k][f"Over {line}"] + out[k][f"Under {line}"] - 1) < 1e-9


def test_pick_name_roundtrip():
    out, _ = _mk()
    for mk, sels in out.items():
        for sel in sels:
            base, s, line = B.normalize_pick(mk, sel)
            assert base in B.MARKETS, (mk, base)
            assert B.prediction_key(base, s, line) == (mk, sel), (mk, sel)


def _m(**kw):
    base = {"status": "finished", "reg_home": 2.0, "reg_away": 1.0, "ht_home": 0.0, "ht_away": 1.0,
            "home_team_id": 1, "away_team_id": 2, "corners_home": 6.0, "corners_away": 3.0,
            "corners_home_1h": 2.0, "corners_away_1h": 2.0, "corners_home_2h": None, "corners_away_2h": None,
            "cards": 4.0, "sot": 9.0,
            "events": [{"kind": "goal", "minute": 30, "team_id": 2, "player_id": 20, "detail": "Normal Goal", "seq": 1},
                       {"kind": "goal", "minute": 55, "team_id": 1, "player_id": 10, "detail": "Penalty", "seq": 2},
                       {"kind": "goal", "minute": 90, "extra_minute": 3, "team_id": 1, "player_id": 10,
                        "detail": "Normal Goal", "seq": 3},
                       {"kind": "goal", "minute": 70, "team_id": 2, "player_id": 21, "detail": "Missed Penalty", "seq": 4}],
            "played": {10, 11, 20, 21}}
    base.update(kw)
    return base


def test_settle_extended():
    s = B.settle_selection
    m = _m()
    assert s("Multigol", "2-4", None, m) == "won" and s("Multigol", "4-6", None, m) == "lost"
    assert s("Multigol casa", "1-2", None, m) == "won" and s("Multigol ospite", "2-3", None, m) == "lost"
    assert s("Over/Under casa", "Over", 1.5, m) == "won" and s("Over/Under ospite", "Over", 1, m) == "void"
    assert s("Handicap 1X2 casa", "X", -1, m) == "won" and s("Handicap 1X2 casa", "1", 1, m) == "won"
    assert s("1X2 1° tempo", "2", None, m) == "won" and s("1X2 2° tempo", "1", None, m) == "won"
    assert s("Over/Under 2° tempo", "Over", 1.5, m) == "won"
    assert s("Casa segna 1° tempo", "No", None, m) == "won" and s("Casa segna in entrambi i tempi", "Sì", None, m) == "lost"
    assert s("Ospite segna in entrambi i tempi", "Sì", None, m) == "lost"
    assert s("Gol in entrambi i tempi", "Sì", None, m) == "won"
    assert s("Tempo con più gol", "2° tempo", None, m) == "won"
    assert s("Parziale/Finale", "2/1", None, m) == "won"
    assert s("Entrambe segnano almeno", "No", 2, m) == "won"
    assert s("Primo gol", "Ospite", None, m) == "won" and s("Ultimo gol", "Casa", None, m) == "won"
    assert s("Calci d'angolo (totale)", "Under", 9.5, m) == "won"
    assert s("Corner 1° tempo", "Under", 4.5, m) == "won" and s("Corner 2° tempo", "Over", 4.5, m) == "won"
    assert s("Corner 1X2", "1", None, m) == "won" and s("Corner casa", "Over", 5.5, m) == "won"
    assert s("Corner in entrambi i tempi almeno", "Sì", 4, m) == "won"          # 4 e 5
    assert s("Corner in entrambi i tempi almeno", "Sì", 5, m) == "lost"
    # marcatori: rigore segnato conta, rigore sbagliato no; chi non gioca = nulla
    assert s("Marcatore", "X", None, m, player_id=10) == "won"
    assert s("Doppietta", "X", None, m, player_id=10) == "won"
    assert s("Marcatore", "X", None, m, player_id=21) == "lost"
    assert s("Marcatore NO", "X", None, m, player_id=21) == "won"
    assert s("Primo marcatore", "X", None, m, player_id=20) == "won"
    assert s("Ultimo marcatore", "X", None, m, player_id=10) == "won"
    assert s("Marcatore", "X", None, m, player_id=99) == "void"
    # legacy e dati mancanti
    assert s("Gol primo tempo", "Over", 0.5, m) == "won"
    assert s("Corner 1° tempo", "Over", 3.5, _m(corners_home_1h=None)) == "pending"
    assert s("Primo gol", "Casa", None, _m(events=[])) == "manual"
    own = _m(events=[{"kind": "goal", "minute": 10, "team_id": 1, "player_id": 20, "detail": "Own Goal", "seq": 1},
                     {"kind": "goal", "minute": 20, "team_id": 1, "player_id": 10, "detail": "Normal Goal", "seq": 2},
                     {"kind": "goal", "minute": 80, "team_id": 2, "player_id": 21, "detail": "Normal Goal", "seq": 3}])
    assert s("Primo gol", "Casa", None, own) == "manual"
    assert s("Primo marcatore", "X", None, own, player_id=10) == "won"     # autogol escluso


JPRED_SAMPLE = """
<div>J2 第20節　2026年11月28日　14時00分　ＮＡＣＫ</div><a>共有</a>
<p>ホーム大宮対アウェイ今治</p><p>ホーム 45％引き分け 26％アウェイ 28％</p>
<p>予想</p><p>ホーム勝ち</p><p>予想スコア ２－０</p><p>期待得点</p><p>ホーム 2.9アウェイ 0.9</p>
<div>J1 第17節　2026年11月28日　14時00分　サンガＳ</div>
<span>ホーム</span><span>京都</span><span>対</span><span>アウェイ</span><span>Ｃ大阪</span>
<span>ホーム 41％</span><span>引き分け 29％</span><span>アウェイ 30％</span><span>予想スコア 2－1</span>
<div>J1 第17節 2026年11月29日 broken block without numbers</div>
"""


def test_parse_jpred():
    rows = parse_jpred(JPRED_SAMPLE)
    assert len(rows) == 2
    a, b = rows
    assert (a["home"], a["away"], a["league"], a["round"]) == ("大宮", "今治", "J2", 20)
    assert abs(a["p_home"] + a["p_draw"] + a["p_away"] - 1) < 1e-9 and a["p_home"] > 0.44
    assert (a["score_home"], a["score_away"], a["xg_home"], a["xg_away"]) == (2, 0, 2.9, 0.9)
    assert (b["home"], b["away"]) == ("京都", "C大阪") and b["xg_home"] is None and b["score_home"] == 2
