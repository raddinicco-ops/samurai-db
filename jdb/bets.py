"""Bet history: registrazione giocate ed esito automatico dai risultati nel database.

Regole di esito (quelle standard dei bookmaker; in caso di dubbio puoi forzare l'esito a mano):
- si considera il risultato ai 90' (supplementari e rigori esclusi), salvo i mercati del primo tempo;
- partita rinviata/annullata/abbandonata/assegnata a tavolino -> selezione nulla (quota 1);
- linea intera con totale uguale alla linea (es. Over 2 e finisce 1-1) -> nulla (rimborso);
- mercati statistici (corner, cartellini, tiri in porta) restano in attesa finché la statistica non c'è.
"""
from __future__ import annotations

import datetime as dt
import re
from math import prod

# ---------------------------------------------------------------------------
# Mercati: nome base -> esiti. Le linee (2.5, -1, ...) stanno nel campo "line".
# ---------------------------------------------------------------------------
YN = ["Sì", "No"]
OU = ["Over", "Under"]
X12 = ["1", "X", "2"]
HALVES = ("1° tempo", "2° tempo")
MULTIGOL = ["1-2", "1-3", "1-4", "1-5", "1-6", "2-3", "2-4", "2-5", "2-6", "3-4", "3-5", "3-6", "4-5", "4-6",
            "5-6", "7+"]
MULTIGOL_SMALL = ["0-1", "1-2", "1-3", "1-4", "2-3", "2-4", "3-5"]

MARKET_GROUPS = {
    "Esito finale": {"1X2": X12, "Doppia chance": ["1X", "12", "X2"], "Handicap 1X2 casa": X12,
                     "Risultato esatto": [], "Parziale/Finale": [f"{a}/{b}" for a in X12 for b in X12]},
    "Gol": {"Over/Under": OU, "Gol/NoGol": ["Gol", "NoGol"], "Multigol": MULTIGOL,
            "Entrambe segnano almeno": YN, "Primo gol": ["Casa", "Ospite", "Nessun gol"],
            "Ultimo gol": ["Casa", "Ospite", "Nessun gol"]},
    "Squadre": {"Casa segna": YN, "Ospite segna": YN, "Over/Under casa": OU, "Over/Under ospite": OU,
                "Multigol casa": MULTIGOL_SMALL, "Multigol ospite": MULTIGOL_SMALL,
                "Casa segna in entrambi i tempi": YN, "Ospite segna in entrambi i tempi": YN},
    "Tempi": {**{f"1X2 {h}": X12 for h in HALVES}, **{f"Over/Under {h}": OU for h in HALVES},
              **{f"Gol/NoGol {h}": ["Gol", "NoGol"] for h in HALVES},
              **{f"Multigol {h}": MULTIGOL_SMALL for h in HALVES},
              **{f"Casa segna {h}": YN for h in HALVES}, **{f"Ospite segna {h}": YN for h in HALVES},
              "Gol in entrambi i tempi": YN, "Tempo con più gol": ["1° tempo", "2° tempo", "Uguale"]},
    "Corner": {"Calci d'angolo (totale)": OU, "Corner casa": OU, "Corner ospite": OU, "Corner 1° tempo": OU,
               "Corner 2° tempo": OU, "Corner 1X2": X12, "Corner in entrambi i tempi almeno": YN},
    "Cartellini e tiri": {"Cartellini (totale)": OU, "Tiri in porta (totale)": OU},
    "Marcatori": {"Marcatore": [], "Marcatore NO": [], "Doppietta": [], "Primo marcatore": [],
                  "Ultimo marcatore": []},
    "Altro": {"Altro (esito manuale)": []},
}
MARKETS = {k: v for g in MARKET_GROUPS.values() for k, v in g.items()}
PLAYER_MARKETS = set(MARKET_GROUPS["Marcatori"])
# linea scritta nel nome del mercato del pronostico (es. "Over/Under casa 1.5")
LINE_IN_NAME = {"Over/Under", "Over/Under casa", "Over/Under ospite", "Over/Under 1° tempo", "Over/Under 2° tempo",
                "Entrambe segnano almeno", "Handicap 1X2 casa", "Corner in entrambi i tempi almeno"}
# linea scritta nell'esito (es. mercato "Corner casa", esito "Over 4.5")
LINE_IN_ESITO = {"Calci d'angolo (totale)", "Cartellini (totale)", "Tiri in porta (totale)", "Corner casa",
                 "Corner ospite", "Corner 1° tempo", "Corner 2° tempo", "Gol primo tempo"}
LINE_MARKETS = LINE_IN_NAME | LINE_IN_ESITO
DEFAULT_LINES = {"Entrambe segnano almeno": 2.0, "Handicap 1X2 casa": -1.0, "Corner in entrambi i tempi almeno": 4.0,
                 "Over/Under casa": 1.5, "Over/Under ospite": 1.5, "Over/Under 1° tempo": 0.5,
                 "Over/Under 2° tempo": 1.5, "Corner casa": 4.5, "Corner ospite": 4.5, "Corner 1° tempo": 4.5,
                 "Corner 2° tempo": 4.5, "Calci d'angolo (totale)": 9.5, "Cartellini (totale)": 3.5,
                 "Tiri in porta (totale)": 7.5}
LEGACY = {"Gol primo tempo": "Over/Under 1° tempo", "1X2 primo tempo": "1X2 1° tempo"}
VOID_STATUSES = {"postponed", "cancelled", "abandoned", "awarded", "walkover"}
FINAL = {"finished", "finished_aet", "finished_pen"}


def canonical(market: str) -> str:
    return LEGACY.get(market, market)


def group_of(market: str) -> str:
    base = normalize_pick(market, "")[0]
    for g, ms in MARKET_GROUPS.items():
        if base in ms:
            return g
    return "Altro"


def normalize_pick(mercato: str, esito: str) -> tuple[str, str, float | None]:
    """Nome del mercato del pronostico -> (mercato base, esito, linea) del bet history."""
    raw, mercato = mercato, canonical(mercato)
    m = re.match(r"^(.*\S) ([+-]?\d+(?:\.\d+)?)$", mercato)
    if m and m.group(1) in LINE_IN_NAME:
        return m.group(1), esito, float(m.group(2))
    m = re.match(r"^(Over|Under) ([\d.]+)$", esito or "")
    if m and (raw in LINE_IN_ESITO or mercato in LINE_IN_ESITO):
        return mercato, m.group(1), float(m.group(2))
    return mercato, esito, None


def prediction_key(market: str, selection: str, line) -> tuple[str, str]:
    """Inverso di normalize_pick: (mercato base, esito, linea) -> (mercato del pronostico, esito)."""
    market = canonical(market)
    if line is None:
        return market, selection
    line = float(line)
    if market in LINE_IN_NAME:
        if market == "Handicap 1X2 casa":
            return f"{market} {int(line):+d}", selection
        if market in ("Entrambe segnano almeno", "Corner in entrambi i tempi almeno"):
            return f"{market} {int(line)}", selection
        return f"{market} {line}", selection
    if market in LINE_IN_ESITO:
        return market, f"{selection} {line}"
    return market, selection


def parse_range(r: str) -> tuple[int, int] | None:
    r = (r or "").replace(" ", "")
    m = re.match(r"^(\d+)\+$", r)
    if m:
        return int(m.group(1)), 99
    m = re.match(r"^(\d+)-(\d+)$", r)
    return (int(m.group(1)), int(m.group(2))) if m else None


# ---------------------------------------------------------------------------
# Quote salvate (codici della tabella odds) -> formato del bet history
# ---------------------------------------------------------------------------
_HDA = {"H": "1", "D": "X", "A": "2"}
_YN_ODDS = {"Yes": "Gol", "No": "NoGol"}
ODDS_TO_BET = {
    "1X2": ("1X2", _HDA), "DC": ("Doppia chance", None), "BTTS": ("Gol/NoGol", _YN_ODDS),
    "OU": ("Over/Under", None), "OU_1H": ("Over/Under 1° tempo", None), "OU_2H": ("Over/Under 2° tempo", None),
    "OU_HOME": ("Over/Under casa", None), "OU_AWAY": ("Over/Under ospite", None),
    "1X2_1H": ("1X2 1° tempo", _HDA), "1X2_2H": ("1X2 2° tempo", _HDA),
    "BTTS_1H": ("Gol/NoGol 1° tempo", _YN_ODDS), "BTTS_2H": ("Gol/NoGol 2° tempo", _YN_ODDS),
    "CORNERS_OU": ("Calci d'angolo (totale)", None), "CORNERS_HOME": ("Corner casa", None),
    "CORNERS_AWAY": ("Corner ospite", None), "CORNERS_1H": ("Corner 1° tempo", None),
    "CORNERS_1X2": ("Corner 1X2", _HDA), "HTFT": ("Parziale/Finale", None), "FIRST_TEAM": ("Primo gol", None),
    "LAST_TEAM": ("Ultimo gol", None), "HSH": ("Tempo con più gol", None),
}


def odds_to_bet(market: str, selection: str, line) -> tuple[str, str, float | None] | None:
    mp = ODDS_TO_BET.get(market)
    if not mp:
        return None
    base, sel_map = mp
    sel = sel_map.get(selection) if sel_map else selection
    if sel is None:
        return None
    try:
        line = None if line is None or line != line else float(line)
    except (TypeError, ValueError):
        line = None
    if base in LINE_MARKETS and line is None:
        return None
    return base, sel, line


# ---------------------------------------------------------------------------
# Esito automatico
# ---------------------------------------------------------------------------
def _ou(total, selection, line):
    if total is None or line is None:
        return "pending"
    if total == line:
        return "void"
    return "won" if (total > line) == (selection == "Over") else "lost"


def _yn(cond, selection):
    if cond is None:
        return "pending"
    return "won" if bool(cond) == (selection == "Sì") else "lost"


def _res(h, a):
    return "1" if h > a else ("X" if h == a else "2")


def _goals_90(events: list[dict]) -> list[dict]:
    """Gol dei 90' (recupero compreso), in ordine; esclusi rigori sbagliati, supplementari e lotteria."""
    out = []
    for e in events or []:
        if e.get("kind") != "goal":
            continue
        d = (e.get("detail") or "").lower()
        if "missed" in d or "shootout" in (e.get("comments") or "").lower():
            continue
        if e.get("minute") is None or int(e["minute"]) > 90:
            continue
        out.append(e)
    return sorted(out, key=lambda e: (int(e["minute"]), int(e.get("extra_minute") or 0), int(e.get("seq") or 0)))


def settle_selection(market: str, selection: str, line, m: dict | None, player_id: int | None = None) -> str:
    """m: dati della partita (vedi settle_all): status, reg_*, ht_*, corner per squadra e tempo, cartellini,
    tiri, home/away_team_id, events (gol), played (giocatori scesi in campo)."""
    market = canonical(market)
    if m is None or market == "Altro (esito manuale)":
        return "manual"
    status = m.get("status")
    if status in VOID_STATUSES:
        return "void"
    if status not in FINAL:
        return "pending"
    line = None if line is None else float(line)
    rh, ra, hh, ha = m.get("reg_home"), m.get("reg_away"), m.get("ht_home"), m.get("ht_away")
    full_ok = rh is not None and ra is not None
    half_ok = full_ok and hh is not None and ha is not None
    sh, sa = (rh - hh, ra - ha) if half_ok else (None, None)

    # --- esito, gol, squadre (risultato ai 90') ---
    if market in ("1X2", "Doppia chance", "Gol/NoGol", "Risultato esatto", "Over/Under", "Handicap 1X2 casa",
                  "Multigol", "Multigol casa", "Multigol ospite", "Over/Under casa", "Over/Under ospite",
                  "Casa segna", "Ospite segna", "Entrambe segnano almeno"):
        if not full_ok:
            return "pending"
        if market == "1X2":
            return "won" if selection == _res(rh, ra) else "lost"
        if market == "Doppia chance":
            return "won" if _res(rh, ra) in selection else "lost"
        if market == "Gol/NoGol":
            return "won" if ((rh > 0 and ra > 0) == (selection == "Gol")) else "lost"
        if market == "Risultato esatto":
            return "won" if selection.replace(" ", "") == f"{int(rh)}-{int(ra)}" else "lost"
        if market == "Over/Under":
            return _ou(rh + ra, selection, line)
        if market == "Handicap 1X2 casa":
            return "pending" if line is None else ("won" if selection == _res(rh + line, ra) else "lost")
        if market.startswith("Multigol"):
            rg = parse_range(selection)
            if rg is None:
                return "manual"
            n = {"Multigol": rh + ra, "Multigol casa": rh, "Multigol ospite": ra}[market]
            return "won" if rg[0] <= n <= rg[1] else "lost"
        if market == "Over/Under casa":
            return _ou(rh, selection, line)
        if market == "Over/Under ospite":
            return _ou(ra, selection, line)
        if market == "Casa segna":
            return _yn(rh > 0, selection)
        if market == "Ospite segna":
            return _yn(ra > 0, selection)
        if market == "Entrambe segnano almeno":
            return "pending" if line is None else _yn(rh >= line and ra >= line, selection)

    # --- tempi ---
    for i, half in enumerate(HALVES):
        if market.endswith(half) and market not in ("Corner 1° tempo", "Corner 2° tempo"):
            if not half_ok:
                return "pending"
            h, a = (hh, ha) if i == 0 else (sh, sa)
            base = market[: -len(half)].strip()
            if base == "1X2":
                return "won" if selection == _res(h, a) else "lost"
            if base == "Over/Under":
                return _ou(h + a, selection, line)
            if base == "Gol/NoGol":
                return "won" if ((h > 0 and a > 0) == (selection == "Gol")) else "lost"
            if base == "Multigol":
                rg = parse_range(selection)
                return "manual" if rg is None else ("won" if rg[0] <= h + a <= rg[1] else "lost")
            if base == "Casa segna":
                return _yn(h > 0, selection)
            if base == "Ospite segna":
                return _yn(a > 0, selection)
    if market in ("Casa segna in entrambi i tempi", "Ospite segna in entrambi i tempi", "Gol in entrambi i tempi",
                  "Tempo con più gol", "Parziale/Finale"):
        if not half_ok:
            return "pending"
        if market == "Casa segna in entrambi i tempi":
            return _yn(hh > 0 and sh > 0, selection)
        if market == "Ospite segna in entrambi i tempi":
            return _yn(ha > 0 and sa > 0, selection)
        if market == "Gol in entrambi i tempi":
            return _yn(hh + ha > 0 and sh + sa > 0, selection)
        if market == "Tempo con più gol":
            g1, g2 = hh + ha, sh + sa
            return "won" if selection == ("1° tempo" if g1 > g2 else "2° tempo" if g2 > g1 else "Uguale") else "lost"
        return "won" if selection == f"{_res(hh, ha)}/{_res(rh, ra)}" else "lost"

    # --- primo / ultimo gol (squadra) ---
    if market in ("Primo gol", "Ultimo gol"):
        if not full_ok:
            return "pending"
        if rh + ra == 0:
            return "won" if selection == "Nessun gol" else "lost"
        goals = _goals_90(m.get("events"))
        if len(goals) != rh + ra:
            return "manual"                 # eventi incompleti: meglio confermare a mano
        g = goals[0] if market == "Primo gol" else goals[-1]
        if "own" in (g.get("detail") or "").lower():
            return "manual"                 # autogol: la squadra indicata dalla fonte non è sempre univoca
        side = "Casa" if g.get("team_id") == m.get("home_team_id") else "Ospite"
        return "won" if selection == side else "lost"

    # --- corner ---
    if market in ("Calci d'angolo (totale)", "Corner casa", "Corner ospite", "Corner 1° tempo", "Corner 2° tempo",
                  "Corner 1X2", "Corner in entrambi i tempi almeno"):
        ch, ca = m.get("corners_home"), m.get("corners_away")
        c1h, c1a = m.get("corners_home_1h"), m.get("corners_away_1h")
        c2h, c2a = m.get("corners_home_2h"), m.get("corners_away_2h")
        if c2h is None and None not in (ch, c1h):
            c2h = ch - c1h
        if c2a is None and None not in (ca, c1a):
            c2a = ca - c1a
        t1 = None if None in (c1h, c1a) else c1h + c1a
        t2 = None if None in (c2h, c2a) else c2h + c2a
        if market == "Calci d'angolo (totale)":
            return _ou(None if None in (ch, ca) else ch + ca, selection, line)
        if market == "Corner casa":
            return _ou(ch, selection, line)
        if market == "Corner ospite":
            return _ou(ca, selection, line)
        if market == "Corner 1° tempo":
            return _ou(t1, selection, line)
        if market == "Corner 2° tempo":
            return _ou(t2, selection, line)
        if market == "Corner 1X2":
            return "pending" if None in (ch, ca) else ("won" if selection == _res(ch, ca) else "lost")
        if t1 is None or t2 is None or line is None:
            return "pending"
        return _yn(t1 >= line and t2 >= line, selection)

    if market == "Cartellini (totale)":
        return _ou(m.get("cards"), selection, line)
    if market == "Tiri in porta (totale)":
        return _ou(m.get("sot"), selection, line)

    # --- marcatori (autogol esclusi; giocatore non sceso in campo = nulla) ---
    if market in PLAYER_MARKETS:
        if player_id is None or not full_ok:
            return "manual" if player_id is None else "pending"
        played = m.get("played")
        if played is None:
            return "pending"
        if player_id not in played:
            return "void"
        goals = [g for g in _goals_90(m.get("events")) if "own" not in (g.get("detail") or "").lower()]
        own = sum(1 for g in _goals_90(m.get("events")) if "own" in (g.get("detail") or "").lower())
        if len(goals) + own != rh + ra:
            return "manual"
        mine = sum(1 for g in goals if g.get("player_id") == player_id)
        if market == "Marcatore":
            return "won" if mine >= 1 else "lost"
        if market == "Marcatore NO":
            return "won" if mine == 0 else "lost"
        if market == "Doppietta":
            return "won" if mine >= 2 else "lost"
        if not goals:
            return "lost"
        g = goals[0] if market == "Primo marcatore" else goals[-1]
        return "won" if g.get("player_id") == player_id else "lost"
    return "manual"


def bet_outcome(stake: float, sels: list[dict]) -> tuple[str, float | None]:
    """Stato e incasso della giocata dalle selezioni (status effettivo già risolto)."""
    st = [s["status"] for s in sels]
    if any(x == "lost" for x in st):
        return "lost", 0.0
    if any(x in ("pending", "manual") for x in st):
        return "pending", None
    if all(x == "void" for x in st):
        return "void", round(stake, 2)
    q = prod(float(s["odds"]) for s in sels if s["status"] == "won")
    return "won", round(stake * q, 2)


SETTLE_SQL = """
SELECT s.id, s.bet_id, s.market, s.selection, s.line, s.odds, s.status, s.manual_status, s.match_id, s.player_id,
       vm.status AS m_status, vm.reg_home, vm.reg_away, vm.ht_home, vm.ht_away,
       vm.home_team_id, vm.away_team_id,
       hs.corners AS corners_home, as_.corners AS corners_away,
       h1.corners AS corners_home_1h, a1.corners AS corners_away_1h,
       h2.corners AS corners_home_2h, a2.corners AS corners_away_2h,
       hs.yellow_cards + as_.yellow_cards + COALESCE(hs.red_cards, 0) + COALESCE(as_.red_cards, 0) AS cards,
       hs.shots_on_target + as_.shots_on_target AS sot
FROM bet_selections s
JOIN bets b ON b.id = s.bet_id
LEFT JOIN v_matches vm ON vm.id = s.match_id
LEFT JOIN team_match_stats hs ON hs.match_id = vm.id AND hs.team_id = vm.home_team_id AND hs.period = 'FT'
LEFT JOIN team_match_stats as_ ON as_.match_id = vm.id AND as_.team_id = vm.away_team_id AND as_.period = 'FT'
LEFT JOIN team_match_stats h1 ON h1.match_id = vm.id AND h1.team_id = vm.home_team_id AND h1.period = '1H'
LEFT JOIN team_match_stats a1 ON a1.match_id = vm.id AND a1.team_id = vm.away_team_id AND a1.period = '1H'
LEFT JOIN team_match_stats h2 ON h2.match_id = vm.id AND h2.team_id = vm.home_team_id AND h2.period = '2H'
LEFT JOIN team_match_stats a2 ON a2.match_id = vm.id AND a2.team_id = vm.away_team_id AND a2.period = '2H'
WHERE b.status = 'pending' OR b.manual_status IS NOT NULL OR s.status IN ('pending', 'manual')
"""
NUM_COLS = ("reg_home", "reg_away", "ht_home", "ht_away", "corners_home", "corners_away", "corners_home_1h",
            "corners_away_1h", "corners_home_2h", "corners_away_2h", "cards", "sot")
EVENT_MARKETS = {"Primo gol", "Ultimo gol"} | PLAYER_MARKETS


def match_facts(db, rows: list[dict]) -> dict[int, dict]:
    """Eventi gol e giocatori scesi in campo, solo per le partite che servono."""
    need = sorted({int(r["match_id"]) for r in rows if r["match_id"] is not None
                   and canonical(r["market"]) in EVENT_MARKETS})
    facts: dict[int, dict] = {mid: {"events": [], "played": None} for mid in need}
    if not need:
        return facts
    for e in db.q("""SELECT match_id, seq, team_id, player_id, minute, extra_minute, kind, detail, comments
                     FROM match_events WHERE match_id = ANY(%s) AND kind = 'goal'""", (need,)):
        facts[int(e["match_id"])]["events"].append(e)
    rows_p = db.q("""SELECT match_id, player_id FROM player_match_stats WHERE match_id = ANY(%s) AND minutes > 0
                     UNION SELECT match_id, player_id FROM lineup_players WHERE match_id = ANY(%s) AND is_starter
                     UNION SELECT match_id, related_player_id FROM match_events
                           WHERE match_id = ANY(%s) AND kind = 'subst' AND related_player_id IS NOT NULL
                     UNION SELECT match_id, player_id FROM match_events
                           WHERE match_id = ANY(%s) AND kind = 'subst' AND player_id IS NOT NULL""",
                  (need, need, need, need))
    have_lineup = {int(r["match_id"]) for r in db.q(
        "SELECT DISTINCT match_id FROM lineup_players WHERE match_id = ANY(%s)", (need,))}
    for mid in have_lineup:
        facts[mid]["played"] = set()
    for r in rows_p:
        mid = int(r["match_id"])
        if facts[mid]["played"] is None:
            facts[mid]["played"] = set()
        if r["player_id"] is not None:
            facts[mid]["played"].add(int(r["player_id"]))
    return facts


def settle_all(db) -> int:
    """Aggiorna l'esito di tutte le giocate aperte. Nessuna richiesta API: usa solo il database."""
    rows = db.q(SETTLE_SQL)
    facts = match_facts(db, rows)
    by_bet: dict[int, list[dict]] = {}
    for r in rows:
        if r["manual_status"]:
            new = r["manual_status"]
        elif r["match_id"] is None:
            new = "manual"
        else:
            m = {"status": r["m_status"], "home_team_id": r["home_team_id"], "away_team_id": r["away_team_id"],
                 **{k: (None if r[k] is None else float(r[k])) for k in NUM_COLS},
                 **facts.get(int(r["match_id"]), {})}
            new = settle_selection(r["market"], r["selection"], r["line"], m,
                                   None if r["player_id"] is None else int(r["player_id"]))
        if new != r["status"]:
            db.exec("UPDATE bet_selections SET status=%s WHERE id=%s", (new, r["id"]))
        by_bet.setdefault(int(r["bet_id"]), [])
    changed = 0
    for bet_id in by_bet:
        b = db.one("SELECT stake, status, manual_status, manual_payout FROM bets WHERE id=%s", (bet_id,))
        sels = db.q("SELECT status, odds FROM bet_selections WHERE bet_id=%s", (bet_id,))
        if b["manual_status"]:
            status, payout = b["manual_status"], (None if b["manual_payout"] is None else float(b["manual_payout"]))
            if status == "lost":
                payout = 0.0
            elif status == "void":
                payout = float(b["stake"])
        else:
            status, payout = bet_outcome(float(b["stake"]), sels)
        if status != b["status"] or b["manual_status"]:
            db.exec("""UPDATE bets SET status=%s, payout=%s,
                         settled_at=CASE WHEN %s = 'pending' THEN NULL ELSE COALESCE(settled_at, now()) END
                       WHERE id=%s""", (status, payout, status, bet_id))
            changed += 1
    db.commit()
    return changed


def add_bet(db, stake: float, selections: list[dict], bookmaker: str | None = None, placed_at=None,
            note: str | None = None, source: str = "manuale") -> int:
    if stake <= 0 or not selections:
        raise ValueError("servono una puntata positiva e almeno una selezione")
    for s in selections:
        if float(s["odds"]) <= 1:
            raise ValueError("ogni quota deve essere maggiore di 1")
    kind = "singola" if len(selections) == 1 else "multipla"
    bet_id = int(db.val("""INSERT INTO bets(placed_at, bookmaker, stake, kind, note, source)
                           VALUES (COALESCE(%s, now()), %s, %s, %s, %s, %s) RETURNING id""",
                        (placed_at, bookmaker, stake, kind, note, source)))
    for s in selections:
        db.exec("""INSERT INTO bet_selections(bet_id, match_id, description, market, selection, line, odds, player_id)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",
                (bet_id, s.get("match_id"), s.get("description"), s["market"], s["selection"], s.get("line"),
                 float(s["odds"]), s.get("player_id")))
    db.commit()
    settle_all(db)
    return bet_id


def set_manual(db, bet_id: int, status: str | None, payout: float | None = None) -> None:
    """Forza l'esito di una giocata (es. cashout) o, con status=None, torna all'esito automatico."""
    db.exec("UPDATE bets SET manual_status=%s, manual_payout=%s WHERE id=%s", (status, payout, bet_id))
    if status is None:
        db.exec("UPDATE bets SET status='pending', payout=NULL, settled_at=NULL WHERE id=%s", (bet_id,))
    db.commit()
    settle_all(db)


def set_selection_manual(db, selection_id: int, status: str | None) -> None:
    db.exec("UPDATE bet_selections SET manual_status=%s, status=COALESCE(%s, 'pending') WHERE id=%s",
            (status, status, selection_id))
    db.exec("UPDATE bets SET status='pending' WHERE id=(SELECT bet_id FROM bet_selections WHERE id=%s) "
            "AND manual_status IS NULL", (selection_id,))
    db.commit()
    settle_all(db)


def delete_bet(db, bet_id: int) -> None:
    db.exec("DELETE FROM bets WHERE id=%s", (bet_id,))
    db.commit()


def summary(rows: list[dict]) -> dict:
    """Bilancio: puntato, incassato, profitto, ROI, % vinte. Le giocate in attesa sono a parte."""
    settled = [r for r in rows if r["status"] != "pending"]
    pend = [r for r in rows if r["status"] == "pending"]
    staked = sum(float(r["stake"]) for r in settled)
    returned = sum(float(r["payout"] or 0) for r in settled)
    decided = [r for r in settled if r["status"] in ("won", "lost", "cashout")]
    return {"giocate": len(rows), "chiuse": len(settled), "in_attesa": len(pend),
            "in_gioco": sum(float(r["stake"]) for r in pend),
            "puntato": staked, "incassato": returned, "profitto": returned - staked,
            "roi": (returned - staked) / staked if staked else None,
            "vinte_perc": (sum(1 for r in decided if r["status"] == "won") / len(decided)) if decided else None}
