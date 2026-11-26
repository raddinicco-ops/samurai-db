"""Test end-to-end su PostgreSQL reale: ingestione -> viste -> modelli -> backtest."""
import json
import os

import numpy as np
import pytest

from jdb.api_football import ApiFootball
from jdb.config import Settings
from jdb.db import migrate
from jdb.sync import Sync
from tests.fake_api import FakeSession, FakeWorld
from tests.psql_shim import PsqlDB


@pytest.fixture(scope="module")
def loaded():
    db = PsqlDB(host=os.environ.get("PGHOST_TEST", "/tmp"), port=int(os.environ.get("PGPORT_TEST", 5433)))
    db.run_script("DROP SCHEMA public CASCADE; CREATE SCHEMA public;")
    migrate(db)
    s = Settings(api_key="test", daily_budget=100000, live_reserve=0, min_interval_sec=0, backfill_from_year=2022,
                 odds_enabled=True, injuries_enabled=True, transfers_enabled=True,
                 news_enabled=False)
    world = FakeWorld()
    session = FakeSession(world)
    api = ApiFootball(db, s, session=session)
    sy = Sync(db, s, api)
    sy.auto()
    sy.auto()   # secondo giro: idempotente, non deve duplicare nulla
    return db, world, session, sy


def test_ingestion_counts(loaded):
    db, world, session, _ = loaded
    n_fixtures = sum(len(v) for v in world.by_season.values())
    assert db.val("SELECT count(*) FROM matches") == n_fixtures
    assert db.val("SELECT count(*) FROM seasons") == 9
    assert db.val("SELECT count(*) FROM teams") == len(world.teams)
    # nessun duplicato negli ID esterni
    assert db.val("SELECT count(*) FROM (SELECT entity_type, entity_id FROM external_ids "
                  "GROUP BY 1,2 HAVING count(*)>1) x") == 0
    played = sum(1 for it in world.fixtures.values() if "_details" in it)
    assert db.val("SELECT count(*) FROM matches WHERE has_events AND has_lineups AND has_team_stats "
                  "AND has_player_stats") == played
    # 20 partite per richiesta di dettaglio
    detail_calls = [c for c in session.calls if c[0] == "fixtures" and "ids" in c[1]]
    assert len(detail_calls) == int(np.ceil(played / 20))
    errors = db.q("SELECT job, message FROM update_log WHERE status='error'")
    assert errors == [], errors


def test_match_details(loaded):
    db, world, _, _ = loaded
    fid, item = next((k, v) for k, v in world.fixtures.items() if "_details" in v)
    mid = db.val("SELECT entity_id FROM external_ids WHERE entity_type='match' AND external_id=%s", (str(fid),))
    m = db.one("SELECT * FROM v_matches WHERE id=%s", (mid,))
    assert m["home_goals"] == item["goals"]["home"] and m["ht_home"] == item["score"]["halftime"]["home"]
    assert m["sh_home"] == item["goals"]["home"] - item["score"]["halftime"]["home"]
    assert m["referee_name"] == "Taro Yamada" and m["added_time_2h"] == 4
    assert db.val("SELECT count(*) FROM lineup_players WHERE match_id=%s AND is_starter", (mid,)) == 22
    assert db.val("SELECT count(*) FROM lineup_players WHERE match_id=%s AND is_captain", (mid,)) == 2
    assert db.val("SELECT formation FROM lineups WHERE match_id=%s LIMIT 1", (mid,)) == "4-3-3"
    st = db.one("SELECT * FROM team_match_stats WHERE match_id=%s AND team_id=%s", (mid, m["home_team_id"]))
    assert st["red_cards"] == 0            # null della fonte -> 0 (blocco statistico presente)
    assert st["big_chances"] is None       # non fornito: resta NULL
    assert st["extra"]["Unknown Stat"] == 3
    goals = db.val("SELECT count(*) FROM match_events WHERE match_id=%s AND kind='goal'", (mid,))
    assert goals == item["goals"]["home"] + item["goals"]["away"]
    tm = db.q("SELECT * FROM v_team_matches WHERE match_id=%s", (mid,))
    assert len(tm) == 2 and tm[0]["fouls_suffered"] is not None


def test_penalties_and_cup(loaded):
    db, *_ = loaded
    rows = db.q("SELECT * FROM v_matches WHERE status='finished_pen'")
    for r in rows:
        assert r["pen_home"] is not None and r["winner_team_id"] is not None
        assert r["reg_home"] == r["reg_away"]        # pareggio ai 90'
    # la coppa non entra nella classifica calcolata
    assert db.val("""SELECT count(*) FROM v_standings_computed sc JOIN seasons s ON s.id=sc.season_id
                     JOIN competitions c ON c.id=s.competition_id WHERE c.code='EC'""") == 0
    assert db.val("SELECT count(*) FROM standings_snapshots") > 0


def test_models_and_prediction(loaded):
    db, *_ = loaded
    from jdb.models.data import load_matches
    from jdb.predict import predict_match
    df = load_matches(db)
    last = df[df["usable"] & (df["competition_code"] == "J1")].iloc[-1]
    for model in ("dixon_coles", "poisson", "elo", "logistica", "forma"):
        res = predict_match(db, int(last["match_id"]), model, df=df)
        p = res["markets"]["1X2"]
        assert abs(sum(p.values()) - 1) < 1e-6, model
        assert res["reliability"] in ("alta", "media", "bassa")
        assert res["sample"]["dati_fino_a"].startswith(str(last["kickoff_utc"])[:10])
    res = predict_match(db, int(last["match_id"]), "dixon_coles", df=df)
    mk = res["markets"]
    assert mk["Over/Under 2.5"]["Over"] + mk["Over/Under 2.5"]["Under"] == pytest.approx(1)
    assert "Calci d'angolo (totale)" in mk and "Tiri in porta (totale)" in mk
    assert mk["Doppia chance"]["1X"] == pytest.approx(mk["1X2"]["1"] + mk["1X2"]["X"])


def test_home_advantage_recovered(loaded):
    db, world, *_ = loaded
    from jdb.models.data import load_matches
    from jdb.models.poisson import ScoreModel
    df = load_matches(db)
    m = ScoreModel(xi=0.0, window_days=2000).fit(df, df["kickoff_utc"].max() + np.timedelta64(1, "D"))
    assert 0.05 < m.fit_.home < 0.45, m.fit_.home   # vero valore simulato: 0.25
    ext = {int(r["entity_id"]): int(r["external_id"]) for r in
           db.q("SELECT entity_id, external_id FROM external_ids WHERE entity_type='team'")}
    inv = {i: t for t, i in m.fit_.teams.items()}
    est = [m.fit_.att[i] for i in range(len(inv))]
    true = [world.teams[ext[inv[i]]]["att"] for i in range(len(inv))]
    assert np.corrcoef(est, true)[0, 1] > 0.8


def test_backtest_no_leakage(loaded):
    db, *_ = loaded
    from jdb.backtest import run_backtest
    from jdb.models.data import load_matches
    df = load_matches(db)
    ids = {(r["code"], r["label"]): r["id"] for r in db.q(
        "SELECT s.id, s.label, c.code FROM seasons s JOIN competitions c ON c.id=s.competition_id")}
    test = [ids[("J1", "2024")], ids[("J2", "2024")]]
    tune = [ids[("J1", "2023")], ids[("J2", "2023")]]
    with pytest.raises(ValueError):
        run_backtest(db, df, "poisson", test, test, save=False)
    res = run_backtest(db, df, "dixon_coles", test, tune, save=True)
    g = res["globale"]
    assert g["partite"] > 100
    # campione piccolo (180 partite): basta non essere peggio del riferimento fuori campione
    assert g["1X2_brier"] < g["1X2_brier_riferimento"] + 0.01
    assert "nessuna quota" in res["scommesse"]["nota"]
    pred = res["_pred"]
    # anti-leakage: ogni previsione usa solo partite precedenti al proprio blocco
    assert pred["kickoff_utc"].min() >= df[df["season_id"].isin(test)]["kickoff_utc"].min()
    for model in ("elo", "logistica", "forma"):
        r = run_backtest(db, df, model, test, None, save=False)
        assert r["globale"]["partite"] > 50, model


def test_odds_csv_and_value(loaded, tmp_path):
    db, *_ = loaded
    from jdb.backtest import run_backtest
    from jdb.importers import add_team_alias, import_odds_csv
    from jdb.models.data import load_matches
    rows = db.q("""SELECT vm.kickoff_jst, vm.home_team, vm.away_team, vm.home_team_id FROM v_matches vm
                   WHERE competition_code='J1' AND season_label='2024' AND is_played ORDER BY kickoff_utc""")
    add_team_alias(db, "Club Uno Alias", rows[0]["home_team_id"])
    lines = ["Country,League,Season,Date,Time,Home,Away,HG,AG,Res,PSCH,PSCD,PSCA,AvgCH,AvgCD,AvgCA"]
    for i, r in enumerate(rows):
        home = "Club Uno Alias" if i == 0 else r["home_team"]
        d = r["kickoff_jst"].strftime("%d/%m/%Y")
        lines.append(f"Japan,J1,2024,{d},14:00,{home},{r['away_team']},0,0,D,2.40,3.30,3.00,2.30,3.20,2.90")
    lines.append("Japan,J1,2024,01/03/2024,14:00,Squadra Inesistente,Altra,0,0,D,2,3,4,2,3,4")
    p = tmp_path / "jpn.csv"
    p.write_text("\n".join(lines))
    st = import_odds_csv(db, p, "J1")
    assert st["importate"] == len(rows) and "Squadra Inesistente" in st["squadre_sconosciute"]
    df = load_matches(db)
    ids = [r["id"] for r in db.q("SELECT s.id FROM seasons s JOIN competitions c ON c.id=s.competition_id "
                                 "WHERE c.code='J1' AND s.label='2024'")]
    res = run_backtest(db, df, "poisson", ids, None, save=False, min_edge=0.0)
    b = res["scommesse"]
    assert b["scommesse"] > 0 and b["partite_con_quote"] == len(rows)
    assert b["yield"] == pytest.approx(b["profitto_unita"] / b["puntata_totale"])


def test_live_and_budget(loaded):
    db, world, session, sy = loaded
    mid = db.val("SELECT id FROM matches WHERE status='finished' ORDER BY id LIMIT 1")
    db.exec("UPDATE matches SET status='live_2h', kickoff_utc=now() - interval '70 minutes' WHERE id=%s", (mid,))
    assert mid in sy.live_candidates()
    n = len(session.calls)
    sy.live()
    assert len(session.calls) == n + 1
    assert db.val("SELECT status FROM matches WHERE id=%s", (mid,)) == "finished"
    # nessuna partita in corso -> nessuna richiesta
    db.exec("UPDATE matches SET kickoff_utc = kickoff_utc - interval '3 years' WHERE id=%s", (mid,))
    n = len(session.calls)
    sy.live()
    assert len(session.calls) == n
    # budget esaurito: il ciclo termina senza errori e registra 'partial'
    used = sy.api.used_today()
    sy.s.daily_budget = used
    db.exec("DELETE FROM sync_state WHERE key LIKE 'fixtures_refreshed:%%'")
    sy.auto()
    assert sy.api.used_today() == used
    assert db.val("SELECT count(*) FROM update_log WHERE status='partial'") >= 1
    assert db.val("SELECT count(*) FROM update_log WHERE status='error'") == 0
    sy.s.daily_budget = 100000


@pytest.mark.parametrize("page", ["Prossime partite", "Betmaker", "Partite", "Classifiche", "Squadre", "Arbitri",
                                  "News", "Backtest", "Stato sistema", "Bet history"])
def test_dashboard_pages(loaded, page, monkeypatch):
    """Esegue ogni pagina della dashboard con un finto streamlit, contro il DB di test."""
    import runpy
    from tests import streamlit_stub
    db, *_ = loaded
    if page == "Prossime partite":
        db.exec("""INSERT INTO matches(season_id, round_label, kickoff_utc, home_team_id, away_team_id, status)
                   SELECT season_id, 'Regular Season - 99', now() + interval '1 day', home_team_id, away_team_id, 'scheduled'
                   FROM matches WHERE status='finished' ORDER BY kickoff_utc DESC LIMIT 1""")
    streamlit_stub.install()
    import jdb.db
    monkeypatch.setattr(jdb.db, "connect", lambda *a, **k: db)
    monkeypatch.setenv("STUB_PAGE", page)
    monkeypatch.setenv("STUB_BUTTON", "1")
    try:
        runpy.run_path("dashboard/app.py", run_name="__main__")
    except streamlit_stub.StopApp:
        pass


def test_plan_blocked_season(loaded):
    db, world, session, sy = loaded
    from jdb.api_football import ApiError
    sid = db.val("SELECT s.id FROM seasons s JOIN competitions c ON c.id=s.competition_id WHERE c.code='J2' AND s.label='2022'")
    orig = world.handle

    def handle(endpoint, params):
        if endpoint == "fixtures" and str(params.get("season")) == "2022" and str(params.get("league")) == "99":
            return {"errors": {"plan": "Free plans do not have access to this season"}, "response": []}
        return orig(endpoint, params)
    world.handle = handle
    db.exec("DELETE FROM sync_state WHERE key=%s", (f"fixtures_refreshed:{sid}",))
    sy.backfill_job(0)
    assert str(sid) in db.val("SELECT value FROM sync_state WHERE key='plan_blocked'")
    n = len(session.calls)
    sy.backfill_job(0)
    assert len(session.calls) == n      # non riprova una stagione bloccata
    world.handle = orig


def test_run_time_limit(loaded):
    db, world, session, sy = loaded
    import time
    db.exec("DELETE FROM sync_state WHERE key LIKE 'fixtures_refreshed:%%'")
    sy.api.deadline = time.monotonic() - 1      # tempo del run già scaduto
    n = len(session.calls)
    sy.auto()
    assert len(session.calls) == n             # nessuna nuova richiesta
    assert db.val("SELECT count(*) FROM update_log WHERE status='error'") == 0
    assert "tempo massimo" in db.val("SELECT message FROM update_log WHERE status='partial' ORDER BY id DESC LIMIT 1")
    sy.api.deadline = time.monotonic() + 3600


def test_get_state_psycopg_types():
    """psycopg restituisce il JSONB già decodificato: una data ISO arriva come str semplice."""
    from jdb.db import get_state

    class Stub:
        def __init__(self, v):
            self.v = v

        def val(self, *a):
            return self.v
    assert get_state(Stub("2026-11-26T00:10:00+00:00"), "k") == "2026-11-26T00:10:00+00:00"
    assert get_state(Stub({"J1": [98]}), "k") == {"J1": [98]}
    assert get_state(Stub(3), "k") == 3
    assert get_state(Stub(None), "k", 0) == 0


def test_referee_stats(loaded):
    db, *_ = loaded
    from jdb.analysis import referee_matches, referee_stats
    rs = referee_stats(db)
    assert len(rs) == 1 and rs.iloc[0]["arbitro"] == "Taro Yamada"
    r = rs.iloc[0]
    played = db.val("SELECT count(*) FROM v_matches WHERE is_played AND NOT awarded")
    assert r["partite"] == played
    assert r["partite_con_statistiche"] > 0 and r["gialli_media"] >= 0
    assert r["rigori_per_partita"] == 0           # nessun rigore nei dati simulati
    assert len(referee_stats(db, competition="EC")) == 1
    assert len(referee_matches(db, int(r["referee_id"]), limit=5)) == 5


RSS = """<?xml version="1.0"?><rss><channel>
<item><title>{team} striker out for six weeks with knee injury - Japan Times</title>
<link>https://example.org/a1</link><pubDate>Wed, 25 Nov 2026 08:00:00 GMT</pubDate>
<source url="https://japantimes.co.jp">Japan Times</source></item>
<item><title>Generic J.League roundup - Some Site</title><link>https://example.org/a2</link>
<pubDate>Tue, 24 Nov 2026 08:00:00 GMT</pubDate><source url="https://x">Some Site</source></item>
</channel></rss>"""


def test_news(loaded):
    db, *_ = loaded
    from jdb.news import CATEGORIES, fetch_news, parse_rss
    team = db.one("SELECT id, name FROM teams ORDER BY id LIMIT 1")
    xml = RSS.format(team=team["name"])
    items = parse_rss(xml)
    assert items[0]["title"].endswith("knee injury") and items[0]["source"] == "Japan Times"
    assert items[0]["published_at"].year == 2026

    class R:
        status_code = 200
        text = xml

        def raise_for_status(self):
            pass

    class S:
        def get(self, url, **k):
            return R()
    fetch_news(db, S(), days=3650)
    rows = db.q("SELECT * FROM news ORDER BY url")
    assert len(rows) == 2                                  # deduplicati per link
    assert rows[0]["team_id"] == team["id"] and rows[1]["team_id"] is None
    assert rows[0]["category"] in CATEGORIES


def test_referee_danger(loaded):
    import pandas as pd
    from jdb.analysis import referee_danger
    rs = pd.DataFrame({"arbitro": list("ABCDEFGHIJK"), "partite_con_statistiche": [30] * 10 + [2],
                       "gialli_media": [2.0, 2.5, 3.0, 3.2, 3.5, 3.8, 4.0, 4.4, 4.8, 5.5, 9.0],
                       "rossi_media": [0, 0, 0.1, 0, 0.1, 0, 0.2, 0.1, 0.2, 0.3, 1.0]})
    d = referee_danger(rs).set_index("arbitro")
    assert d.loc["A", "pericolosita"] == 1 and d.loc["J", "pericolosita"] == 10
    assert pd.isna(d.loc["K", "pericolosita"])            # troppe poche partite: nessun voto


def test_betmaker():
    from jdb.betmaker import build_slip, pick_for_match
    mk = {"1X2": {"1": 0.55, "X": 0.25, "2": 0.20}, "Doppia chance": {"1X": 0.80, "12": 0.75, "X2": 0.45},
          "Over/Under 2.5": {"Over": 0.58, "Under": 0.42}, "Gol/NoGol": {"Gol": 0.52, "NoGol": 0.48},
          "Risultato esatto (top 10)": {"1-0": 0.12}}
    base = {"label": "A - B", "reliability": "alta", "markets": mk, "odds": []}
    p = pick_for_match(base, "Prudente")
    assert p["scelta"]["mercato"] == "Doppia chance" and p["scelta"]["esito"] == "1X"
    p = pick_for_match(base, "Equilibrato")
    assert p["scelta"]["prob"] <= 0.80 and p["scelta"]["mercato"] != "Risultato esatto (top 10)"
    odds = [{"mercato": "Over/Under 2.5", "esito": "Over", "quota_media": 2.0}]
    p = pick_for_match({**base, "odds": odds}, "Equilibrato")
    assert p["scelta"]["esito"] == "Over" and abs(p["scelta"]["valore_atteso"] - 0.16) < 1e-9
    assert pick_for_match({**base, "reliability": "bassa"}, "Prudente")["scelta"] is None
    slip = build_slip([pick_for_match(base, "Prudente"), pick_for_match({**base, "odds": odds}, "Equilibrato")])
    assert slip["selezioni"] == 2 and abs(slip["probabilita_multipla"] - 0.8 * 0.58) < 1e-9
    assert "quota_multipla" not in slip                    # una selezione senza quota


def test_bets_settlement(loaded):
    db, *_ = loaded
    from jdb import bets as B
    m = db.one("""SELECT id, reg_home, reg_away, ht_home, ht_away FROM v_matches
                  WHERE status='finished' AND reg_home > reg_away ORDER BY id LIMIT 1""")
    tot = int(m["reg_home"] + m["reg_away"])
    win = B.add_bet(db, 10, [{"match_id": m["id"], "market": "1X2", "selection": "1", "odds": 2.0},
                             {"match_id": m["id"], "market": "Over/Under", "selection": "Over", "line": tot - 0.5,
                              "odds": 1.5}])
    lose = B.add_bet(db, 5, [{"match_id": m["id"], "market": "Doppia chance", "selection": "X2", "odds": 2.2}])
    void = B.add_bet(db, 4, [{"match_id": m["id"], "market": "Over/Under", "selection": "Under", "line": float(tot),
                              "odds": 1.9}])
    manual = B.add_bet(db, 3, [{"description": "Inter - Milan", "market": "1X2", "selection": "1", "odds": 2.5}])
    st = {r["id"]: r for r in db.q("SELECT id, status, payout FROM bets")}
    assert st[win]["status"] == "won" and float(st[win]["payout"]) == 30.0
    assert st[lose]["status"] == "lost" and float(st[lose]["payout"]) == 0
    assert st[void]["status"] == "void" and float(st[void]["payout"]) == 4.0
    assert st[manual]["status"] == "pending"
    sel = db.val("SELECT id FROM bet_selections WHERE bet_id=%s", (manual,))
    B.set_selection_manual(db, sel, "won")
    assert db.val("SELECT status FROM bets WHERE id=%s", (manual,)) == "won"
    B.set_manual(db, lose, "cashout", 3.0)
    assert float(db.val("SELECT payout FROM bets WHERE id=%s", (lose,))) == 3.0
    B.set_manual(db, lose, None)
    assert db.val("SELECT status FROM bets WHERE id=%s", (lose,)) == "lost"
    sm = B.summary(db.q("SELECT * FROM bets"))
    assert sm["puntato"] == 22 and sm["incassato"] == 30 + 0 + 4 + 7.5
    # partita futura -> in attesa; rinviata -> nulla
    fut = db.val("SELECT id FROM matches WHERE status='scheduled' LIMIT 1")
    if fut:
        b = B.add_bet(db, 2, [{"match_id": fut, "market": "1X2", "selection": "X", "odds": 3.1}])
        assert db.val("SELECT status FROM bets WHERE id=%s", (b,)) == "pending"
        db.exec("UPDATE matches SET status='postponed' WHERE id=%s", (fut,))
        B.settle_all(db)
        assert db.val("SELECT status FROM bets WHERE id=%s", (b,)) == "void"
        db.exec("UPDATE matches SET status='scheduled' WHERE id=%s", (fut,))
    assert B.normalize_pick("Over/Under 2.5", "Over") == ("Over/Under", "Over", 2.5)
    assert B.normalize_pick("Calci d'angolo (totale)", "Under 9.5") == ("Calci d'angolo (totale)", "Under", 9.5)
    assert B.normalize_pick("Gol primo tempo", "Over 0.5") == ("Gol primo tempo", "Over", 0.5)


def test_bankroll_clv_shin():
    from jdb.bankroll import kelly_fraction, suggested_stake
    from jdb.models.odds_math import normalize, shin
    assert abs(kelly_fraction(0.55, 2.0) - 0.10) < 1e-9 and kelly_fraction(0.4, 2.0) == 0
    st = {"cassa": 200.0, "disponibile": 200.0, "stop_loss_raggiunto": False,
          "impostazioni": {"frazione_kelly": 0.25, "puntata_max_perc": 0.05, "puntata_min": 1.0}}
    stake, why = suggested_stake(0.55, 2.0, st)
    assert stake == 5.0                                   # 10% x 25% x 200
    assert suggested_stake(0.70, 2.0, st)[0] == 10.0      # limitata al 5% della cassa
    assert suggested_stake(0.55, None, st)[0] == 0
    assert suggested_stake(0.55, 2.0, {**st, "stop_loss_raggiunto": True})[0] == 0
    odds = [1.50, 4.20, 6.50]
    p_s, p_n = shin(odds), normalize(odds)
    assert abs(sum(p_s) - 1) < 1e-9
    assert p_s[0] > p_n[0] and p_s[2] < p_n[2]           # Shin toglie più margine dagli sfavoriti
    assert shin([2.0, 2.0]) == [0.5, 0.5]


def test_clv_and_bankroll_status(loaded):
    db, *_ = loaded
    from jdb import bets as B
    from jdb.bankroll import clv, get_settings, save_settings, status
    from jdb.db import source_id
    m = db.one("SELECT id, kickoff_utc FROM matches WHERE status='finished' ORDER BY id DESC LIMIT 1")
    src = source_id(db, "api_football")
    for bk, price in (("A", 2.0), ("B", 2.2)):
        db.exec("""INSERT INTO odds(match_id, bookmaker, market, selection, line, price, fetched_at, source_id)
                   VALUES (%s,%s,'OU','Over',2.5,%s, %s::timestamptz - interval '10 minutes', %s)""",
                (m["id"], bk, price, m["kickoff_utc"], src))
    bid = B.add_bet(db, 2, [{"match_id": m["id"], "market": "Over/Under", "selection": "Over", "line": 2.5, "odds": 2.31}])
    sid = db.val("SELECT id FROM bet_selections WHERE bet_id=%s", (bid,))
    c = clv(db)[int(sid)]
    assert abs(c["quota_chiusura"] - 2.1) < 1e-9 and abs(c["clv"] - (2.31 / 2.1 - 1)) < 1e-9
    save_settings(db, {**get_settings(db), "cassa_iniziale": 500})
    st = status(db)
    assert st["impostazioni"]["cassa_iniziale"] == 500 and "cassa" in st


def test_absences_and_ensemble(loaded):
    db, *_ = loaded
    from jdb.models.data import load_matches
    from jdb.predict import absence_adjustment, predict_match
    df = load_matches(db)
    m = df[df["usable"] & (df["competition_code"] == "J1")].iloc[-1]
    mid = int(m["match_id"])
    base = predict_match(db, mid, "ensemble", df=df)
    assert abs(sum(base["markets"]["1X2"].values()) - 1) < 1e-6 and "Calci d'angolo (totale)" in base["markets"]
    # l'attaccante con più gol della squadra di casa è indisponibile
    top = db.one("""SELECT s.player_id, s.team_id FROM player_match_stats s JOIN matches mm ON mm.id=s.match_id
                    WHERE s.team_id=%s AND s.position='F' AND mm.kickoff_utc < %s
                    GROUP BY 1,2 ORDER BY count(*) DESC LIMIT 1""",
                 (int(m["home_team_id"]), m["kickoff_utc"].to_pydatetime()))
    if top:
        db.exec("UPDATE player_match_stats SET goals=1 WHERE player_id=%s", (top["player_id"],))
        db.exec("INSERT INTO unavailable_players(match_id, team_id, player_id, kind, reason) VALUES (%s,%s,%s,"
                "'Missing Fixture','Injury') ON CONFLICT DO NOTHING", (mid, top["team_id"], top["player_id"]))
        adj = absence_adjustment(db, mid)
        assert adj["casa"] < 1 and adj["ospite"] == 1
        res = predict_match(db, mid, "dixon_coles", df=df)
        ref = predict_match(db, mid, "poisson", df=df)
        assert res["assenti"]["dettaglio"][0]["squadra"] == "casa"
        db.exec("DELETE FROM unavailable_players WHERE match_id=%s", (mid,))
        clean = predict_match(db, mid, "dixon_coles", df=df)
        assert res["attesi"]["Gol casa"] < clean["attesi"]["Gol casa"]


def test_pitch_and_slip_image():
    from jdb.graphics import slip_image
    from jdb.pitch import lineup_svg
    grids = ['1:1', '2:4', '2:3', '2:2', '2:1', '3:3', '3:2', '3:1', '4:3', '4:2', '4:1']
    team = {"name": "A", "formation": "4-3-3",
            "players": [{"name": f"P {i}", "number": i + 1, "grid": g} for i, g in enumerate(grids)]}
    svg = lineup_svg(team, {**team, "name": "B"})
    assert svg.count("<circle") >= 22 and "4-3-3" in svg
    assert lineup_svg({**team, "players": [{"name": "x", "grid": None}]}, {**team, "players": []}) is None
    png = slip_image([{"partita": "A - B", "mercato": "1X2", "esito": "1", "quota": 2.1}], total_odds=2.1)
    assert png[:8] == b"\x89PNG\r\n\x1a\n" and len(png) > 10000


def test_telegram_notifications(loaded):
    db, *_ = loaded
    from jdb.telegram import Telegram, notify_bets, notify_lineups

    class Resp:
        def __init__(self, ok=True):
            self.ok = ok

        def json(self):
            return {"ok": True, "result": {}}

    class Sess:
        sent = []

        def post(self, url, data=None, files=None, timeout=None):
            Sess.sent.append((url.rsplit("/", 1)[-1], data))
            return Resp()
    tg = Telegram("TOKEN", "123", session=Sess())
    n1 = notify_bets(db, tg)
    n2 = notify_bets(db, tg)                 # seconda volta: niente doppioni
    assert n1 >= 1 and n2 == 0
    assert all(d["chat_id"] == "123" for _, d in Sess.sent)
    mid = db.val("SELECT id FROM matches WHERE has_lineups LIMIT 1")
    db.exec("UPDATE matches SET status='scheduled', kickoff_utc=now() + interval '50 minutes' WHERE id=%s", (mid,))
    assert notify_lineups(db, tg) == 1 and "Formazioni ufficiali" in Sess.sent[-1][1]["text"]
    db.exec("UPDATE matches SET status='finished', kickoff_utc=kickoff_utc - interval '5 years' WHERE id=%s", (mid,))
