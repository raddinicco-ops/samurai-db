"""Configurazione da variabili d'ambiente (mai chiavi nel codice)."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _load_dotenv() -> None:
    """Carica .env se presente (solo per uso locale; in GitHub Actions si usano i Secrets)."""
    path = Path(os.environ.get("JDB_ENV_FILE", Path(__file__).resolve().parent.parent / ".env"))
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_load_dotenv()


def _bool(name: str, default: bool) -> bool:
    v = os.environ.get(name)
    return default if v is None else v.strip().lower() in ("1", "true", "yes", "si", "sì", "on")


def _int(name: str, default: int) -> int:
    v = os.environ.get(name)
    return default if not v else int(v)


# Come riconoscere le competizioni nella fonte (nome lega in API-Football).
# Il torneo speciale 2026 ("100 Year Vision League") viene agganciato
# alla rispettiva divisione. Gli ID numerici si possono forzare con
# LEAGUE_IDS=J1:98,J2:99,EC:102 (separati da virgola, più ID per codice ammessi).
LEAGUE_NAME_PATTERNS = {
    "J1": [r"^J1 League$", r"^J1 100 Year Vision"],
    "J2": [r"^J2 League$", r"^J2.?J3 100 Year Vision", r"^J2 100 Year Vision"],
    "EC": [r"^Emperor"],
}


@dataclass
class Settings:
    database_url: str | None = field(default_factory=lambda: os.environ.get("DATABASE_URL"))
    api_key: str | None = field(default_factory=lambda: os.environ.get("API_FOOTBALL_KEY"))
    api_base: str = field(default_factory=lambda: os.environ.get(
        "API_FOOTBALL_BASE", "https://v3.football.api-sports.io"))
    # Piano gratuito: 100 richieste/giorno, reset 00:00 UTC. Ne lasciamo un margine.
    daily_budget: int = field(default_factory=lambda: _int("DAILY_REQUEST_BUDGET", 92))
    # Richieste tenute da parte per gli aggiornamenti live del giorno
    live_reserve: int = field(default_factory=lambda: _int("LIVE_RESERVE", 25))
    # Pausa minima tra due chiamate (piano free ~10 al minuto)
    min_interval_sec: float = field(default_factory=lambda: float(os.environ.get("API_MIN_INTERVAL_SEC", "6.5")))
    backfill_from_year: int = field(default_factory=lambda: _int("BACKFILL_FROM_YEAR", 2016))
    league_ids_override: str = field(default_factory=lambda: os.environ.get("LEAGUE_IDS", ""))
    odds_enabled: bool = field(default_factory=lambda: _bool("ODDS_ENABLED", True))
    injuries_enabled: bool = field(default_factory=lambda: _bool("INJURIES_ENABLED", True))
    news_enabled: bool = field(default_factory=lambda: _bool("NEWS_ENABLED", True))
    tipsters_enabled: bool = field(default_factory=lambda: _bool("TIPSTERS_ENABLED", True))
    half_stats_enabled: bool = field(default_factory=lambda: _bool("HALF_STATS_ENABLED", True))
    transfers_enabled: bool = field(default_factory=lambda: _bool("TRANSFERS_ENABLED", True))
    transfers_per_run: int = field(default_factory=lambda: _int("TRANSFERS_PER_RUN", 2))
    store_raw: bool = field(default_factory=lambda: _bool("STORE_RAW", True))
    raw_retention_days: int = field(default_factory=lambda: _int("RAW_RETENTION_DAYS", 45))
    # API-Football spesso restituisce null per i conteggi pari a zero (es. cartellini rossi)
    stats_null_as_zero: bool = field(default_factory=lambda: _bool("STATS_NULL_AS_ZERO", True))
    fixtures_refresh_hours: int = field(default_factory=lambda: _int("FIXTURES_REFRESH_HOURS", 12))
    # durata massima di un run (secondi); il workflow GitHub ha un limite di 25 minuti
    run_time_limit_sec: int = field(default_factory=lambda: _int("RUN_TIME_LIMIT_SEC", 900))

    def league_overrides(self) -> dict[str, list[int]]:
        out: dict[str, list[int]] = {}
        for part in filter(None, (p.strip() for p in self.league_ids_override.split(","))):
            code, _, lid = part.partition(":")
            out.setdefault(code.strip().upper(), []).append(int(lid))
        return out


def settings() -> Settings:
    return Settings()
