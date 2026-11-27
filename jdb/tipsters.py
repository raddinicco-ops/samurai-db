"""Tipster giapponesi: pronostici di altri (siti, persone, il pubblico) a confronto con il nostro modello.

Fonti:
- J-pred (https://predict.ropi.jp/): sito giapponese con probabilità 1X2, risultato e gol attesi per J1/J2/J3.
  Si scarica in automatico (2 pagine per aggiornamento, con pausa tra le richieste).
- Samurai DB (modello): il nostro Dixon-Coles salvato nello stesso momento, per un confronto alla pari.
- Qualsiasi altro tipster (account X/YouTube, blog toto予想, voto del pubblico WINNER...): inserimento a mano
  dalla dashboard. Le giocate si chiudono da sole con i risultati, come il bet history.
"""
from __future__ import annotations

import datetime as dt
import html as htmlmod
import logging
import math
import re
import time
import unicodedata

from . import bets as B
from .ingest import find_by_alias, norm_name

log = logging.getLogger(__name__)

JPRED = "J-pred (predict.ropi.jp)"
MODEL = "Samurai DB (modello)"
JPRED_URLS = ["https://predict.ropi.jp/jikai?bu=1", "https://predict.ropi.jp/jikai?bu=2"]
USER_AGENT = "SamuraiDB/1.0 (uso personale; 2 richieste per aggiornamento)"

# Nomi brevi giapponesi delle squadre -> parole chiave del nome inglese (e parole da escludere)
JP_TEAMS: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "札幌": (("sapporo",), ()), "鹿島": (("kashima",), ()), "浦和": (("urawa",), ()), "柏": (("kashiwa",), ()),
    "FC東京": (("tokyo",), ("verdy", "musashino", "united")), "東京": (("tokyo",), ("verdy", "musashino", "united")),
    "東京V": (("verdy",), ()), "町田": (("machida",), ()), "川崎F": (("kawasaki",), ()), "川崎": (("kawasaki",), ()),
    "横浜FM": (("marinos",), ()), "横浜FC": (("yokohama",), ("marinos", "yscc")), "YS横浜": (("yscc",), ()),
    "湘南": (("shonan",), ()), "新潟": (("niigata",), ()), "磐田": (("iwata",), ()), "名古屋": (("nagoya",), ()),
    "京都": (("kyoto",), ()), "G大阪": (("gamba",), ()), "C大阪": (("cerezo",), ()),
    "大阪": (("osaka",), ("gamba", "cerezo")), "FC大阪": (("osaka",), ("gamba", "cerezo")),
    "神戸": (("kobe",), ()), "広島": (("hiroshima",), ()), "福岡": (("fukuoka",), ()), "鳥栖": (("tosu",), ()),
    "仙台": (("sendai",), ()), "秋田": (("akita",), ()), "山形": (("yamagata",), ()), "いわき": (("iwaki",), ()),
    "水戸": (("mito",), ()), "栃木": (("tochigi",), ("city",)), "栃木SC": (("tochigi",), ("city",)),
    "栃木C": (("tochigicity",), ()), "群馬": (("gunma", "thespa"), ()), "千葉": (("chiba", "jef"), ()),
    "甲府": (("kofu",), ()), "清水": (("shimizu",), ()), "藤枝": (("fujieda",), ()), "岡山": (("okayama",), ()),
    "山口": (("yamaguchi",), ()), "徳島": (("tokushima",), ()), "愛媛": (("ehime",), ()), "長崎": (("nagasaki",), ()),
    "熊本": (("kumamoto",), ()), "大分": (("oita",), ()), "鹿児島": (("kagoshima",), ()), "大宮": (("omiya",), ()),
    "今治": (("imabari",), ()), "八戸": (("hachinohe",), ()), "富山": (("toyama",), ()),
    "北九州": (("kitakyushu",), ()), "宮崎": (("miyazaki",), ()), "琉球": (("ryukyu",), ()), "讃岐": (("sanuki",), ()),
    "岐阜": (("gifu",), ()), "長野": (("nagano",), ()), "松本": (("matsumoto",), ()), "金沢": (("kanazawa",), ()),
    "沼津": (("numazu",), ()), "相模原": (("sagamihara",), ()), "福島": (("fukushima",), ()), "岩手": (("iwate",), ()),
    "奈良": (("nara",), ()), "鳥取": (("tottori",), ()), "高知": (("kochi",), ()), "滋賀": (("shiga", "reilac"), ()),
}


# ---------------------------------------------------------------------------
# Lettura della pagina J-pred
# ---------------------------------------------------------------------------
def html_to_text(page: str) -> str:
    page = re.sub(r"(?is)<(script|style|noscript)[^>]*>.*?</\1>", " ", page)
    page = re.sub(r"(?s)<[^>]+>", "\n", page)
    page = unicodedata.normalize("NFKC", htmlmod.unescape(page))
    lines = [re.sub(r"\s+", " ", ln).strip() for ln in page.splitlines()]
    return "\n".join(ln for ln in lines if ln)


HEADER = re.compile(r"(J\d)\s*第\s*(\d+)\s*節\s*(\d{4})年\s*(\d{1,2})月\s*(\d{1,2})日")


def parse_jpred(page: str) -> list[dict]:
    """Pronostici dalla pagina 'jikai' di J-pred (HTML o testo). Ignora i blocchi che non riesce a leggere."""
    text = page if "<" not in page else html_to_text(page)
    text = unicodedata.normalize("NFKC", text)
    heads = list(HEADER.finditer(text))
    out = []
    for i, h in enumerate(heads):
        chunk = text[h.end(): heads[i + 1].start() if i + 1 < len(heads) else len(text)]
        flat = re.sub(r"\s+", " ", chunk)
        t = re.search(r"ホーム\s*(\S+?)\s*対\s*アウェイ\s*(\S+)", flat)
        p = re.search(r"ホーム\s*(\d+(?:\.\d+)?)\s*%\s*引き分け\s*(\d+(?:\.\d+)?)\s*%\s*アウェイ\s*(\d+(?:\.\d+)?)\s*%", flat)
        if not t or not p:
            continue
        away = re.sub(r"ホーム$", "", t.group(2))
        ph, pd_, pa = (float(x) for x in p.groups())
        s = ph + pd_ + pa
        if s <= 0:
            continue
        sc = re.search(r"予想スコア\s*(\d+)\s*[-–—~]\s*(\d+)", flat)
        xg = re.search(r"期待得点\s*ホーム\s*(\d+(?:\.\d+)?)\s*アウェイ\s*(\d+(?:\.\d+)?)", flat)
        out.append({
            "league": h.group(1), "round": int(h.group(2)),
            "date": dt.date(int(h.group(3)), int(h.group(4)), int(h.group(5))),
            "home": t.group(1), "away": away,
            "p_home": ph / s, "p_draw": pd_ / s, "p_away": pa / s,
            "score_home": int(sc.group(1)) if sc else None, "score_away": int(sc.group(2)) if sc else None,
            "xg_home": float(xg.group(1)) if xg else None, "xg_away": float(xg.group(2)) if xg else None,
        })
    return out


# ---------------------------------------------------------------------------
# Collegamento ai nostri ID
# ---------------------------------------------------------------------------
def team_candidates(db, jp: str, teams: list[dict] | None = None) -> list[int]:
    jp = unicodedata.normalize("NFKC", jp or "").strip()
    tid = find_by_alias(db, "team", jp)
    if tid:
        return [tid]
    rule = JP_TEAMS.get(jp)
    if not rule:
        return []
    inc, exc = rule
    teams = teams if teams is not None else db.q("SELECT id, name FROM teams")
    out = []
    for t in teams:
        n = norm_name(t["name"])
        if any(k in n for k in inc) and not any(x in n for x in exc):
            out.append(int(t["id"]))
    return out


def find_match(db, home_ids: list[int], away_ids: list[int], date: dt.date, days: int = 1) -> int | None:
    if not home_ids or not away_ids:
        return None
    rows = db.q("""SELECT id FROM matches WHERE home_team_id = ANY(%s) AND away_team_id = ANY(%s)
                   AND (kickoff_utc AT TIME ZONE 'Asia/Tokyo')::date BETWEEN %s::date - %s AND %s::date + %s""",
                (home_ids, away_ids, date, days, date, days))
    return int(rows[0]["id"]) if len(rows) == 1 else None


def tipster_id(db, name: str) -> int | None:
    v = db.val("SELECT id FROM tipsters WHERE name=%s", (name,))
    return None if v is None else int(v)


def add_tipster(db, name: str, kind: str = "persona", url: str | None = None, note: str | None = None) -> int:
    name = (name or "").strip()
    if not name:
        raise ValueError("serve un nome")
    tid = int(db.val("""INSERT INTO tipsters(name, kind, url, note) VALUES (%s,%s,%s,%s)
                        ON CONFLICT (name) DO UPDATE SET kind=EXCLUDED.kind, url=COALESCE(EXCLUDED.url, tipsters.url),
                          note=COALESCE(EXCLUDED.note, tipsters.note) RETURNING id""", (name, kind, url, note)))
    db.commit()
    return tid


def save_pick(db, tipster: int, match_id: int, market: str = "1X2", selection: str | None = None,
              line: float | None = None, probs: tuple | None = None, score: tuple | None = None,
              xg: tuple | None = None, odds: float | None = None, note: str | None = None,
              only_before_kickoff: bool = True) -> bool:
    """Salva o aggiorna un pronostico. Dopo il calcio d'inizio non si cambia più (niente pronostici 'col senno di poi')."""
    if only_before_kickoff:
        started = db.val("SELECT kickoff_utc <= now() FROM matches WHERE id=%s", (match_id,))
        if started:
            return False
    if market == "1X2" and selection is None and probs:
        selection = "1X2"[max(range(3), key=lambda i: probs[i])]
    if selection is None:
        raise ValueError("serve un esito (o le probabilità 1X2)")
    if odds is not None and float(odds) <= 1:
        raise ValueError("la quota deve essere maggiore di 1")
    p = probs or (None, None, None)
    s = score or (None, None)
    x = xg or (None, None)
    db.exec("""INSERT INTO tipster_picks(tipster_id, match_id, market, selection, line, p_home, p_draw, p_away,
                 score_home, score_away, xg_home, xg_away, odds, note, fetched_at)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,now())
               ON CONFLICT (tipster_id, match_id, market, (COALESCE(line, -99))) DO UPDATE SET
                 selection=EXCLUDED.selection, p_home=EXCLUDED.p_home, p_draw=EXCLUDED.p_draw, p_away=EXCLUDED.p_away,
                 score_home=EXCLUDED.score_home, score_away=EXCLUDED.score_away, xg_home=EXCLUDED.xg_home,
                 xg_away=EXCLUDED.xg_away, odds=COALESCE(EXCLUDED.odds, tipster_picks.odds),
                 note=COALESCE(EXCLUDED.note, tipster_picks.note), fetched_at=now(), status='pending'""",
            (tipster, match_id, market, selection, line, *[None if v is None else round(float(v), 4) for v in p],
             *s, *x, odds, note))
    return True


# ---------------------------------------------------------------------------
# Download automatico
# ---------------------------------------------------------------------------
def fetch_jpred(db, session=None, pause: float = 3.0) -> dict:
    import requests
    sess = session or requests.Session()
    tid = tipster_id(db, JPRED)
    if tid is None:
        return {"errore": "tipster J-pred non presente (manca la migrazione 006)"}
    teams = db.q("SELECT id, name FROM teams")
    stats = {"letti": 0, "salvati": 0, "non_collegati": []}
    for i, url in enumerate(JPRED_URLS):
        if i:
            time.sleep(pause)
        r = sess.get(url, headers={"User-Agent": USER_AGENT}, timeout=30)
        r.raise_for_status()
        for p in parse_jpred(r.text):
            stats["letti"] += 1
            mid = find_match(db, team_candidates(db, p["home"], teams), team_candidates(db, p["away"], teams), p["date"])
            if mid is None:
                stats["non_collegati"].append(f"{p['home']}-{p['away']} {p['date']}")
                continue
            if save_pick(db, tid, mid, "1X2", None, None, (p["p_home"], p["p_draw"], p["p_away"]),
                         (p["score_home"], p["score_away"]), (p["xg_home"], p["xg_away"])):
                stats["salvati"] += 1
    db.commit()
    return stats


def save_model_picks(db, days: int = 8, model_name: str = "dixon_coles") -> int:
    """Il nostro pronostico 1X2 per le partite dei prossimi giorni, salvato come un tipster."""
    import numpy as np
    import pandas as pd

    from .models.data import load_matches
    from .predict import fit_model, predict_row
    tid = tipster_id(db, MODEL)
    if tid is None:
        return 0
    df = load_matches(db)
    if df.empty:
        return 0
    now = pd.Timestamp.now(tz="UTC")
    up = df[(df["kickoff_utc"] > now) & (df["kickoff_utc"] <= now + pd.Timedelta(days=days))
            & df["status"].isin(["scheduled", "tbd"])]
    if up.empty:
        return 0
    model = fit_model(df, model_name, now)
    n = 0
    for row in up.to_dict("records"):
        res = predict_row(model, df, row, now)
        mk = res.get("markets", {}).get("1X2")
        if not mk:
            continue
        m = res.get("matrix")
        score = None
        if m is not None:
            a, b = np.unravel_index(int(np.argmax(m)), m.shape)
            score = (int(a), int(b))
        lam = res.get("lambdas") or (None, None)
        if save_pick(db, tid, int(row["match_id"]), "1X2", None, None, (mk["1"], mk["X"], mk["2"]), score,
                     (None if lam[0] is None else round(lam[0], 2), None if lam[1] is None else round(lam[1], 2))):
            n += 1
    db.commit()
    return n


# ---------------------------------------------------------------------------
# Esiti e classifica
# ---------------------------------------------------------------------------
MATCH_SQL = """
SELECT vm.id, vm.status, vm.reg_home, vm.reg_away, vm.ht_home, vm.ht_away, vm.home_team_id, vm.away_team_id,
       hs.corners AS corners_home, as_.corners AS corners_away,
       h1.corners AS corners_home_1h, a1.corners AS corners_away_1h,
       h2.corners AS corners_home_2h, a2.corners AS corners_away_2h,
       hs.yellow_cards + as_.yellow_cards + COALESCE(hs.red_cards, 0) + COALESCE(as_.red_cards, 0) AS cards,
       hs.shots_on_target + as_.shots_on_target AS sot
FROM v_matches vm
LEFT JOIN team_match_stats hs ON hs.match_id = vm.id AND hs.team_id = vm.home_team_id AND hs.period = 'FT'
LEFT JOIN team_match_stats as_ ON as_.match_id = vm.id AND as_.team_id = vm.away_team_id AND as_.period = 'FT'
LEFT JOIN team_match_stats h1 ON h1.match_id = vm.id AND h1.team_id = vm.home_team_id AND h1.period = '1H'
LEFT JOIN team_match_stats a1 ON a1.match_id = vm.id AND a1.team_id = vm.away_team_id AND a1.period = '1H'
LEFT JOIN team_match_stats h2 ON h2.match_id = vm.id AND h2.team_id = vm.home_team_id AND h2.period = '2H'
LEFT JOIN team_match_stats a2 ON a2.match_id = vm.id AND a2.team_id = vm.away_team_id AND a2.period = '2H'
WHERE vm.id = ANY(%s)
"""


def settle_picks(db) -> int:
    rows = db.q("SELECT id, match_id, market, selection, line, status FROM tipster_picks WHERE status IN ('pending','manual')")
    if not rows:
        return 0
    ids = sorted({int(r["match_id"]) for r in rows})
    data = {}
    for r in db.q(MATCH_SQL, (ids,)):
        data[int(r["id"])] = {"status": r["status"], "home_team_id": r["home_team_id"],
                              "away_team_id": r["away_team_id"],
                              **{k: (None if r[k] is None else float(r[k])) for k in B.NUM_COLS}}
    facts = B.match_facts(db, rows)
    n = 0
    for r in rows:
        m = data.get(int(r["match_id"]))
        if m is None:
            continue
        m = {**m, **facts.get(int(r["match_id"]), {})}
        st = B.settle_selection(r["market"], r["selection"], r["line"], m)
        if st != r["status"]:
            db.exec("UPDATE tipster_picks SET status=%s WHERE id=%s", (st, r["id"]))
            n += 1
    db.commit()
    return n


AVG_ODDS_SQL = """
SELECT o.match_id, o.selection, avg(o.price) AS price FROM (
  SELECT DISTINCT ON (o.match_id, o.bookmaker, o.selection) o.match_id, o.bookmaker, o.selection, o.price
  FROM odds o JOIN matches m ON m.id = o.match_id
  WHERE o.market = '1X2' AND o.match_id = ANY(%s) AND (o.fetched_at <= m.kickoff_utc OR o.is_closing)
  ORDER BY o.match_id, o.bookmaker, o.selection, o.is_closing DESC, o.fetched_at DESC) o
GROUP BY o.match_id, o.selection
"""


def leaderboard(db, since: dt.date | None = None) -> list[dict]:
    """Per ogni tipster: pronostici chiusi, % azzeccati, Brier e log loss (se pubblica probabilità),
    ROI alla quota indicata o, per l'1X2, alla quota media dei bookmaker, concordanza col nostro modello."""
    rows = db.q("""SELECT t.id AS tid, t.name, t.kind, p.match_id, p.market, p.selection, p.line, p.p_home, p.p_draw,
                          p.p_away, p.odds, p.status, vm.reg_home, vm.reg_away
                   FROM tipster_picks p JOIN tipsters t ON t.id = p.tipster_id JOIN v_matches vm ON vm.id = p.match_id
                   WHERE p.status IN ('won','lost','void') AND (%s::date IS NULL OR vm.kickoff_utc >= %s::date)""",
                (since, since))
    if not rows:
        return []
    mids = sorted({int(r["match_id"]) for r in rows})
    avg = {(int(r["match_id"]), r["selection"]): float(r["price"]) for r in db.q(AVG_ODDS_SQL, (mids,))}
    model_pick = {int(r["match_id"]): r["selection"] for r in rows if r["name"] == MODEL and r["market"] == "1X2"}
    by: dict[int, dict] = {}
    for r in rows:
        d = by.setdefault(int(r["tid"]), {"tipster": r["name"], "tipo": r["kind"], "n": 0, "vinti": 0, "nulli": 0,
                                         "brier": [], "logloss": [], "roi": [], "concorda": []})
        if r["status"] == "void":
            d["nulli"] += 1
            continue
        d["n"] += 1
        won = r["status"] == "won"
        d["vinti"] += won
        if r["market"] == "1X2":
            if r["p_home"] is not None:
                p = [float(r["p_home"]), float(r["p_draw"]), float(r["p_away"])]
                res = "1X2".index(B._res(float(r["reg_home"]), float(r["reg_away"])))
                d["brier"].append(sum((p[i] - (i == res)) ** 2 for i in range(3)))
                d["logloss"].append(-math.log(max(p[res], 1e-6)))
            mp = model_pick.get(int(r["match_id"]))
            if mp is not None and r["name"] != MODEL:
                d["concorda"].append(mp == r["selection"])
        q = float(r["odds"]) if r["odds"] is not None else (
            avg.get((int(r["match_id"]), {"1": "H", "X": "D", "2": "A"}.get(r["selection"], ""))) if r["market"] == "1X2" else None)
        if q:
            d["roi"].append(q - 1 if won else -1.0)
    out = []
    for d in by.values():
        mean = lambda xs: sum(xs) / len(xs) if xs else None
        out.append({"tipster": d["tipster"], "tipo": d["tipo"], "pronostici": d["n"],
                    "azzeccati": d["vinti"], "% azzeccati": d["vinti"] / d["n"] if d["n"] else None,
                    "Brier 1X2": mean(d["brier"]), "log loss 1X2": mean(d["logloss"]),
                    "ROI": mean(d["roi"]), "giocate con quota": len(d["roi"]),
                    "concordanza col modello": mean(d["concorda"]), "nulli": d["nulli"]})
    return sorted(out, key=lambda x: (x["Brier 1X2"] is None, x["Brier 1X2"] or 0, -(x["% azzeccati"] or 0)))


def upcoming_comparison(db, days: int = 8) -> list[dict]:
    """Partite in arrivo: probabilità 1X2 e scelta di ogni tipster, per vedere dove siete d'accordo o no."""
    return db.q("""
        SELECT vm.id AS match_id, vm.kickoff_jst, vm.competition_code, vm.home_team, vm.away_team,
               t.name AS tipster, p.market, p.selection, p.line, p.p_home, p.p_draw, p.p_away,
               p.score_home, p.score_away, p.xg_home, p.xg_away, p.odds, p.note, p.fetched_at
        FROM tipster_picks p JOIN tipsters t ON t.id = p.tipster_id JOIN v_matches vm ON vm.id = p.match_id
        WHERE vm.kickoff_utc > now() AND vm.kickoff_utc <= now() + %s * interval '1 day'
        ORDER BY vm.kickoff_utc, vm.id, t.kind = 'modello' DESC, t.name""", (days,))
