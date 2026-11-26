-- Bet history personale: giocate e selezioni, con esito calcolato in automatico dai risultati
CREATE TABLE IF NOT EXISTS bets (
    id             BIGSERIAL PRIMARY KEY,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    placed_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    bookmaker      TEXT,
    stake          NUMERIC(10,2) NOT NULL CHECK (stake > 0),
    kind           TEXT NOT NULL DEFAULT 'singola',      -- 'singola' | 'multipla'
    status         TEXT NOT NULL DEFAULT 'pending',      -- pending | won | lost | void | cashout
    payout         NUMERIC(12,2),                        -- incasso totale (0 se persa)
    manual_status  TEXT,                                 -- forzatura manuale (es. cashout)
    manual_payout  NUMERIC(12,2),
    settled_at     TIMESTAMPTZ,
    note           TEXT,
    source         TEXT                                  -- 'manuale' | 'betmaker'
);
CREATE INDEX IF NOT EXISTS ix_bets_placed ON bets(placed_at DESC);

CREATE TABLE IF NOT EXISTS bet_selections (
    id             BIGSERIAL PRIMARY KEY,
    bet_id         BIGINT NOT NULL REFERENCES bets(id) ON DELETE CASCADE,
    match_id       BIGINT REFERENCES matches(id),        -- NULL = partita fuori database (esito manuale)
    description    TEXT,                                 -- testo libero (es. partita non giapponese)
    market         TEXT NOT NULL,
    selection      TEXT NOT NULL,
    line           NUMERIC(5,2),
    odds           NUMERIC(8,3) NOT NULL CHECK (odds > 1),
    status         TEXT NOT NULL DEFAULT 'pending',      -- pending | won | lost | void | manual
    manual_status  TEXT
);
CREATE INDEX IF NOT EXISTS ix_bet_sel_bet ON bet_selections(bet_id);
CREATE INDEX IF NOT EXISTS ix_bet_sel_match ON bet_selections(match_id);
