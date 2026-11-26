"""Notifiche Telegram tramite la Bot API ufficiale (solo richieste HTTP, nessuna libreria esterna).

Configurazione (Secrets su GitHub e/o file .env):
  TELEGRAM_BOT_TOKEN   token del bot creato con @BotFather
  TELEGRAM_CHAT_ID     la tua chat privata con il bot (notifiche personali)
  TELEGRAM_CHANNEL_ID  facoltativo: il tuo canale (es. @samuraibets); il bot deve esserne amministratore.
                        Nel canale si pubblica SOLO quando premi il pulsante nella dashboard.
"""
from __future__ import annotations

import html
import logging
import os

import requests

log = logging.getLogger(__name__)
API = "https://api.telegram.org/bot{token}/{method}"


class Telegram:
    def __init__(self, token: str | None = None, chat_id: str | None = None, channel_id: str | None = None,
                 session: requests.Session | None = None):
        self.token = token or os.environ.get("TELEGRAM_BOT_TOKEN")
        self.chat_id = chat_id or os.environ.get("TELEGRAM_CHAT_ID")
        self.channel_id = channel_id or os.environ.get("TELEGRAM_CHANNEL_ID")
        self.session = session or requests.Session()

    @property
    def enabled(self) -> bool:
        return bool(self.token and self.chat_id)

    def _call(self, method: str, data: dict, files: dict | None = None) -> dict:
        r = self.session.post(API.format(token=self.token, method=method), data=data, files=files, timeout=30)
        js = r.json()
        if not js.get("ok"):
            raise RuntimeError(f"Telegram {method}: {js.get('description')}")
        return js["result"]

    def send(self, text: str, chat_id: str | None = None) -> dict:
        return self._call("sendMessage", {"chat_id": chat_id or self.chat_id, "text": text, "parse_mode": "HTML",
                                          "disable_web_page_preview": "true"})

    def send_photo(self, png: bytes, caption: str = "", chat_id: str | None = None) -> dict:
        return self._call("sendPhoto", {"chat_id": chat_id or self.chat_id, "caption": caption, "parse_mode": "HTML"},
                          files={"photo": ("schedina.png", png, "image/png")})

    def updates(self) -> list[dict]:
        return self._call("getUpdates", {"timeout": 0})


def esc(x) -> str:
    return html.escape(str(x))


def _once(db, kind: str, ref) -> bool:
    """True se la notifica non era ancora stata inviata (e la segna come inviata)."""
    row = db.q("""INSERT INTO notifications_sent(kind, ref) VALUES (%s, %s)
                  ON CONFLICT DO NOTHING RETURNING kind""", (kind, str(ref)))
    return bool(row)


def notify_lineups(db, tg: Telegram) -> int:
    rows = db.q("""SELECT vm.id, vm.home_team, vm.away_team, vm.kickoff_jst, vm.competition_code
                   FROM v_matches vm WHERE vm.has_lineups AND vm.status IN ('scheduled','tbd')
                     AND vm.kickoff_utc BETWEEN now() AND now() + interval '100 minutes'""")
    n = 0
    for m in rows:
        if not _once(db, "lineups", m["id"]):
            continue
        lines = [f"📋 <b>Formazioni ufficiali</b> · {esc(m['competition_code'])}",
                 f"<b>{esc(m['home_team'])} - {esc(m['away_team'])}</b> · {m['kickoff_jst']:%d/%m %H:%M} JST"]
        for lu in db.q("""SELECT l.team_id, t.name, l.formation FROM lineups l JOIN teams t ON t.id=l.team_id
                          WHERE l.match_id=%s""", (m["id"],)):
            xi = db.q("""SELECT p.name FROM lineup_players lp JOIN players p ON p.id=lp.player_id
                         WHERE lp.match_id=%s AND lp.team_id=%s AND lp.is_starter ORDER BY lp.grid""",
                      (m["id"], lu["team_id"]))
            lines.append(f"\n<b>{esc(lu['name'])}</b> ({esc(lu['formation'] or 'n.d.')})\n" +
                         ", ".join(esc(x["name"]) for x in xi))
        tg.send("\n".join(lines))
        n += 1
    db.commit()
    return n


def notify_bets(db, tg: Telegram) -> int:
    rows = db.q("""SELECT id, status, stake, payout FROM bets
                   WHERE status IN ('won','lost','void','cashout') AND settled_at > now() - interval '2 days'""")
    n = 0
    for b in rows:
        if not _once(db, "bet", f"{b['id']}:{b['status']}"):
            continue
        profit = float(b["payout"] or 0) - float(b["stake"])
        icon = {"won": "✅ VINTA", "lost": "❌ PERSA", "void": "↩️ NULLA", "cashout": "💰 CASHOUT"}[b["status"]]
        sels = db.q("""SELECT COALESCE(vm.home_team || ' - ' || vm.away_team, s.description) AS partita,
                              s.market, s.selection, s.line, s.odds, s.status
                       FROM bet_selections s LEFT JOIN v_matches vm ON vm.id = s.match_id WHERE s.bet_id=%s""",
                    (b["id"],))
        body = "\n".join(f"• {esc(s['partita'])}: {esc(s['market'])} {esc(s['selection'])}"
                         f"{'' if s['line'] is None else ' ' + str(float(s['line']))} @{float(s['odds']):.2f}"
                         for s in sels)
        tg.send(f"{icon} · giocata #{b['id']}\n{body}\nPuntata {float(b['stake']):.2f} € · "
                f"risultato <b>{profit:+.2f} €</b>")
        n += 1
    db.commit()
    return n


def notify_value(db, tg: Telegram, min_ev: float = 0.05, hours: int = 36) -> int:
    """Giocate di valore per le prossime partite (modello ensemble, profilo equilibrato, solo con quote reali)."""
    try:
        from .betmaker import pick_for_match
        from .models.data import load_matches
        from .predict import predict_match
    except ImportError:           # sul worker leggero senza pandas/scipy: si salta
        return 0
    ids = [int(r["id"]) for r in db.q("""SELECT id FROM matches WHERE status IN ('scheduled','tbd')
                 AND kickoff_utc BETWEEN now() + interval '1 hour' AND now() + %s * interval '1 hour'
                 AND EXISTS (SELECT 1 FROM odds o WHERE o.match_id = matches.id)""", (hours,))]
    if not ids:
        return 0
    df = load_matches(db)
    n = 0
    for mid in ids:
        if db.val("SELECT 1 FROM notifications_sent WHERE kind='value' AND ref=%s", (str(mid),)):
            continue
        res = predict_match(db, mid, "ensemble", df=df)
        m = res["match"]
        pick = pick_for_match({**res, "label": f"{m['home_team']} - {m['away_team']}"}, "Equilibrato")
        c = pick.get("scelta")
        if not c or c.get("valore_atteso") is None or c["valore_atteso"] < min_ev:
            continue
        _once(db, "value", mid)
        tg.send(f"💡 <b>Possibile valore</b> · {esc(m['competition_code'])}\n<b>{esc(pick['partita'])}</b>\n"
                f"{esc(c['mercato'])}: <b>{esc(c['esito'])}</b> @{c['quota']:.2f}\n"
                f"Modello {c['prob']:.0%} · quota equa {c['quota_equa']:.2f} · valore atteso {c['valore_atteso']:+.1%}\n"
                f"Affidabilità {esc(res['reliability'])}. Stima statistica, non una certezza.")
        n += 1
    db.commit()
    return n
