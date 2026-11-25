"""Dashboard privata - avvio:  streamlit run dashboard/app.py
Gira solo sul tuo computer (127.0.0.1, vedi .streamlit/config.toml)."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pandas as pd
import streamlit as st

from jdb import analysis
from jdb.config import settings
from jdb.db import connect
from jdb.models.data import load_matches
from jdb.predict import DISCLAIMER, MODEL_NAMES, predict_match

st.set_page_config(page_title="Samurai DB", page_icon="⚽", layout="wide")

STATUS_IT = {"scheduled": "in programma", "tbd": "da definire", "live_1h": "1° tempo", "halftime": "intervallo",
             "live_2h": "2° tempo", "live_et": "supplementari", "break_et": "pausa suppl.", "penalties": "rigori",
             "suspended": "sospesa", "interrupted": "interrotta", "finished": "finita", "finished_aet": "finita d.t.s.",
             "finished_pen": "finita ai rigori", "postponed": "rinviata", "cancelled": "annullata",
             "abandoned": "abbandonata", "awarded": "a tavolino", "walkover": "a tavolino (walkover)"}


@st.cache_resource
def get_db():
    return connect(settings().database_url)


def q(sql, params=None):
    db = get_db()
    try:
        return pd.DataFrame(db.q(sql, params))
    except Exception:
        db.rollback()
        raise


@st.cache_data(ttl=600, show_spinner="Carico le partite…")
def matches_df():
    return load_matches(get_db())


def pct(x):
    return "—" if x is None else f"{100 * x:.1f}%"


def season_options():
    s = q("""SELECT s.id, c.code, s.label, s.start_date FROM seasons s JOIN competitions c ON c.id=s.competition_id
             ORDER BY s.start_date DESC NULLS LAST, c.code""")
    return s


# ---------------------------------------------------------------------------
st.sidebar.title("⚽ Samurai DB")
page = st.sidebar.radio("Sezione", ["Prossime partite", "Partite", "Classifiche", "Squadre", "Backtest",
                                    "Stato sistema"])
model = st.sidebar.selectbox("Modello pronostici", list(MODEL_NAMES), format_func=lambda k: MODEL_NAMES[k])
st.sidebar.caption(DISCLAIMER)


@st.cache_data(ttl=600, show_spinner=False)
def cached_prediction(match_id: int, model_name: str):
    return predict_match(get_db(), match_id, model_name, df=matches_df())


def show_prediction(match_id: int):
    with st.spinner("Stimo il modello con i soli dati precedenti alla partita…"):
        res = cached_prediction(match_id, model)
    c1, c2, c3 = st.columns(3)
    c1.metric("Affidabilità", res["reliability"])
    c2.metric("Partite casa (12 mesi)", res["sample"].get("partite_casa_ultimo_anno"))
    c3.metric("Partite ospite (12 mesi)", res["sample"].get("partite_ospite_ultimo_anno"))
    if res.get("attesi"):
        st.write("**Valori attesi:** " + " · ".join(f"{k}: {v}" for k, v in res["attesi"].items()))
    if not res["markets"]:
        st.warning("Nessun pronostico: dati insufficienti.")
    cols = st.columns(3)
    for i, (market, sel) in enumerate(res["markets"].items()):
        with cols[i % 3]:
            st.markdown(f"**{market}**")
            st.dataframe(pd.DataFrame({"esito": list(sel), "probabilità": [pct(v) for v in sel.values()],
                                       "quota equa": [f"{1 / v:.2f}" if v > 0 else "—" for v in sel.values()]}),
                         hide_index=True, use_container_width=True)
    if res["odds"]:
        st.markdown("**Confronto con le quote** (probabilità implicita senza margine del bookmaker)")
        od = pd.DataFrame(res["odds"])
        for c in ("prob_modello", "prob_implicita", "differenza", "valore_atteso_quota_media"):
            od[c] = od[c].map(pct)
        st.dataframe(od, hide_index=True, use_container_width=True)
    else:
        st.caption("Nessuna quota disponibile per questa partita.")
    with st.expander("Dati usati, campione e dati mancanti"):
        st.json({"campione": res["sample"], "dati_mancanti": res["missing"]})
    st.caption(DISCLAIMER)


def show_match(match_id: int):
    m = q("SELECT * FROM v_matches WHERE id=%s", (match_id,)).iloc[0]
    score = "" if pd.isna(m["home_goals"]) else f"{int(m['home_goals'])} - {int(m['away_goals'])}"
    st.subheader(f"{m['home_team']} {score} {m['away_team']}")
    info = [f"{m['competition_name']} {m['season_label']}", str(m["round_label"] or ""),
            f"JST {pd.Timestamp(m['kickoff_jst']):%d/%m/%Y %H:%M}" if pd.notna(m["kickoff_jst"]) else "orario n.d.",
            f"UTC {pd.Timestamp(m['kickoff_utc']):%H:%M}" if pd.notna(m["kickoff_utc"]) else "",
            STATUS_IT.get(m["status"], m["status"])]
    st.caption(" · ".join(x for x in info if x))
    t = st.tabs(["Riepilogo", "Formazioni", "Eventi", "Statistiche", "Giocatori", "Pre-partita", "Pronostico"])
    with t[0]:
        rows = {"1° tempo": (m["ht_home"], m["ht_away"]), "2° tempo": (m["sh_home"], m["sh_away"]),
                "90'": (m["reg_home"], m["reg_away"]), "Supplementari": (m["et_home"], m["et_away"]),
                "Rigori": (m["pen_home"], m["pen_away"])}
        st.dataframe(pd.DataFrame([{"fase": k, "casa": v[0], "ospite": v[1]} for k, v in rows.items()]),
                     hide_index=True)
        st.write({"Stadio": m["venue_name"], "Arbitro": m["referee_name"], "Recupero 1T": m["added_time_1h"],
                  "Recupero 2T": m["added_time_2h"], "A tavolino": bool(m["awarded"]), "Spettatori": m["attendance"]})
    with t[1]:
        lu = q("""SELECT l.team_id, t.name AS squadra, l.formation, c.name AS allenatore FROM lineups l
                  JOIN teams t ON t.id=l.team_id LEFT JOIN coaches c ON c.id=l.coach_id WHERE l.match_id=%s""",
               (match_id,))
        if lu.empty:
            st.info("Formazioni non disponibili (non vengono mai ricostruite o inventate).")
        cols = st.columns(2)
        for i, r in enumerate(lu.itertuples()):
            with cols[i % 2]:
                st.markdown(f"**{r.squadra}** — modulo {r.formation or 'n.d.'} — all. {r.allenatore or 'n.d.'}")
                pl = q("""SELECT lp.shirt_number AS n, p.name AS giocatore, lp.position AS ruolo, lp.grid,
                                 lp.is_starter AS titolare, lp.is_captain AS capitano
                          FROM lineup_players lp JOIN players p ON p.id=lp.player_id
                          WHERE lp.match_id=%s AND lp.team_id=%s
                          ORDER BY NOT lp.is_starter, CASE lp.position WHEN 'G' THEN 1 WHEN 'D' THEN 2
                                   WHEN 'M' THEN 3 WHEN 'F' THEN 4 ELSE 5 END, lp.grid""", (match_id, r.team_id))
                st.dataframe(pl, hide_index=True, use_container_width=True)
                un = q("""SELECT p.name AS giocatore, u.kind AS tipo, u.reason AS motivo FROM unavailable_players u
                          JOIN players p ON p.id=u.player_id WHERE u.match_id=%s AND u.team_id=%s""", (match_id, r.team_id))
                if not un.empty:
                    st.markdown("Indisponibili")
                    st.dataframe(un, hide_index=True)
    with t[2]:
        ev = q("""SELECT e.minute AS min, e.extra_minute AS rec, t.name AS squadra, e.kind AS tipo, e.detail AS dettaglio,
                         p.name AS giocatore, rp.name AS "assist / cambio", e.comments AS note
                  FROM match_events e LEFT JOIN teams t ON t.id=e.team_id LEFT JOIN players p ON p.id=e.player_id
                  LEFT JOIN players rp ON rp.id=e.related_player_id WHERE e.match_id=%s ORDER BY e.seq""", (match_id,))
        st.dataframe(ev, hide_index=True, use_container_width=True) if not ev.empty else st.info("Nessun evento disponibile.")
    with t[3]:
        ts = q("""SELECT t.name AS squadra, s.* FROM team_match_stats s JOIN teams t ON t.id=s.team_id
                  WHERE s.match_id=%s AND s.period='FT'""", (match_id,))
        if ts.empty:
            st.info("Statistiche non disponibili per questa partita.")
        else:
            show = ts.drop(columns=["match_id", "team_id", "period", "source_id", "extra"]).set_index("squadra").T
            st.dataframe(show, use_container_width=True)
            st.caption("Celle vuote = dato non fornito dalla fonte. Falli subiti = falli commessi dall'avversario.")
    with t[4]:
        ps = q("""SELECT t.name AS squadra, p.name AS giocatore, s.position AS ruolo, s.minutes AS minuti, s.rating AS voto,
                         s.goals AS gol, s.assists AS assist, s.shots_total AS tiri, s.shots_on_target AS "in porta",
                         s.passes_total AS passaggi, s.passes_key AS "passaggi chiave", s.tackles AS contrasti,
                         s.duels_won AS "duelli vinti", s.fouls_committed AS falli, s.fouls_drawn AS "falli subiti",
                         s.yellow_cards AS gialli, s.red_cards AS rossi, s.saves AS parate
                  FROM player_match_stats s JOIN players p ON p.id=s.player_id JOIN teams t ON t.id=s.team_id
                  WHERE s.match_id=%s ORDER BY t.name, s.minutes DESC NULLS LAST""", (match_id,))
        st.dataframe(ps, hide_index=True, use_container_width=True) if not ps.empty else st.info("Statistiche individuali non disponibili.")
    with t[5]:
        df = matches_df()
        row = df[df["match_id"] == match_id].iloc[0].to_dict()
        pm = analysis.pre_match(df, row)
        n = st.radio("Ultime partite", [5, 10, 20], horizontal=True, index=1, key=f"n{match_id}")
        f = pm["forma"][n]
        st.dataframe(pd.DataFrame({m["home_team"]: f["casa"], m["away_team"]: f["ospite"]}), use_container_width=True)
        st.markdown(f"**{m['home_team']} in casa vs {m['away_team']} in trasferta** (ultime 10)")
        ct = pm["casa_trasferta"]
        st.dataframe(pd.DataFrame({"casa in casa": ct["casa_in_casa"], "ospite in trasferta": ct["ospite_in_trasferta"]}),
                     use_container_width=True)
        c1, c2 = st.columns(2)
        cols_show = ["data", "comp", "campo", "avversario", "risultato", "esito", "gf_1t", "gs_1t", "tiri", "tiri_porta",
                     "corner", "cartellini"]
        c1.markdown(f"**Ultime di {m['home_team']}**")
        c1.dataframe(pm["ultime_casa"][cols_show], hide_index=True)
        c2.markdown(f"**Ultime di {m['away_team']}**")
        c2.dataframe(pm["ultime_ospite"][cols_show], hide_index=True)
        st.markdown("**Confronti diretti**")
        st.dataframe(pm["h2h"], hide_index=True) if not pm["h2h"].empty else st.caption("Nessun precedente nel database.")
        od = q("""SELECT bookmaker, market AS mercato, selection AS esito, line AS linea, price AS quota, fetched_at AS rilevata
                  FROM odds WHERE match_id=%s ORDER BY market, selection, fetched_at""", (match_id,))
        st.markdown("**Andamento delle quote**")
        if od.empty:
            st.caption("Nessuna quota raccolta per questa partita.")
        else:
            od["quota"] = pd.to_numeric(od["quota"])
            mk = st.selectbox("Mercato", sorted(od["mercato"].unique()), key=f"mk{match_id}")
            sub = od[od["mercato"] == mk]
            piv = sub.pivot_table(index="rilevata", columns="esito", values="quota", aggfunc="mean")
            st.line_chart(piv)
    with t[6]:
        show_prediction(match_id)


def match_table(df: pd.DataFrame, key: str):
    if df.empty:
        st.info("Nessuna partita.")
        return None
    view = df.assign(
        ora_jst=pd.to_datetime(df["kickoff_jst"]).dt.strftime("%d/%m/%Y %H:%M"),
        risultato=df.apply(lambda r: "" if pd.isna(r["home_goals"]) else f"{int(r['home_goals'])}-{int(r['away_goals'])}"
                           + (f" ({int(r['pen_home'])}-{int(r['pen_away'])} rig.)" if pd.notna(r["pen_home"]) else ""), axis=1),
        stato=df["status"].map(lambda s: STATUS_IT.get(s, s)))
    cols = ["id", "competition_code", "season_label", "round_label", "ora_jst", "home_team", "risultato", "away_team", "stato"]
    st.dataframe(view[cols], hide_index=True, use_container_width=True)
    labels = {int(r.id): f"{r.ora_jst} · {r.home_team} - {r.away_team}" for r in view.itertuples()}
    return st.selectbox("Apri partita", list(labels), format_func=labels.get, key=key)


if page == "Prossime partite":
    st.title("Prossime partite")
    days = st.slider("Giorni", 1, 14, 7)
    df = q("""SELECT * FROM v_matches WHERE status IN ('scheduled','tbd','live_1h','halftime','live_2h','live_et',
              'break_et','penalties') AND kickoff_utc BETWEEN now() - interval '3 hours' AND now() + %s * interval '1 day'
              ORDER BY kickoff_utc""", (days,))
    mid = match_table(df, "up")
    if mid:
        show_match(mid)

elif page == "Partite":
    st.title("Partite")
    so = season_options()
    if so.empty:
        st.warning("Database vuoto: esegui `python -m jdb init` e poi `python -m jdb auto`.")
        st.stop()
    c1, c2, c3 = st.columns(3)
    comp = c1.selectbox("Competizione", ["J1", "J2", "EC"], format_func={"J1": "J1 League", "J2": "J2 League",
                                                                       "EC": "Emperor's Cup"}.get)
    ss = so[so["code"] == comp]
    if ss.empty:
        st.info("Nessuna stagione per questa competizione.")
        st.stop()
    season = c2.selectbox("Stagione", ss["id"].tolist(), format_func=dict(zip(ss["id"], ss["label"])).get)
    team = c3.text_input("Filtra squadra")
    df = q("SELECT * FROM v_matches WHERE season_id=%s ORDER BY kickoff_utc", (int(season),))
    if team:
        df = df[df["home_team"].str.contains(team, case=False) | df["away_team"].str.contains(team, case=False)]
    mid = match_table(df, "all")
    if mid:
        show_match(mid)

elif page == "Classifiche":
    st.title("Classifiche")
    so = season_options()
    so = so[so["code"].isin(["J1", "J2"])]
    if so.empty:
        st.stop()
    season = st.selectbox("Stagione", so["id"].tolist(),
                          format_func=dict(zip(so["id"], so["code"] + " " + so["label"])).get)
    off = q("""SELECT group_name AS girone, rank AS pos, t.name AS squadra, points AS punti, played AS g, won AS v,
                      drawn AS n, lost AS p, goals_for AS gf, goals_against AS gs, form AS forma, description AS zona
               FROM standings_snapshots s JOIN teams t ON t.id=s.team_id
               WHERE season_id=%s AND snapshot_date=(SELECT max(snapshot_date) FROM standings_snapshots WHERE season_id=%s)
               ORDER BY group_name, rank""", (int(season), int(season)))
    if not off.empty:
        st.subheader("Ufficiale (ultimo aggiornamento)")
        st.dataframe(off, hide_index=True, use_container_width=True)
    st.subheader("Calcolata dai risultati (3-1-0)")
    st.dataframe(q("""SELECT team AS squadra, points AS punti, played AS g, won AS v, drawn AS n, lost AS p,
                             goals_for AS gf, goals_against AS gs, goal_diff AS dr FROM v_standings_computed
                      WHERE season_id=%s ORDER BY points DESC, goal_diff DESC, goals_for DESC""", (int(season),)),
                 hide_index=True, use_container_width=True)

elif page == "Squadre":
    st.title("Squadre")
    teams = q("SELECT id, name FROM teams ORDER BY name")
    if teams.empty:
        st.stop()
    tid = st.selectbox("Squadra", teams["id"].tolist(), format_func=dict(zip(teams["id"], teams["name"])).get)
    df = matches_df()
    p = analysis.team_perspective(df[df["usable"]], int(tid))
    n = st.select_slider("Ultime partite", [5, 10, 20, 38, 100], value=20)
    c1, c2, c3 = st.columns(3)
    c1.markdown("**Tutte**"); c1.dataframe(pd.Series(analysis.summary(p.head(n))), use_container_width=True)
    c2.markdown("**In casa**"); c2.dataframe(pd.Series(analysis.summary(p[p["campo"] == "C"].head(n))), use_container_width=True)
    c3.markdown("**In trasferta**"); c3.dataframe(pd.Series(analysis.summary(p[p["campo"] == "T"].head(n))), use_container_width=True)
    st.markdown("**Giocatori (statistiche aggregate)**")
    st.dataframe(q("""SELECT p.name AS giocatore, count(*) AS presenze, sum(minutes) AS minuti, sum(goals) AS gol,
                             sum(assists) AS assist, sum(shots_total) AS tiri, sum(shots_on_target) AS "in porta",
                             sum(yellow_cards) AS gialli, sum(red_cards) AS rossi, round(avg(rating), 2) AS voto_medio
                      FROM player_match_stats s JOIN players p ON p.id=s.player_id
                      WHERE s.team_id=%s AND COALESCE(s.minutes, 0) > 0
                      GROUP BY p.name ORDER BY minuti DESC NULLS LAST""", (int(tid),)),
                 hide_index=True, use_container_width=True)
    st.markdown("**Trasferimenti**")
    st.dataframe(q("""SELECT tr.transfer_date AS data, p.name AS giocatore, f.name AS da, t.name AS a, tr.kind AS tipo
                      FROM transfers tr JOIN players p ON p.id=tr.player_id LEFT JOIN teams f ON f.id=tr.from_team_id
                      LEFT JOIN teams t ON t.id=tr.to_team_id WHERE tr.from_team_id=%s OR tr.to_team_id=%s
                      ORDER BY tr.transfer_date DESC NULLS LAST LIMIT 100""", (int(tid), int(tid))), hide_index=True)

elif page == "Backtest":
    st.title("Backtest dei modelli")
    st.caption("Walk-forward settimanale: ogni previsione usa solo partite iniziate prima. I parametri si scelgono "
               "sulle stagioni di tuning, che devono finire prima di quelle di test.")
    so = season_options()
    lab = dict(zip(so["id"], so["code"] + " " + so["label"]))
    test = st.multiselect("Stagioni di test", so["id"].tolist(), format_func=lab.get)
    tune = st.multiselect("Stagioni di tuning (precedenti, facoltative)", so["id"].tolist(), format_func=lab.get)
    edge = st.slider("Valore atteso minimo per simulare una puntata", 0.0, 0.3, 0.05, 0.01)
    if st.button("Esegui backtest", disabled=not test):
        from jdb.backtest import run_backtest
        with st.spinner("Calcolo… (può richiedere qualche minuto)"):
            try:
                res = run_backtest(get_db(), matches_df(), model, [int(x) for x in test], [int(x) for x in tune],
                                   min_edge=edge)
            except ValueError as e:
                st.error(str(e))
                st.stop()
        res.pop("_pred", None)
        st.subheader("Risultati globali")
        st.json(res["globale"])
        st.subheader("Per competizione")
        st.dataframe(pd.DataFrame(res["per_competizione"]).T, use_container_width=True)
        st.subheader("Per stagione")
        st.dataframe(pd.DataFrame(res["per_stagione"]).T, use_container_width=True)
        st.subheader("Simulazione puntate (quote reali, se presenti)")
        st.json(res["scommesse"])
        if res["tuning"]:
            st.subheader("Tuning")
            st.dataframe(pd.DataFrame(res["tuning"]), hide_index=True)
    st.subheader("Storico backtest")
    hist = q("SELECT id, created_at, model, params, n_matches, metrics->'globale' AS globale FROM backtest_runs "
             "ORDER BY created_at DESC LIMIT 30")
    st.dataframe(hist, hide_index=True, use_container_width=True)

elif page == "Stato sistema":
    st.title("Stato del sistema")
    usage = q("SELECT usage_date AS giorno, requests AS richieste, last_remaining AS rimanenti FROM api_usage "
              "ORDER BY usage_date DESC LIMIT 14")
    if not usage.empty:
        st.metric("Richieste API oggi (UTC)", int(usage.iloc[0]["richieste"]), help="Piano gratuito: 100 al giorno")
    st.subheader("Completezza dati per stagione")
    st.dataframe(q("SELECT * FROM v_data_completeness ORDER BY label DESC, competition_code"), hide_index=True,
                 use_container_width=True)
    st.subheader("Ultimi aggiornamenti")
    st.dataframe(q("""SELECT started_at AS inizio, finished_at AS fine, job, status AS esito, requests_used AS richieste,
                             rows_written AS righe, message AS messaggio FROM update_log ORDER BY started_at DESC LIMIT 50"""),
                 hide_index=True, use_container_width=True)
    st.subheader("Utilizzo API (ultimi 14 giorni)")
    st.dataframe(usage, hide_index=True)
