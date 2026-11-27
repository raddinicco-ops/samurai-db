"""Dashboard privata - avvio:  streamlit run dashboard/app.py
Gira solo sul tuo computer (127.0.0.1, vedi .streamlit/config.toml)."""
from __future__ import annotations

import os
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

LOGO = Path(__file__).resolve().parent / "assets" / "logo.png"
st.set_page_config(page_title="Samurai Bets · Database", page_icon=str(LOGO) if LOGO.exists() else "⚽",
                   layout="wide")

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
st.markdown("""
<style>
  .block-container {padding-top: 1.6rem; max-width: 1400px;}
  h1 {color: #2EC4B6; font-weight: 700; letter-spacing: .5px;}
  h2, h3 {color: #F2F1EC;}
  [data-testid="stMetric"] {background: #17302C; border: 1px solid #24463F; border-radius: 14px; padding: 12px 16px;}
  [data-testid="stMetricLabel"] {color: #9FD8CF;}
  [data-testid="stSidebar"] {background: #0B1715; border-right: 1px solid #1E3A34;}
  .stTabs [data-baseweb="tab"] {font-weight: 600;}
  .stTabs [aria-selected="true"] {color: #2EC4B6;}
  div[data-testid="stDataFrame"] {border-radius: 12px; overflow: hidden;}
  .pill {display:inline-block; padding:2px 10px; border-radius:999px; font-size:.8rem; font-weight:600;}
  .won {background:#1F5F3A; color:#B8F5CF;} .lost {background:#6B1F25; color:#FFC9CD;}
  .pending {background:#3A3F45; color:#E2E6EA;} .void {background:#3D3A22; color:#F3E7A6;}
</style>""", unsafe_allow_html=True)

# Password facoltativa (consigliata se apri la dashboard dal telefono): DASHBOARD_PASSWORD nel file .env
_pw = os.environ.get("DASHBOARD_PASSWORD")
if _pw and not st.session_state.get("auth_ok"):
    if LOGO.exists():
        st.image(str(LOGO), width=220)
    typed = st.text_input("Password", type="password")
    if typed and typed == _pw:
        st.session_state["auth_ok"] = True
        st.rerun()
    elif typed:
        st.error("Password errata")
    st.stop()

PAGES = {"Prossime partite": "calendar-event", "Betmaker": "magic", "Bet history": "wallet2", "Tipster": "people",
         "Partite": "list-ul",
         "Classifiche": "trophy", "Squadre": "shield", "Arbitri": "person-badge", "News": "newspaper",
         "Backtest": "graph-up", "Stato sistema": "activity"}
with st.sidebar:
    if LOGO.exists():
        st.image(str(LOGO), use_container_width=True)
    else:
        st.title("Samurai Bets")
    try:
        from streamlit_option_menu import option_menu   # componente open-source (github.com/victoryhb/streamlit-option-menu)
        page = option_menu(None, list(PAGES), icons=list(PAGES.values()), default_index=0, key="nav",
                           styles={"container": {"background-color": "#0B1715", "padding": "0"},
                                   "icon": {"color": "#2EC4B6", "font-size": "16px"},
                                   "nav-link": {"font-size": "15px", "color": "#F2F1EC", "--hover-color": "#17302C"},
                                   "nav-link-selected": {"background-color": "#2EC4B6", "color": "#0E1B19"}})
    except ImportError:
        page = st.radio("Sezione", list(PAGES))
model = st.sidebar.selectbox("Modello pronostici", list(MODEL_NAMES), format_func=lambda k: MODEL_NAMES[k])
st.sidebar.caption(DISCLAIMER)


@st.cache_data(ttl=600, show_spinner=False)
def cached_prediction(match_id: int, model_name: str):
    return predict_match(get_db(), match_id, model_name, df=matches_df())


def publish_to_channel(items: list[dict], note: str = "") -> str | None:
    """Pubblica la schedina (grafica + testo) sul canale Telegram. Restituisce un errore o None."""
    from jdb.graphics import slip_image
    from jdb.telegram import Telegram, esc
    tg = Telegram()
    if not (tg.token and tg.channel_id):
        return "Telegram non configurato: servono TELEGRAM_BOT_TOKEN e TELEGRAM_CHANNEL_ID nel file .env"
    tot = 1.0
    for it in items:
        tot *= float(it["quota"])
    png = slip_image(items, total_odds=tot if len(items) > 1 else None)
    lines = ["🎯 <b>Schedina Samurai Bets</b>"] + [
        f"• {esc(it['partita'])}: {esc(it['mercato'])} <b>{esc(it['esito'])}</b> @{float(it['quota']):.2f}" for it in items]
    if len(items) > 1:
        lines.append(f"Quota totale <b>{tot:.2f}</b>")
    if note:
        lines.append(esc(note))
    lines.append("<i>Gioca responsabilmente · 18+</i>")
    try:
        tg.send_photo(png, "\n".join(lines)[:1000], chat_id=tg.channel_id)
    except Exception as e:
        return f"Invio non riuscito: {e}"
    return None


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
    from jdb import bets as B
    groups: dict[str, list] = {}
    for market, sel in res["markets"].items():
        groups.setdefault(B.group_of(market), []).append((market, sel))
    order = [g for g in B.MARKET_GROUPS if g in groups] + (["Marcatori"] if res.get("lambdas") else [])
    order = list(dict.fromkeys(order))
    if order:
        tabs = st.tabs(order)
        for tab, g in zip(tabs, order):
            with tab:
                if g == "Marcatori":
                    show_scorers(match_id, res["lambdas"])
                    continue
                cols = st.columns(3)
                for i, (market, sel) in enumerate(groups[g]):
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
    if res.get("assenti"):
        a_ = res["assenti"]
        st.markdown(f"**Indisponibili considerati** · gol attesi casa ×{a_['casa']:.2f}, ospite ×{a_['ospite']:.2f}")
        st.dataframe(pd.DataFrame(a_["dettaglio"]), hide_index=True, use_container_width=True)
    with st.expander("Dati usati, campione e dati mancanti"):
        st.json({"campione": res["sample"], "dati_mancanti": res["missing"]})
    st.caption(DISCLAIMER)


@st.cache_data(ttl=600, show_spinner=False)
def cached_scorers(match_id: int, lambdas: tuple):
    from jdb.models.players import scorers
    return scorers(get_db(), match_id, lambdas)


def squad_options(match_id: int) -> dict:
    """Giocatori delle due squadre: dalla formazione se c'è, altrimenti da chi ha giocato negli ultimi 120 giorni."""
    rows = q("""
        WITH m AS (SELECT id, home_team_id, away_team_id, kickoff_utc FROM matches WHERE id=%s)
        SELECT DISTINCT ON (pl.id) pl.id, pl.name, CASE WHEN x.team_id = m.home_team_id THEN 'casa' ELSE 'ospite' END AS side
        FROM m JOIN (
            SELECT lp.team_id, lp.player_id FROM lineup_players lp, m WHERE lp.match_id = m.id
            UNION
            SELECT ps.team_id, ps.player_id FROM player_match_stats ps JOIN matches mm ON mm.id = ps.match_id, m
            WHERE ps.team_id IN (m.home_team_id, m.away_team_id) AND ps.minutes > 0
              AND mm.kickoff_utc BETWEEN m.kickoff_utc - interval '120 days' AND m.kickoff_utc
              AND NOT EXISTS (SELECT 1 FROM lineup_players z WHERE z.match_id = m.id)
        ) x ON true JOIN players pl ON pl.id = x.player_id
        ORDER BY pl.id""", (match_id,))
    rows = rows.sort_values(["side", "name"]) if not rows.empty else rows
    return {int(r.id): f"{r.name} ({r.side})" for r in rows.itertuples()}


def show_scorers(match_id: int, lambdas):
    res = cached_scorers(match_id, tuple(float(x) for x in lambdas))
    st.caption(res["nota"] + ". Autogol esclusi; chi non entra in campo = giocata nulla (regola dei bookmaker).")
    ps = res["giocatori"]
    if not ps:
        st.info("Servono statistiche dei giocatori delle ultime partite per stimare i marcatori.")
        return
    df = pd.DataFrame(ps)
    show = df[["giocatore", "squadra", "ruolo", "gol_stagione", "minuti_attesi", "Marcatore", "Doppietta",
               "Primo marcatore", "Ultimo marcatore", "Marcatore NO"]].copy()
    show["quota equa (segna)"] = (1 / df["Marcatore"]).map(lambda x: f"{x:.2f}")
    for c in ("Marcatore", "Doppietta", "Primo marcatore", "Ultimo marcatore", "Marcatore NO"):
        show[c] = show[c].map(pct)
    side = st.radio("Squadra", ["tutte", "casa", "ospite"], horizontal=True, key=f"sc_side{match_id}")
    if side != "tutte":
        show = show[show["squadra"] == side]
    st.dataframe(show.head(30), hide_index=True, use_container_width=True)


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
        def fmt(x):
            return "—" if x is None or pd.isna(x) else str(int(x))
        st.dataframe(pd.DataFrame([{"fase": k, "casa": fmt(v[0]), "ospite": fmt(v[1])} for k, v in rows.items()]),
                     hide_index=True)
        st.write({"Stadio": m["venue_name"], "Arbitro": m["referee_name"], "Recupero 1T": m["added_time_1h"],
                  "Recupero 2T": m["added_time_2h"], "A tavolino": bool(m["awarded"]), "Spettatori": m["attendance"]})
    with t[1]:
        lu = q("""SELECT l.team_id, t.name AS squadra, l.formation, c.name AS allenatore FROM lineups l
                  JOIN teams t ON t.id=l.team_id LEFT JOIN coaches c ON c.id=l.coach_id WHERE l.match_id=%s""",
               (match_id,))
        if lu.empty:
            st.info("Formazioni non disponibili (non vengono mai ricostruite o inventate).")
        else:
            from jdb.pitch import lineup_svg
            teams_lu = {}
            for r in lu.itertuples():
                xi = get_db().q("""SELECT p.name, lp.shirt_number AS number, lp.grid, lp.is_captain
                                   FROM lineup_players lp JOIN players p ON p.id = lp.player_id
                                   WHERE lp.match_id=%s AND lp.team_id=%s AND lp.is_starter""", (match_id, r.team_id))
                teams_lu[int(r.team_id)] = {"name": r.squadra, "formation": r.formation, "players": xi}
            h, a = teams_lu.get(int(m["home_team_id"])), teams_lu.get(int(m["away_team_id"]))
            svg = lineup_svg(h, a) if h and a else None
            if svg:
                import base64
                st.markdown(f'<img src="data:image/svg+xml;base64,{base64.b64encode(svg.encode()).decode()}" '
                            f'style="width:100%;border-radius:14px">', unsafe_allow_html=True)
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
        st.markdown("**Arbitro**")
        if pd.isna(m["referee_id"]):
            st.caption("Arbitro non ancora designato (di solito viene comunicato a ridosso della partita).")
        else:
            rs = analysis.referee_danger(analysis.referee_stats(get_db(), before=pd.Timestamp(m["kickoff_utc"])))
            rs = rs[rs["referee_id"] == int(m["referee_id"])] if not rs.empty else rs
            if rs.empty:
                st.caption(f"{m['referee_name']}: nessuna partita precedente nel database.")
            else:
                r0 = rs.iloc[0]
                c1, c2, c3, c4 = st.columns(4)
                c1.metric("Arbitro", str(m["referee_name"]))
                c2.metric("Gialli a partita", "—" if pd.isna(r0["gialli_media"]) else f"{r0['gialli_media']:.2f}")
                c3.metric("Rigori a partita", "—" if pd.isna(r0["rigori_per_partita"]) else f"{r0['rigori_per_partita']:.2f}")
                c4.metric("Pericolosità (1-10)", "—" if pd.isna(r0["pericolosita"]) else int(r0["pericolosita"]))
                st.caption(f"{int(r0['partite'])} partite dirette. Medie su {int(r0['partite_con_statistiche'])} partite con statistiche, "
                           f"{int(r0['partite_con_eventi'])} con eventi. Over 3.5 gialli: "
                           f"{'—' if pd.isna(r0['perc_over_3_5_gialli']) else str(r0['perc_over_3_5_gialli']) + '%'}.")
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

elif page == "Arbitri":
    st.title("Arbitri")
    c1, c2, c3 = st.columns(3)
    comp = c1.selectbox("Competizione", ["Tutte", "J1", "J2", "EC"])
    period = c2.selectbox("Periodo", ["Tutto lo storico", "Ultimi 24 mesi", "Ultimi 12 mesi"])
    min_n = c3.number_input("Minimo partite dirette", min_value=1, value=1, step=1)
    since = {"Ultimi 12 mesi": pd.Timestamp.now(tz="UTC") - pd.Timedelta(days=365),
             "Ultimi 24 mesi": pd.Timestamp.now(tz="UTC") - pd.Timedelta(days=730)}.get(period)
    rs = analysis.referee_stats(get_db(), None if comp == "Tutte" else comp, since=since)
    if rs.empty:
        st.info("Nessun arbitro nel periodo scelto: lo storico si sta ancora caricando.")
        st.stop()
    rs = analysis.referee_danger(rs)
    rs = rs[rs["partite"] >= min_n].sort_values(["pericolosita", "punti_cartellino_media"], ascending=False,
                                                na_position="last")
    league = rs["media_generale_punti_cartellino"].dropna()
    st.caption(f"{len(rs)} arbitri. Pericolosità 1-10 = quanto è severo con i cartellini rispetto agli altri "
               f"(gialli + 2 x rossi a partita, corretto per il numero di partite; servono almeno 5 partite "
               f"con statistiche). Media generale: {league.iloc[0] if len(league) else '—'} punti cartellino a partita.")
    view = rs[["arbitro", "pericolosita", "partite", "gialli_media", "rossi_media", "punti_cartellino_media",
               "perc_over_3_5_gialli", "gialli_casa_media", "gialli_ospite_media", "falli_media",
               "rigori_per_partita", "gol_media", "perc_vittorie_casa", "perc_over_2_5", "partite_con_statistiche",
               "ultima_partita"]].rename(columns={
        "pericolosita": "pericolosità (1-10)", "gialli_media": "gialli/partita", "rossi_media": "rossi/partita",
        "punti_cartellino_media": "punti cartellino", "perc_over_3_5_gialli": "% over 3.5 gialli",
        "gialli_casa_media": "gialli casa", "gialli_ospite_media": "gialli ospite", "falli_media": "falli/partita",
        "rigori_per_partita": "rigori/partita", "gol_media": "gol/partita", "perc_vittorie_casa": "% vitt. casa",
        "perc_over_2_5": "% over 2.5", "partite_con_statistiche": "partite con stat."})
    st.dataframe(view, hide_index=True, use_container_width=True)
    if rs.empty:
        st.stop()
    rid = st.selectbox("Dettaglio arbitro", rs["referee_id"].tolist(),
                       format_func=dict(zip(rs["referee_id"], rs["arbitro"])).get)
    st.dataframe(analysis.referee_matches(get_db(), int(rid)), hide_index=True, use_container_width=True)

elif page == "News":
    st.title("News")
    teams = q("SELECT id, name FROM teams ORDER BY name")
    tsel = st.selectbox("Squadra", [None] + teams["id"].tolist() if not teams.empty else [None],
                        format_func=lambda x: "Tutte" if x is None else dict(zip(teams["id"], teams["name"])).get(x))
    tabs = st.tabs(["Infortuni e squalifiche", "Trasferimenti", "Allenatori", "Notizie", "Emperor's Cup"])

    def headlines(category):
        nw = q("""SELECT n.title, n.url, n.source, n.published_at, t.name AS squadra FROM news n
                  LEFT JOIN teams t ON t.id = n.team_id
                  WHERE n.category = %s AND (%s::int IS NULL OR n.team_id = %s::int)
                  ORDER BY n.published_at DESC NULLS LAST LIMIT 60""", (category, tsel, tsel))
        if nw.empty:
            st.caption("Nessuna notizia (si aggiornano ogni 3 ore).")
            return
        for r in nw.itertuples():
            when = "" if pd.isna(r.published_at) else pd.Timestamp(r.published_at).tz_convert("Europe/Rome").strftime("%d/%m %H:%M")
            tag = f" · {r.squadra}" if isinstance(r.squadra, str) else ""
            st.markdown(f"- [{r.title}]({r.url})  \n  <small>{r.source or ''} · {when}{tag}</small>",
                        unsafe_allow_html=True)
    with tabs[0]:
        st.subheader("Indisponibili per le prossime partite")
        un = q("""SELECT vm.kickoff_jst AS partita_jst, vm.home_team || ' - ' || vm.away_team AS partita,
                         t.name AS squadra, p.name AS giocatore, u.kind AS tipo, u.reason AS motivo
                  FROM unavailable_players u JOIN v_matches vm ON vm.id = u.match_id
                  JOIN teams t ON t.id = u.team_id JOIN players p ON p.id = u.player_id
                  WHERE vm.kickoff_utc > now() - interval '3 hours' AND (%s::int IS NULL OR u.team_id = %s::int)
                  ORDER BY vm.kickoff_utc, t.name""", (tsel, tsel))
        if un.empty:
            st.caption("Nessun indisponibile segnalato dalla fonte per le prossime partite.")
        else:
            st.dataframe(un, hide_index=True, use_container_width=True)
        st.subheader("Notizie")
        headlines("Infortuni e squalifiche")
    with tabs[1]:
        st.subheader("Trasferimenti registrati (ultimi 120 giorni)")
        tr = q("""SELECT tr.transfer_date AS data, p.name AS giocatore, f.name AS da, t.name AS a, tr.kind AS tipo
                  FROM transfers tr JOIN players p ON p.id=tr.player_id LEFT JOIN teams f ON f.id=tr.from_team_id
                  LEFT JOIN teams t ON t.id=tr.to_team_id
                  WHERE tr.transfer_date > current_date - 120
                    AND (%s::int IS NULL OR tr.from_team_id = %s::int OR tr.to_team_id = %s::int)
                  ORDER BY tr.transfer_date DESC LIMIT 200""", (tsel, tsel, tsel))
        st.dataframe(tr, hide_index=True, use_container_width=True) if not tr.empty else st.caption("Nessun trasferimento recente.")
        st.subheader("Notizie")
        headlines("Trasferimenti")
    with tabs[2]:
        headlines("Allenatori")
    with tabs[3]:
        headlines("Notizie")
    with tabs[4]:
        headlines("Emperor's Cup")
    st.caption("Titoli e link da Google News: per leggere l'articolo si apre il sito originale.")

elif page == "Bet history":
    from jdb import bets as B
    st.title("Bet history")
    B.settle_all(get_db())          # aggiorna subito gli esiti con gli ultimi risultati
    rows = get_db().q("SELECT * FROM bets ORDER BY placed_at DESC, id DESC")
    sm = B.summary(rows)
    k1, k2, k3, k4, k5 = st.columns(5)
    k1.metric("Bilancio", f"{sm['profitto']:+.2f} €", delta=f"{sm['profitto']:+.2f} €" if sm["chiuse"] else None)
    k2.metric("ROI", "—" if sm["roi"] is None else f"{sm['roi']:+.1%}",
              delta=None if sm["roi"] is None else f"{sm['roi']:+.1%}")
    k3.metric("Puntato (chiuse)", f"{sm['puntato']:.2f} €")
    k4.metric("Vinte", "—" if sm["vinte_perc"] is None else f"{sm['vinte_perc']:.0%}")
    k5.metric("In gioco", f"{sm['in_gioco']:.2f} €", help=f"{sm['in_attesa']} giocate in attesa")
    if rows:
        df = pd.DataFrame(rows)
        for c in ("stake", "payout"):
            df[c] = pd.to_numeric(df[c])
        closed = df[df["status"] != "pending"].copy()
        if not closed.empty:
            closed["data"] = pd.to_datetime(closed["settled_at"].fillna(closed["placed_at"]), utc=True)
            closed = closed.sort_values("data")
            closed["bilancio"] = (closed["payout"].fillna(0) - closed["stake"]).cumsum()
            st.markdown("**Andamento del bilancio**")
            st.area_chart(closed.set_index("data")["bilancio"], color="#2EC4B6")

    from jdb import bankroll as BR
    bst = BR.status(get_db())
    clv_map = BR.clv(get_db())
    c1, c2, c3 = st.columns(3)
    c1.metric("Cassa attuale", f"{bst['cassa']:.2f} €", help="Cassa iniziale + profitto delle giocate chiuse")
    c2.metric("Settimana", f"{bst['risultato_settimana']:+.2f} €",
              delta="stop-loss raggiunto" if bst["stop_loss_raggiunto"] else None, delta_color="inverse")
    if clv_map:
        vals = [v["clv"] for v in clv_map.values()]
        c3.metric("CLV medio", f"{sum(vals) / len(vals):+.1%}",
                  help=f"Quota presa vs quota di chiusura su {len(vals)} selezioni; "
                       f"battuta la chiusura nel {sum(v > 0 for v in vals) / len(vals):.0%} dei casi")
    else:
        c3.metric("CLV medio", "—", help="Serve la quota di chiusura delle partite giocate (raccolta in automatico)")
    with st.expander("Impostazioni cassa"):
        s_ = bst["impostazioni"]
        cc = st.columns(5)
        new = {"cassa_iniziale": cc[0].number_input("Cassa iniziale (€)", min_value=1.0, value=s_["cassa_iniziale"], step=10.0),
               "frazione_kelly": cc[1].number_input("Frazione di Kelly", min_value=0.05, max_value=1.0,
                                                    value=s_["frazione_kelly"], step=0.05),
               "puntata_max_perc": cc[2].number_input("Puntata max (% cassa)", min_value=0.005, max_value=0.5,
                                                      value=s_["puntata_max_perc"], step=0.005, format="%.3f"),
               "stop_loss_settimanale_perc": cc[3].number_input("Stop-loss settimanale (% cassa)", min_value=0.01,
                                                                max_value=1.0, value=s_["stop_loss_settimanale_perc"],
                                                                step=0.01),
               "puntata_min": cc[4].number_input("Puntata minima (€)", min_value=0.1, value=s_["puntata_min"], step=0.5)}
        if st.button("Salva impostazioni"):
            BR.save_settings(get_db(), new)
            st.success("Salvate.")
        st.caption("Kelly frazionato: si punta una parte della quota 'ottimale' perché le probabilità del modello "
                   "sono stime. 25% è un valore prudente molto usato.")

    tab_list, tab_new, tab_stats = st.tabs(["Giocate", "Nuova giocata", "Analisi"])
    with tab_new:
        up = q("""SELECT id, kickoff_jst, competition_code, home_team, away_team FROM v_matches
                  WHERE kickoff_utc BETWEEN now() - interval '3 days' AND now() + interval '14 days'
                  ORDER BY kickoff_utc""")
        mlabels = {None: "Partita fuori database (esito a mano)"}
        mlabels.update({int(r.id): f"{pd.Timestamp(r.kickoff_jst):%d/%m %H:%M} · {r.competition_code} · "
                                   f"{r.home_team} - {r.away_team}" for r in up.itertuples()})
        if True:  # widget normali (non form) così l'elenco esiti si aggiorna quando cambi mercato
            c1, c2, c3 = st.columns(3)
            stake = c1.number_input("Puntata (€)", min_value=0.0, value=5.0, step=0.5)
            book = c2.text_input("Bookmaker", value="")
            nsel = c3.number_input("Numero selezioni", min_value=1, max_value=12, value=1, step=1)
            sels = []
            for i in range(int(nsel)):
                st.markdown(f"**Selezione {i + 1}**")
                a, b_, c, d, e = st.columns([3, 2, 1.3, 1, 1])
                mid = a.selectbox("Partita", list(mlabels), format_func=mlabels.get, key=f"m{i}")
                market = b_.selectbox("Mercato", list(B.MARKETS), key=f"k{i}",
                                      format_func=lambda k: f"{B.group_of(k)} · {k}")
                opts = B.MARKETS[market]
                player_id = None
                if market in B.PLAYER_MARKETS:
                    plist = squad_options(mid) if mid is not None else {}
                    if plist:
                        player_id = c.selectbox("Giocatore", list(plist), format_func=plist.get, key=f"p{i}")
                        sel = plist[player_id].split(" (")[0]
                    else:
                        sel = c.text_input("Giocatore", key=f"s{i}")
                        st.caption("Scegli una partita del database per l'esito automatico del marcatore.")
                else:
                    sel = c.selectbox("Esito", opts, key=f"s{i}") if opts else c.text_input("Esito", key=f"s{i}")
                line = d.number_input("Linea", value=float(B.DEFAULT_LINES.get(market, 2.5)), step=0.5,
                                      key=f"l{i}_{market}") if market in B.LINE_MARKETS else None
                odds = e.number_input("Quota", min_value=1.01, value=1.80, step=0.05, key=f"o{i}")
                desc = None if mid is not None else st.text_input("Descrizione partita", key=f"d{i}")
                sels.append({"match_id": mid, "description": desc, "market": market, "selection": sel,
                             "line": line, "odds": odds, "player_id": player_id})
            note = st.text_input("Note")
            publish = st.checkbox("Pubblica sul canale Telegram", value=False, key="pub_new")
            if st.button("Salva giocata", type="primary"):
                try:
                    B.add_bet(get_db(), float(stake), sels, book or None, note=note or None)
                    st.success("Giocata salvata: l'esito si aggiorna da solo con i risultati.")
                    if publish:
                        items = [{"partita": (mlabels[x["match_id"]].split(" · ")[-1] if x["match_id"] else (x["description"] or "—")),
                                  "mercato": x["market"],
                                  "esito": x["selection"] + ("" if x["line"] is None else f" {x['line']}"),
                                  "quota": x["odds"]} for x in sels]
                        err = publish_to_channel(items, note or "")
                        st.error(err) if err else st.success("Pubblicata sul canale Telegram.")
                except ValueError as err:
                    st.error(str(err))
    with tab_list:
        if not rows:
            st.info("Nessuna giocata ancora. Aggiungila da 'Nuova giocata' o dal Betmaker.")
        else:
            sel_rows = get_db().q("""
                SELECT s.bet_id, s.id AS sel_id, COALESCE(vm.home_team || ' - ' || vm.away_team, s.description, '—') AS partita,
                       s.market, s.selection, s.line, s.odds, s.status
                FROM bet_selections s LEFT JOIN v_matches vm ON vm.id = s.match_id ORDER BY s.bet_id, s.id""")
            by_bet = {}
            for r in sel_rows:
                by_bet.setdefault(int(r["bet_id"]), []).append(r)
            label = {"won": "VINTA", "lost": "PERSA", "pending": "IN ATTESA", "void": "NULLA", "cashout": "CASHOUT",
                     "manual": "DA CONFERMARE"}
            table = []
            for r in rows:
                ss = by_bet.get(int(r["id"]), [])
                q_tot = 1.0
                for x in ss:
                    q_tot *= float(x["odds"])
                profit = None if r["status"] == "pending" else float(r["payout"] or 0) - float(r["stake"])
                clvs = [clv_map[int(x["sel_id"])]["clv"] for x in ss if int(x["sel_id"]) in clv_map]
                table.append({"id": int(r["id"]), "CLV": (f"{sum(clvs) / len(clvs):+.1%}" if clvs else "—"), "data": pd.Timestamp(r["placed_at"]).tz_convert("Europe/Rome").strftime("%d/%m/%Y"),
                              "esito": label.get(r["status"], r["status"]),
                              "giocata": " + ".join(f"{x['partita']}: {x['market']} {x['selection']}"
                                                    f"{'' if x['line'] is None else ' ' + str(float(x['line']))} @{float(x['odds']):.2f}"
                                                    for x in ss),
                              "puntata": float(r["stake"]), "quota": round(q_tot, 2),
                              "vincita potenziale": round(float(r["stake"]) * q_tot, 2),
                              "profitto": profit, "bookmaker": r["bookmaker"] or ""})
            tdf = pd.DataFrame(table)

            def color(row):
                c = {"VINTA": "background-color:#123D27;color:#B8F5CF", "CASHOUT": "background-color:#123D27;color:#B8F5CF",
                     "PERSA": "background-color:#4A1419;color:#FFC9CD",
                     "NULLA": "background-color:#3D3A22;color:#F3E7A6"}.get(row["esito"], "")
                return [c] * len(row)
            st.dataframe(tdf.style.apply(color, axis=1).format({"puntata": "{:.2f} €", "vincita potenziale": "{:.2f} €",
                                                               "profitto": lambda v: "—" if pd.isna(v) else f"{v:+.2f} €"}),
                         hide_index=True, use_container_width=True)
            with st.expander("Correggi o elimina una giocata"):
                bid = st.selectbox("Giocata", tdf["id"].tolist(),
                                   format_func=lambda i: f"#{i} · {tdf.set_index('id').loc[i, 'giocata'][:80]}")
                c1, c2, c3 = st.columns(3)
                forced = c1.selectbox("Esito manuale", ["automatico", "won", "lost", "void", "cashout"],
                                      format_func={"automatico": "Automatico (dai risultati)", "won": "Vinta",
                                                   "lost": "Persa", "void": "Nulla (rimborso)", "cashout": "Cashout"}.get)
                cash = c2.number_input("Incasso cashout / vincita (€)", min_value=0.0, value=0.0, step=0.5)
                if c3.button("Applica"):
                    B.set_manual(get_db(), int(bid), None if forced == "automatico" else forced,
                                 cash if forced in ("cashout", "won") and cash > 0 else None)
                    st.rerun()
                for x in by_bet.get(int(bid), []):
                    if x["status"] == "manual":
                        cc1, cc2 = st.columns([3, 1])
                        res = cc1.selectbox(f"Esito di '{x['partita']}: {x['market']} {x['selection']}'",
                                            ["won", "lost", "void"], key=f"sm{x['sel_id']}",
                                            format_func={"won": "Vinta", "lost": "Persa", "void": "Nulla"}.get)
                        if cc2.button("Conferma", key=f"sb{x['sel_id']}"):
                            B.set_selection_manual(get_db(), int(x["sel_id"]), res)
                            st.rerun()
                if st.button("Elimina giocata", type="secondary"):
                    B.delete_bet(get_db(), int(bid))
                    st.rerun()
    with tab_stats:
        if rows:
            st_rows = pd.DataFrame(get_db().q("""
                SELECT s.market AS mercato, count(*) AS selezioni,
                       count(*) FILTER (WHERE s.status = 'won') AS vinte,
                       count(*) FILTER (WHERE s.status = 'lost') AS perse,
                       round(avg(s.odds)::numeric, 2) AS quota_media
                FROM bet_selections s GROUP BY s.market ORDER BY selezioni DESC"""))
            st.markdown("**Per mercato (selezioni)**")
            st.dataframe(st_rows, hide_index=True, use_container_width=True)
            mdf = pd.DataFrame(rows)
            mdf = mdf[mdf["status"] != "pending"]
            if not mdf.empty:
                mdf["mese"] = pd.to_datetime(mdf["placed_at"], utc=True).dt.strftime("%Y-%m")
                mdf["profitto"] = pd.to_numeric(mdf["payout"]).fillna(0) - pd.to_numeric(mdf["stake"])
                st.markdown("**Profitto per mese**")
                st.bar_chart(mdf.groupby("mese")["profitto"].sum(), color="#2EC4B6")
                bk = mdf.groupby(mdf["bookmaker"].fillna("—"))["profitto"].agg(["count", "sum"]).rename(
                    columns={"count": "giocate", "sum": "profitto"})
                st.markdown("**Per bookmaker**")
                st.dataframe(bk, use_container_width=True)

elif page == "Betmaker":
    from jdb.betmaker import GROUPS, PROFILES, build_slip, pick_for_match
    st.title("Betmaker")
    st.caption("Scegli le partite: per ognuna propone una giocata in base al modello selezionato a sinistra. "
               "Sono stime statistiche, non certezze. Gioca solo cifre che puoi permetterti di perdere.")
    days = st.slider("Partite nei prossimi giorni", 1, 14, 7, key="bm_days")
    up = q("""SELECT id, kickoff_jst, competition_code, home_team, away_team FROM v_matches
              WHERE status IN ('scheduled','tbd') AND kickoff_utc BETWEEN now() AND now() + %s * interval '1 day'
              ORDER BY kickoff_utc""", (days,))
    if up.empty:
        st.info("Nessuna partita in programma nel periodo scelto.")
        st.stop()
    labels = {int(r.id): f"{pd.Timestamp(r.kickoff_jst):%d/%m %H:%M} · {r.competition_code} · {r.home_team} - {r.away_team}"
              for r in up.itertuples()}
    chosen = st.multiselect("Partite", list(labels), format_func=labels.get)
    c1, c2 = st.columns(2)
    profile = c1.radio("Profilo", list(PROFILES), index=1, horizontal=True)
    c2.caption({"Prudente": "Mercati più sicuri (doppia chance, under/over, corner...), probabilità alte.",
                "Equilibrato": "Tutti i mercati principali, probabilità tra 55% e 80%.",
                "Aggressivo": "Anche esiti meno probabili e partite con pochi dati, quote più alte."}[profile])
    groups_sel = st.multiselect("Tipi di mercato", list(GROUPS), default=list(GROUPS),
                                help="Il Betmaker sceglie solo tra questi. Il profilo Prudente usa comunque solo i mercati più sicuri.")
    allowed = set().union(*(GROUPS[g] for g in groups_sel)) if groups_sel else None
    from jdb import bankroll as BR
    bstat = BR.status(get_db())
    if bstat["stop_loss_raggiunto"]:
        st.error(f"Stop-loss settimanale raggiunto ({bstat['risultato_settimana']:+.2f} €): il Betmaker non "
                 "consiglia puntate fino a lunedì. Puoi cambiare il limite nel Bet history.")
    if st.button("Genera giocata", disabled=not chosen):
        st.session_state["bm_picks"] = None
        picks = []
        with st.spinner("Calcolo le probabilità per ogni partita…"):
            for mid in chosen:
                res = cached_prediction(int(mid), model)
                picks.append(pick_for_match({**res, "label": labels[mid], "match_id": mid}, profile, allowed))
        rows = []
        for p in picks:
            c = p.get("scelta")
            rows.append({"partita": p["partita"], "mercato": c["mercato"] if c else "—", "esito": c["esito"] if c else "—",
                         "probabilità": pct(c["prob"]) if c else "—",
                         "quota equa": f"{c['quota_equa']:.2f}" if c else "—",
                         "quota media": f"{c['quota']:.2f}" if c and c["quota"] else "—",
                         "valore atteso": pct(c["valore_atteso"]) if c and c["valore_atteso"] is not None else "—",
                         "puntata Kelly": (lambda k: f"{k[0]:.2f} €" if k[0] else "—")(
                             BR.suggested_stake(c["prob"], c["quota"], bstat)) if c else "—",
                         "affidabilità": p["affidabilita"], "perché": p["motivo"]})
        st.dataframe(pd.DataFrame(rows), hide_index=True, use_container_width=True)
        st.session_state["bm_picks"] = picks
        slip = build_slip(picks)
        if slip["selezioni"]:
            m1, m2, m3 = st.columns(3)
            m1.metric("Selezioni", slip["selezioni"])
            m2.metric("Probabilità multipla", pct(slip["probabilita_multipla"]))
            m3.metric("Quota equa multipla", f"{slip['quota_equa_multipla']:.2f}")
            if "quota_multipla" in slip:
                st.write(f"Quota multipla (quote medie): **{slip['quota_multipla']:.2f}** · valore atteso "
                         f"**{slip['valore_atteso_multipla']:+.1%}**")
            st.caption("Quota equa = quota che rispecchia esattamente la probabilità del modello: conviene giocare "
                       "solo se il bookmaker paga di più. Ogni selezione aggiunta abbassa la probabilità della "
                       "multipla; le singole sono più controllabili.")
        else:
            st.warning("Nessuna giocata proposta con questo profilo: prova un altro profilo o altre partite.")
    saved = [p for p in (st.session_state.get("bm_picks") or []) if p.get("scelta")]
    if saved:
        st.caption(f"Puntata Kelly = {bstat['impostazioni']['frazione_kelly']:.0%} di Kelly sulla cassa attuale "
                   f"({bstat['cassa']:.2f} €), massimo {bstat['impostazioni']['puntata_max_perc']:.0%} a giocata; "
                   "calcolata solo con quote reali.")
        from jdb.graphics import slip_image
        tot = 1.0
        for p in saved:
            tot *= p["scelta"]["quota"] or p["scelta"]["quota_equa"]
        png = slip_image([{"partita": p["partita"].split(" · ")[-1], "mercato": p["scelta"]["mercato"],
                           "esito": p["scelta"]["esito"], "quota": p["scelta"]["quota"] or p["scelta"]["quota_equa"],
                           "orario": " · ".join(p["partita"].split(" · ")[:2]) + " JST"} for p in saved],
                         total_odds=tot if len(saved) > 1 else None)
        with st.expander("Grafica per Instagram / Telegram"):
            st.image(png, width=360)
            st.download_button("Scarica immagine", png, file_name="schedina_samurai_bets.png", mime="image/png")
            from jdb.telegram import Telegram
            tg = Telegram()
            if tg.token:
                cc1, cc2 = st.columns(2)
                caption = st.text_input("Testo del post", value="🎯 Schedina Samurai Bets")
                if tg.chat_id and cc1.button("Invia a me su Telegram"):
                    tg.send_photo(png, caption)
                    st.success("Inviata.")
                if tg.channel_id and cc2.button("Pubblica sul canale"):
                    tg.send_photo(png, caption, chat_id=tg.channel_id)
                    st.success("Pubblicata sul canale.")
            else:
                st.caption("Per inviarla su Telegram imposta TELEGRAM_BOT_TOKEN nel file .env (vedi README).")
        from jdb import bets as B
        with st.expander("Salva nel Bet history"):
            st.caption("Inserisci la quota reale del tuo bookmaker per ogni selezione (di default la quota equa).")
            with st.form("save_bm"):
                c1, c2, c3 = st.columns(3)
                stake = c1.number_input("Puntata (€)", min_value=0.0, value=5.0, step=0.5)
                book = c2.text_input("Bookmaker")
                as_multi = c3.radio("Come", ["Multipla", "Singole"], horizontal=True)
                publish = st.checkbox("Pubblica sul canale Telegram", value=False)
                sels = []
                pub_items = []
                for i, p in enumerate(saved):
                    c = p["scelta"]
                    market, sel, line = B.normalize_pick(c["mercato"], c["esito"])
                    odds = st.number_input(f"{p['partita']} · {c['mercato']} {c['esito']}", min_value=1.01,
                                           value=float(max(1.01, round(c["quota"] or c["quota_equa"], 2))),
                                           step=0.05, key=f"bmq{i}")
                    sels.append({"match_id": p["match_id"], "market": market, "selection": sel, "line": line,
                                 "odds": odds})
                    pub_items.append({"partita": p["partita"].split(" · ")[-1], "mercato": c["mercato"],
                                      "esito": c["esito"], "quota": odds,
                                      "orario": " · ".join(p["partita"].split(" · ")[:2]) + " JST"})
                if st.form_submit_button("Salva"):
                    try:
                        if as_multi == "Multipla":
                            B.add_bet(get_db(), float(stake), sels, book or None, source="betmaker")
                        else:
                            for x in sels:
                                B.add_bet(get_db(), float(stake), [x], book or None, source="betmaker")
                        st.success("Salvato nel Bet history.")
                        if publish:
                            err = publish_to_channel(pub_items)
                            st.error(err) if err else st.success("Pubblicata sul canale Telegram.")
                    except ValueError as err:
                        st.error(str(err))

elif page == "Tipster":
    from jdb import bets as B
    from jdb import tipsters as T
    st.title("Tipster")
    st.caption("I pronostici di altri messi accanto ai nostri. J-pred e il nostro modello si aggiornano da soli "
               "(ogni 6 ore); gli altri tipster li aggiungi tu. Dopo il fischio d'inizio un pronostico non si può "
               "più cambiare, così il confronto è onesto.")
    tab_up, tab_rank, tab_add, tab_list = st.tabs(["Prossime partite", "Classifica", "Aggiungi pronostico", "Tipster"])
    with tab_up:
        days = st.slider("Giorni", 1, 14, 7, key="tp_days")
        rows = pd.DataFrame(T.upcoming_comparison(get_db(), days))
        if rows.empty:
            st.info("Ancora nessun pronostico per le prossime partite. J-pred e il modello arrivano col prossimo "
                    "aggiornamento automatico; i tuoi tipster li aggiungi da 'Aggiungi pronostico'.")
        else:
            for mid_, g in rows.groupby("match_id", sort=False):
                r0 = g.iloc[0]
                st.markdown(f"**{pd.Timestamp(r0.kickoff_jst):%d/%m %H:%M}** · {r0.competition_code} · "
                            f"**{r0.home_team} - {r0.away_team}**")
                show = []
                for r in g.itertuples():
                    probs = "—" if pd.isna(r.p_home) else f"{float(r.p_home):.0%} / {float(r.p_draw):.0%} / {float(r.p_away):.0%}"
                    line = "" if pd.isna(r.line) else f" {float(r.line):g}"
                    show.append({"tipster": r.tipster, "pronostico": f"{r.market} {r.selection}{line}",
                                 "1 / X / 2": probs,
                                 "risultato": "—" if pd.isna(r.score_home) else f"{int(r.score_home)}-{int(r.score_away)}",
                                 "gol attesi": "—" if pd.isna(r.xg_home) else f"{float(r.xg_home):.1f} - {float(r.xg_away):.1f}",
                                 "quota": "—" if pd.isna(r.odds) else f"{float(r.odds):.2f}", "note": r.note or ""})
                picks_1x2 = {x["pronostico"] for x in show if x["pronostico"].startswith("1X2")}
                st.dataframe(pd.DataFrame(show), hide_index=True, use_container_width=True)
                if len(picks_1x2) > 1:
                    st.caption("⚠️ Pareri diversi sull'1X2: partita da guardare con attenzione.")
    with tab_rank:
        since = st.date_input("Dal", value=None, key="tp_since")
        lb = pd.DataFrame(T.leaderboard(get_db(), since))
        if lb.empty:
            st.info("La classifica si riempie quando le partite con pronostici finiscono.")
        else:
            for c in ("% azzeccati", "ROI", "concordanza col modello"):
                lb[c] = lb[c].map(lambda v: "—" if v is None or pd.isna(v) else f"{v:.1%}")
            for c in ("Brier 1X2", "log loss 1X2"):
                lb[c] = lb[c].map(lambda v: "—" if v is None or pd.isna(v) else f"{v:.3f}")
            st.dataframe(lb, hide_index=True, use_container_width=True)
            st.caption("Brier e log loss: più bassi = probabilità più precise (contano solo per chi pubblica le "
                       "percentuali). ROI: alla quota indicata dal tipster o, per l'1X2, alla quota media dei "
                       "bookmaker prima del fischio. Con meno di 50-100 pronostici le differenze sono soprattutto fortuna.")
    with tab_add:
        tl = q("SELECT id, name FROM tipsters WHERE active AND NOT auto ORDER BY name")
        if tl.empty:
            st.info("Prima aggiungi un tipster nella scheda 'Tipster'.")
        else:
            tmap = {int(r.id): r.name for r in tl.itertuples()}
            up = q("""SELECT id, kickoff_jst, competition_code, home_team, away_team FROM v_matches
                      WHERE status IN ('scheduled','tbd') AND kickoff_utc BETWEEN now() AND now() + interval '14 days'
                      ORDER BY kickoff_utc""")
            if up.empty:
                st.info("Nessuna partita in programma nei prossimi 14 giorni.")
            else:
                mlab = {int(r.id): f"{pd.Timestamp(r.kickoff_jst):%d/%m %H:%M} · {r.competition_code} · "
                                   f"{r.home_team} - {r.away_team}" for r in up.itertuples()}
                c1, c2 = st.columns(2)
                tid = c1.selectbox("Tipster", list(tmap), format_func=tmap.get)
                mid = c2.selectbox("Partita", list(mlab), format_func=mlab.get)
                c3, c4, c5, c6 = st.columns([3, 2, 1, 1])
                markets = [m for m in B.MARKETS if m not in B.PLAYER_MARKETS and m != "Altro (esito manuale)"]
                market = c3.selectbox("Mercato", markets, format_func=lambda k: f"{B.group_of(k)} · {k}", key="tp_m")
                opts = B.MARKETS[market]
                sel = c4.selectbox("Esito", opts, key="tp_s") if opts else c4.text_input("Esito (es. 2-1)", key="tp_s")
                line = c5.number_input("Linea", value=float(B.DEFAULT_LINES.get(market, 2.5)), step=0.5,
                                       key=f"tp_l_{market}") if market in B.LINE_MARKETS else None
                odds = c6.number_input("Quota (facolt.)", min_value=0.0, value=0.0, step=0.05, key="tp_o")
                probs = None
                if market == "1X2" and st.checkbox("Ha pubblicato le percentuali 1X2 (es. voto WINNER)"):
                    p1, px, p2 = st.columns(3)
                    a_ = p1.number_input("% 1", 0.0, 100.0, 40.0)
                    b_ = px.number_input("% X", 0.0, 100.0, 30.0)
                    c_ = p2.number_input("% 2", 0.0, 100.0, 30.0)
                    tot = a_ + b_ + c_
                    probs = (a_ / tot, b_ / tot, c_ / tot) if tot > 0 else None
                note = st.text_input("Note (es. link al post)", key="tp_note")
                if st.button("Salva pronostico", type="primary"):
                    try:
                        ok = T.save_pick(get_db(), tid, mid, market, sel or None, line, probs, None, None,
                                         odds if odds > 1 else None, note or None)
                        get_db().commit()
                        st.success("Salvato.") if ok else st.error("La partita è già iniziata.")
                    except ValueError as err:
                        st.error(str(err))
    with tab_list:
        tl = q("""SELECT t.id, t.name, t.kind, t.url, t.note, t.auto, t.active,
                         count(p.id) AS pronostici FROM tipsters t LEFT JOIN tipster_picks p ON p.tipster_id = t.id
                  GROUP BY t.id ORDER BY t.auto DESC, t.name""")
        st.dataframe(tl.drop(columns=["id"]), hide_index=True, use_container_width=True)
        st.markdown("**Nuovo tipster**")
        with st.form("new_tipster"):
            c1, c2 = st.columns(2)
            name = c1.text_input("Nome (es. account X, canale YouTube, blog)")
            kind = c2.selectbox("Tipo", ["persona", "sito", "pubblico"],
                                help="'pubblico' = il voto della gente, es. le percentuali WINNER/toto")
            url = st.text_input("Link")
            note = st.text_input("Note")
            if st.form_submit_button("Aggiungi"):
                try:
                    T.add_tipster(get_db(), name, kind, url or None, note or None)
                    st.success("Aggiunto.")
                    st.rerun()
                except ValueError as err:
                    st.error(str(err))
        st.caption("In Giappone le scommesse sul calcio sono legali solo con toto e WINNER, quindi i \"tipster\" "
                   "giapponesi sono soprattutto siti di pronostici, esperti di toto予想 e il voto del pubblico WINNER.")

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
