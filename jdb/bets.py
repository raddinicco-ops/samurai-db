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

MARKETS = {
    "1X2": ["1", "X", "2"],
    "Doppia chance": ["1X", "12", "X2"],
    "Over/Under": ["Over", "Under"],
    "Gol/NoGol": ["Gol", "NoGol"],
    "Risultato esatto": [],
    "1X2 primo tempo": ["1", "X", "2"],
    "Gol primo tempo": ["Over", "Under"],
    "Calci d'angolo (totale)": ["Over", "Under"],
    "Cartellini (totale)": ["Over", "Under"],
    "Tiri in porta (totale)": ["Over", "Under"],
    "Altro (esito manuale)": [],
}
LINE_MARKETS = {"Over/Under", "Gol primo tempo", "Calci d'angolo (totale)", "Cartellini (totale)", "Tiri in porta (totale)"}
VOID_STATUSES = {"postponed", "cancelled", "abandoned", "awarded", "walkover"}
FINAL = {"finished", "finished_aet", "finished_pen"}


def normalize_pick(mercato: str, esito: str) -> tuple[str, str, float | None]:
    """Converte i nomi dei mercati del Betmaker nel formato del bet history."""
    m = re.match(r"Over/Under ([\d.]+)$", mercato)
    if m:
        return "Over/Under", esito, float(m.group(1))
    m = re.match(r"(Over|Under) ([\d.]+)$", esito)
    if m and mercato in LINE_MARKETS:
        return mercato, m.group(1), float(m.group(2))
    return mercato, esito, None


def _ou(total, selection, line):
    if total is None or line is None:
        return "pending"
    if total == line:
        return "void"
    return "won" if (total > line) == (selection == "Over") else "lost"


def settle_selection(market: str, selection: str, line, m: dict) -> str:
    """m: riga partita con status, reg_home/away, ht_home/away, corners/cards/sot totali (o None)."""
    if m is None or market == "Altro (esito manuale)":
        return "manual"
    status = m.get("status")
    if status in VOID_STATUSES:
        return "void"
    if status not in FINAL:
        return "pending"
    h, a = m.get("reg_home"), m.get("reg_away")
    line = None if line is None else float(line)
    if market in ("1X2 primo tempo", "Gol primo tempo"):
        h, a = m.get("ht_home"), m.get("ht_away")
    if market in ("1X2", "Doppia chance", "Gol/NoGol", "Risultato esatto", "Over/Under", "1X2 primo tempo",
                  "Gol primo tempo") and (h is None or a is None):
        return "pending"
    res = "1" if h is not None and a is not None and h > a else "X" if h == a else "2"
    if market in ("1X2", "1X2 primo tempo"):
        return "won" if selection == res else "lost"
    if market == "Doppia chance":
        return "won" if res in selection else "lost"
    if market == "Gol/NoGol":
        return "won" if ((h > 0 and a > 0) == (selection == "Gol")) else "lost"
    if market == "Risultato esatto":
        return "won" if selection.replace(" ", "") == f"{h}-{a}" else "lost"
    if market in ("Over/Under", "Gol primo tempo"):
        return _ou(h + a, selection, line)
    key = {"Calci d'angolo (totale)": "corners", "Cartellini (totale)": "cards", "Tiri in porta (totale)": "sot"}.get(market)
    if key:
        return _ou(m.get(key), selection, line)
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
SELECT s.id, s.bet_id, s.market, s.selection, s.line, s.odds, s.status, s.manual_status, s.match_id,
       vm.status AS m_status, vm.reg_home, vm.reg_away, vm.ht_home, vm.ht_away,
       hs.corners + as_.corners AS corners,
       hs.yellow_cards + as_.yellow_cards + COALESCE(hs.red_cards, 0) + COALESCE(as_.red_cards, 0) AS cards,
       hs.shots_on_target + as_.shots_on_target AS sot
FROM bet_selections s
JOIN bets b ON b.id = s.bet_id
LEFT JOIN v_matches vm ON vm.id = s.match_id
LEFT JOIN team_match_stats hs ON hs.match_id = vm.id AND hs.team_id = vm.home_team_id AND hs.period = 'FT'
LEFT JOIN team_match_stats as_ ON as_.match_id = vm.id AND as_.team_id = vm.away_team_id AND as_.period = 'FT'
WHERE b.status = 'pending' OR b.manual_status IS NOT NULL OR s.status IN ('pending', 'manual')
"""


def settle_all(db) -> int:
    """Aggiorna l'esito di tutte le giocate aperte. Nessuna richiesta API: usa solo il database."""
    rows = db.q(SETTLE_SQL)
    by_bet: dict[int, list[dict]] = {}
    for r in rows:
        if r["manual_status"]:
            new = r["manual_status"]
        elif r["match_id"] is None:
            new = "manual"
        else:
            m = {"status": r["m_status"], **{k: (None if r[k] is None else float(r[k]))
                                             for k in ("reg_home", "reg_away", "ht_home", "ht_away", "corners", "cards", "sot")}}
            new = settle_selection(r["market"], r["selection"], r["line"], m)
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
        db.exec("""INSERT INTO bet_selections(bet_id, match_id, description, market, selection, line, odds)
                   VALUES (%s,%s,%s,%s,%s,%s,%s)""",
                (bet_id, s.get("match_id"), s.get("description"), s["market"], s["selection"], s.get("line"),
                 float(s["odds"])))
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
