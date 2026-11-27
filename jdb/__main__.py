"""Riga di comando:  python -m jdb <comando>

  init                    crea le tabelle e scopre competizioni/stagioni (1 richiesta API)
  auto                    ciclo completo di aggiornamento (usato dal cron ogni 3 ore)
  live                    aggiorna solo le partite in corso (0 richieste se non ce ne sono)
  loop                    scheduler locale per PC/Raspberry: live ogni 10', auto ogni 2h
  status                  stato del database e dell'ultimo aggiornamento
  predict ID [--model M]  pronostico per una partita
  upcoming [--days N]     pronostici per le prossime partite
  backtest --model M --test "J1:2024,J1:2025" [--tune "J1:2023"]
  import-odds-csv FILE [--competition J1]
  alias-team "Nome nel CSV" TEAM_ID
  teams [filtro]          elenco squadre con ID
  telegram-chatid         mostra il tuo chat_id (dopo aver scritto /start al bot)
  telegram-test           invia un messaggio di prova
  unblock                 riprova le stagioni bloccate dal piano API (dopo un cambio di piano)
  tipsters                scarica subito i pronostici di J-pred e salva quelli del modello
  alias-jp "大宮" TEAM_ID  collega un nome giapponese di J-pred a una squadra (se non si collega da solo)
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
import time

from .config import settings
from .db import connect, migrate


def _seasons(db, spec: str | None) -> list[int]:
    if not spec:
        return []
    ids = []
    for part in filter(None, (p.strip() for p in spec.split(","))):
        code, _, label = part.partition(":")
        rows = db.q("""SELECT s.id FROM seasons s JOIN competitions c ON c.id=s.competition_id
                       WHERE c.code=%s AND (s.label=%s OR s.label LIKE %s)""",
                    (code.upper(), label, label + "%"))
        if not rows:
            raise SystemExit(f"stagione non trovata: {part}")
        ids += [int(r["id"]) for r in rows]
    return ids


def _fmt_pct(x):
    return f"{100 * x:5.1f}%" if isinstance(x, float) else str(x)


def print_prediction(res: dict) -> None:
    m = res["match"]
    print(f"\n{m['home_team']} - {m['away_team']}  [{m['competition_code']} {m['season_label']}, {m['round_label']}]")
    print(f"Modello: {res['model']} | affidabilità: {res['reliability']} | campione: {json.dumps(res['sample'], default=str)}")
    if res.get("attesi"):
        print("Valori attesi: " + ", ".join(f"{k} {v}" for k, v in res["attesi"].items()))
    for market, sel in res["markets"].items():
        print(f"  {market}: " + "  ".join(f"{k} {_fmt_pct(v)}" for k, v in sel.items()))
    for miss in res["missing"]:
        print(f"  [dato mancante] {miss}")
    for o in res.get("odds", [])[:8]:
        print(f"  quota {o['mercato']} {o['esito']}: modello {_fmt_pct(o['prob_modello'])} vs mercato "
              f"{_fmt_pct(o['prob_implicita'])}, quota media {o['quota_media']:.2f}, VA {o['valore_atteso_quota_media']:+.1%}")
    print("  " + res["disclaimer"])


def main(argv=None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    ap = argparse.ArgumentParser(prog="jdb")
    ap.add_argument("cmd")
    ap.add_argument("args", nargs="*")
    ap.add_argument("--model", default="dixon_coles")
    ap.add_argument("--days", type=int, default=3)
    ap.add_argument("--test")
    ap.add_argument("--tune")
    ap.add_argument("--edge", type=float, default=0.05)
    ap.add_argument("--competition")
    ap.add_argument("--save", action="store_true")
    a = ap.parse_args(argv)
    s = settings()
    db = connect(s.database_url)

    if a.cmd == "migrate":
        print("applicate:", migrate(db))
    elif a.cmd == "init":
        print("applicate:", migrate(db))
        from .sync import Sync
        Sync(db, s).discover()
        for r in db.q("SELECT c.code, s.label, s.start_date, s.end_date FROM seasons s "
                      "JOIN competitions c ON c.id=s.competition_id ORDER BY s.start_date"):
            print(r["code"], r["label"], r["start_date"], r["end_date"])
    elif a.cmd in ("auto", "live", "details", "backfill", "standings", "discover"):
        migrate(db)
        from .sync import Sync
        sy = Sync(db, s)
        {"auto": sy.auto, "live": sy.live, "discover": sy.discover,
         "details": lambda: sy.details_job(sy.live_reserve()),
         "backfill": lambda: sy.backfill_job(sy.live_reserve()),
         "standings": lambda: sy.standings_job(sy.live_reserve())}[a.cmd]()
        print(f"richieste usate in questo run: {sy.api.calls_this_run}, oggi: {sy.api.used_today()}/{s.daily_budget}")
    elif a.cmd == "loop":
        from .sync import Sync
        migrate(db)
        last_auto = 0.0
        while True:
            try:
                sy = Sync(db, s)
                if time.time() - last_auto > 2 * 3600:
                    sy.auto()           # all'avvio recupera subito ciò che è stato perso
                    last_auto = time.time()
                else:
                    sy.live()
            except Exception as e:  # lo scheduler non deve mai fermarsi
                logging.exception("errore nel ciclo: %s", e)
                try:
                    db.rollback()
                except Exception:
                    db = connect(s.database_url)
            time.sleep(600)
    elif a.cmd == "status":
        for r in db.q("SELECT * FROM v_data_completeness ORDER BY competition_code, label"):
            print(f"{r['competition_code']:3} {r['label']:14} partite {r['matches']:4} finite {r['finished']:4} "
                  f"eventi {r['with_events']:4} formazioni {r['with_lineups']:4} stat {r['with_team_stats']:4}")
        for r in db.q("SELECT job, started_at, status, requests_used, rows_written, message FROM update_log "
                      "ORDER BY started_at DESC LIMIT 10"):
            print(r["started_at"], r["job"], r["status"], r["requests_used"], r["rows_written"], r["message"] or "")
    elif a.cmd == "predict":
        from .predict import predict_match, save_prediction
        res = predict_match(db, int(a.args[0]), a.model)
        print_prediction(res)
        if a.save:
            save_prediction(db, res)
    elif a.cmd == "upcoming":
        from .models.data import load_matches
        from .predict import predict_match
        df = load_matches(db)
        rows = db.q("SELECT id FROM matches WHERE status IN ('scheduled','tbd') AND kickoff_utc BETWEEN now() "
                    "AND now() + %s * interval '1 day' ORDER BY kickoff_utc", (a.days,))
        for r in rows:
            print_prediction(predict_match(db, int(r["id"]), a.model, df=df))
    elif a.cmd == "backtest":
        from .backtest import run_backtest
        from .models.data import load_matches
        res = run_backtest(db, load_matches(db), a.model, _seasons(db, a.test), _seasons(db, a.tune), min_edge=a.edge)
        res.pop("_pred", None)
        print(json.dumps(res, indent=2, ensure_ascii=False, default=str))
    elif a.cmd == "import-odds-csv":
        from .importers import import_odds_csv
        print(json.dumps(import_odds_csv(db, a.args[0], a.competition), indent=2, ensure_ascii=False))
    elif a.cmd == "alias-team":
        from .importers import add_team_alias
        add_team_alias(db, a.args[0], int(a.args[1]))
        print("alias aggiunto")
    elif a.cmd == "telegram-chatid":
        from .telegram import Telegram
        ups = Telegram(chat_id="-").updates()
        seen = {}
        for u in ups:
            msg = u.get("message") or u.get("channel_post") or u.get("my_chat_member") or {}
            chat = msg.get("chat") or {}
            if chat:
                seen[chat["id"]] = chat.get("title") or chat.get("username") or chat.get("first_name")
        if not seen:
            print("Nessun messaggio: scrivi /start al tuo bot su Telegram e riprova.")
        for cid, name in seen.items():
            print(f"chat_id {cid}  ({name})")
    elif a.cmd == "telegram-test":
        from .telegram import Telegram
        tg = Telegram()
        if not tg.enabled:
            raise SystemExit("Imposta TELEGRAM_BOT_TOKEN e TELEGRAM_CHAT_ID nel file .env")
        tg.send("✅ Samurai Bets: le notifiche funzionano.")
        print("Messaggio inviato.")
    elif a.cmd == "unblock":
        db.exec("DELETE FROM sync_state WHERE key = 'plan_blocked'")
        db.commit()
        print("Stagioni sbloccate: al prossimo aggiornamento verranno riprovate.")
    elif a.cmd == "tipsters":
        from . import tipsters as T
        print(json.dumps(T.fetch_jpred(db), indent=2, ensure_ascii=False, default=str))
        print("modello:", T.save_model_picks(db), "pronostici salvati")
        print("chiusi:", T.settle_picks(db))
    elif a.cmd == "alias-jp":
        from .ingest import add_alias
        add_alias(db, "team", int(a.args[1]), a.args[0])
        db.commit()
        print("alias aggiunto")
    elif a.cmd == "teams":
        f = f"%{a.args[0]}%" if a.args else "%"
        for r in db.q("SELECT id, name FROM teams WHERE name ILIKE %s ORDER BY name", (f,)):
            print(r["id"], r["name"])
    else:
        print(__doc__)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
