"""Betmaker: dalle probabilità dei modelli a una proposta di giocata per partita.

Regole trasparenti, niente magia:
- con le quote disponibili sceglie l'esito con il VALORE ATTESO più alto sopra la soglia del profilo;
- senza quote sceglie l'esito più probabile dentro la fascia di probabilità del profilo
  (per evitare esiti quasi certi che pagano pochissimo);
- salta le partite con affidabilità bassa (salvo profilo aggressivo) e lo dice.
Le probabilità della multipla assumono partite indipendenti tra loro."""
from __future__ import annotations

from math import prod

from .bets import MARKET_GROUPS, MARKETS, PLAYER_MARKETS, normalize_pick

# mercati base (come nel bet history); le linee sono comprese
SAFE_MARKETS = {"Doppia chance", "Over/Under", "Gol/NoGol", "Multigol", "Over/Under casa", "Over/Under ospite",
                "Casa segna", "Ospite segna", "Over/Under 1° tempo", "Over/Under 2° tempo", "Gol in entrambi i tempi",
                "Calci d'angolo (totale)", "Corner casa", "Corner ospite", "Corner 1° tempo", "Corner 2° tempo",
                "Cartellini (totale)", "Tiri in porta (totale)"}
ALL_MARKETS = set(MARKETS) - PLAYER_MARKETS - {"Risultato esatto", "Altro (esito manuale)"}
GROUPS = {g: set(ms) & ALL_MARKETS for g, ms in MARKET_GROUPS.items() if set(ms) & ALL_MARKETS}

PROFILES = {
    "Prudente": {"min_prob": 0.65, "max_prob": 0.92, "min_ev": 0.02, "markets": SAFE_MARKETS, "allow_low": False},
    "Equilibrato": {"min_prob": 0.55, "max_prob": 0.80, "min_ev": 0.03, "markets": ALL_MARKETS, "allow_low": False},
    "Aggressivo": {"min_prob": 0.40, "max_prob": 0.70, "min_ev": 0.05, "markets": ALL_MARKETS, "allow_low": True},
}


def candidates(markets: dict, allowed: set[str]) -> list[dict]:
    out = []
    for market, sels in markets.items():
        for sel, p in sels.items():
            if normalize_pick(market, sel)[0] not in allowed:
                continue
            if isinstance(p, (int, float)) and 0 < p < 1:
                out.append({"mercato": market, "esito": sel, "prob": float(p)})
    return out


def pick_for_match(pred: dict, profile: str = "Equilibrato", allowed_markets: set[str] | None = None) -> dict:
    cfg = PROFILES[profile]
    allowed = (cfg["markets"] & allowed_markets if allowed_markets else cfg["markets"]) & ALL_MARKETS
    base = {"partita": pred.get("label"), "affidabilita": pred.get("reliability"), "match_id": pred.get("match_id")}
    if pred.get("reliability") == "bassa" and not cfg["allow_low"]:
        return {**base, "scelta": None, "motivo": "affidabilità bassa: dati insufficienti per consigliare"}
    cands = candidates(pred.get("markets") or {}, allowed)
    if not cands:
        return {**base, "scelta": None, "motivo": "nessun mercato disponibile per questa partita"}
    odds = {(o["mercato"], o["esito"]): o for o in pred.get("odds") or []}
    for c in cands:
        o = odds.get((c["mercato"], c["esito"]))
        c["quota_equa"] = 1 / c["prob"]
        c["quota"] = o["quota_media"] if o else None
        c["valore_atteso"] = c["prob"] * c["quota"] - 1 if o else None
    with_value = [c for c in cands if c["valore_atteso"] is not None and c["valore_atteso"] >= cfg["min_ev"]
                  and c["prob"] >= cfg["min_prob"] * 0.85]
    if with_value:
        best = max(with_value, key=lambda c: (c["valore_atteso"], c["prob"]))
        motivo = (f"valore: il modello stima {best['prob']:.0%} contro una quota {best['quota']:.2f} "
                  f"(valore atteso {best['valore_atteso']:+.1%})")
    else:
        band = [c for c in cands if cfg["min_prob"] <= c["prob"] <= cfg["max_prob"]]
        if not band:
            return {**base, "scelta": None,
                    "motivo": f"nessun esito tra {cfg['min_prob']:.0%} e {cfg['max_prob']:.0%} di probabilità"}
        best = max(band, key=lambda c: c["prob"])
        motivo = f"esito più probabile nella fascia del profilo ({best['prob']:.0%})"
        if best["quota"] is not None and best["valore_atteso"] < 0:
            motivo += f"; attenzione: alla quota {best['quota']:.2f} il valore atteso è negativo"
        elif best["quota"] is None:
            motivo += "; nessuna quota disponibile, confronta tu con la quota equa"
    return {**base, "scelta": best, "motivo": motivo}


def build_slip(picks: list[dict]) -> dict:
    chosen = [p["scelta"] for p in picks if p.get("scelta")]
    if not chosen:
        return {"selezioni": 0}
    p_all = prod(c["prob"] for c in chosen)
    out = {"selezioni": len(chosen), "probabilita_multipla": p_all, "quota_equa_multipla": 1 / p_all}
    if all(c["quota"] for c in chosen):
        q = prod(c["quota"] for c in chosen)
        out.update({"quota_multipla": q, "valore_atteso_multipla": p_all * q - 1})
    return out
