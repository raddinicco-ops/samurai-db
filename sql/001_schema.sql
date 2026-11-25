-- =====================================================================
-- Samurai DB - database privato calcio giapponese (J1, J2, Emperor's Cup)
-- PostgreSQL >= 14
-- Regola d'oro: un dato non disponibile resta NULL. Mai valori inventati.
-- =====================================================================

CREATE TABLE IF NOT EXISTS schema_migrations (
    version     TEXT PRIMARY KEY,
    applied_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- ---------------------------------------------------------------------
-- Fonti dei dati e riconciliazione ID
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS data_sources (
    id           SMALLSERIAL PRIMARY KEY,
    code         TEXT NOT NULL UNIQUE,            -- 'api_football', 'csv_odds', 'manual'
    name         TEXT NOT NULL,
    base_url     TEXT,
    priority     SMALLINT NOT NULL DEFAULT 100,   -- più basso = più affidabile in caso di conflitto
    notes        TEXT
);

-- Ogni entità interna (squadra, giocatore, partita, ...) ha un ID stabile nostro.
-- Gli ID delle fonti esterne vengono mappati qui: è il cuore della riconciliazione.
CREATE TABLE IF NOT EXISTS external_ids (
    entity_type  TEXT NOT NULL CHECK (entity_type IN
                 ('competition','season','team','player','coach','venue','referee','match')),
    entity_id    BIGINT NOT NULL,
    source_id    SMALLINT NOT NULL REFERENCES data_sources(id),
    external_id  TEXT NOT NULL,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (source_id, entity_type, external_id)
);
CREATE INDEX IF NOT EXISTS ix_external_ids_entity ON external_ids(entity_type, entity_id);

-- Nomi alternativi (per riconciliare fonti senza ID, es. CSV di quote)
CREATE TABLE IF NOT EXISTS name_aliases (
    entity_type  TEXT NOT NULL CHECK (entity_type IN ('team','player','venue','referee','coach')),
    entity_id    BIGINT NOT NULL,
    alias_norm   TEXT NOT NULL,                   -- nome normalizzato (minuscolo, senza accenti/punteggiatura)
    alias_raw    TEXT NOT NULL,
    source_id    SMALLINT REFERENCES data_sources(id),
    PRIMARY KEY (entity_type, alias_norm, entity_id)
);
CREATE INDEX IF NOT EXISTS ix_name_aliases_lookup ON name_aliases(entity_type, alias_norm);

-- ---------------------------------------------------------------------
-- Competizioni e stagioni
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS competitions (
    id           SERIAL PRIMARY KEY,
    code         TEXT NOT NULL UNIQUE,            -- 'J1', 'J2', 'EC'
    name         TEXT NOT NULL,
    kind         TEXT NOT NULL CHECK (kind IN ('league','cup')),
    tier         SMALLINT,                        -- 1 = J1, 2 = J2, NULL per coppe
    country      TEXT NOT NULL DEFAULT 'Japan'
);

-- La J.League è passata dal calendario solare (2026 e prima) a quello
-- autunno-primavera (2026/27). Quindi una stagione NON è un intero.
CREATE TABLE IF NOT EXISTS seasons (
    id             SERIAL PRIMARY KEY,
    competition_id INT NOT NULL REFERENCES competitions(id),
    label          TEXT NOT NULL,                 -- '2024', '2026 (speciale)', '2026/27'
    source_year    INT,                           -- anno usato dalla fonte (es. season=2026 in API-Football)
    source_league_name TEXT,                      -- nome lega nella fonte (es. 'J1 100 Year Vision League')
    start_date     DATE,
    end_date       DATE,
    is_current     BOOLEAN NOT NULL DEFAULT false,
    format_notes   TEXT,                          -- es. 'torneo speciale di transizione, gironi'
    coverage       JSONB,                         -- copertura dichiarata dalla fonte (events, lineups, stats, ...)
    UNIQUE (competition_id, label)
);

-- ---------------------------------------------------------------------
-- Anagrafiche
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS venues (
    id         SERIAL PRIMARY KEY,
    name       TEXT NOT NULL,
    city       TEXT,
    capacity   INT,
    surface    TEXT,
    address    TEXT
);

CREATE TABLE IF NOT EXISTS teams (
    id           SERIAL PRIMARY KEY,
    name         TEXT NOT NULL,
    short_code   TEXT,
    founded      SMALLINT,
    logo_url     TEXT,
    venue_id     INT REFERENCES venues(id),
    is_national  BOOLEAN NOT NULL DEFAULT false,
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- In quale competizione/stagione ha giocato ogni squadra (J1, J2, coppa)
CREATE TABLE IF NOT EXISTS season_teams (
    season_id  INT NOT NULL REFERENCES seasons(id) ON DELETE CASCADE,
    team_id    INT NOT NULL REFERENCES teams(id),
    PRIMARY KEY (season_id, team_id)
);

CREATE TABLE IF NOT EXISTS players (
    id            SERIAL PRIMARY KEY,
    name          TEXT NOT NULL,
    first_name    TEXT,
    last_name     TEXT,
    birth_date    DATE,
    nationality   TEXT,
    height_cm     SMALLINT,
    weight_kg     SMALLINT,
    main_position TEXT,
    photo_url     TEXT,
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_players_name ON players(lower(name));

CREATE TABLE IF NOT EXISTS coaches (
    id           SERIAL PRIMARY KEY,
    name         TEXT NOT NULL,
    nationality  TEXT,
    birth_date   DATE,
    photo_url    TEXT
);

CREATE TABLE IF NOT EXISTS referees (
    id           SERIAL PRIMARY KEY,
    name         TEXT NOT NULL,
    nationality  TEXT
);

-- ---------------------------------------------------------------------
-- Partite
-- ---------------------------------------------------------------------
-- Stati normalizzati (indipendenti dalla fonte)
--  scheduled, tbd, live_1h, halftime, live_2h, break_et, live_et, penalties,
--  suspended, interrupted, finished, finished_aet, finished_pen,
--  postponed, cancelled, abandoned, awarded, walkover
CREATE TABLE IF NOT EXISTS matches (
    id                 BIGSERIAL PRIMARY KEY,
    season_id          INT NOT NULL REFERENCES seasons(id),
    stage              TEXT,               -- 'Regular Season', 'Playoff', 'Round of 16', ...
    round_label        TEXT,               -- testo originale del turno
    round_number       SMALLINT,           -- giornata numerica se ricavabile
    leg                SMALLINT,           -- andata/ritorno nei playoff
    kickoff_utc        TIMESTAMPTZ,        -- ora locale JST: vedi vista v_matches
    kickoff_tbc        BOOLEAN NOT NULL DEFAULT false,
    venue_id           INT REFERENCES venues(id),
    referee_id         INT REFERENCES referees(id),
    home_team_id       INT NOT NULL REFERENCES teams(id),
    away_team_id       INT NOT NULL REFERENCES teams(id),
    status             TEXT NOT NULL DEFAULT 'scheduled',
    status_source      TEXT,               -- codice originale (es. 'FT', 'PST')
    elapsed            SMALLINT,           -- minuto corrente se live
    -- Punteggi (NULL = non disponibile)
    home_goals         SMALLINT,           -- totale esclusi rigori
    away_goals         SMALLINT,
    ht_home            SMALLINT,           -- primo tempo
    ht_away            SMALLINT,
    ft_home            SMALLINT,           -- fine 90'
    ft_away            SMALLINT,
    et_home            SMALLINT,           -- gol nei soli supplementari
    et_away            SMALLINT,
    pen_home           SMALLINT,           -- rigori della lotteria finale
    pen_away           SMALLINT,
    winner_team_id     INT REFERENCES teams(id),   -- chi passa il turno / vince (anche a tavolino)
    awarded            BOOLEAN NOT NULL DEFAULT false, -- risultato assegnato a tavolino
    added_time_1h      SMALLINT,           -- recupero 1T (solo se fornito dalla fonte)
    added_time_2h      SMALLINT,           -- recupero 2T (solo se fornito dalla fonte)
    attendance         INT,
    notes              TEXT,
    -- Stato di completezza dei dettagli
    details_fetched_at TIMESTAMPTZ,
    has_events         BOOLEAN NOT NULL DEFAULT false,
    has_lineups        BOOLEAN NOT NULL DEFAULT false,
    has_team_stats     BOOLEAN NOT NULL DEFAULT false,
    has_player_stats   BOOLEAN NOT NULL DEFAULT false,
    created_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK (home_team_id <> away_team_id)
);
CREATE INDEX IF NOT EXISTS ix_matches_kickoff ON matches(kickoff_utc);
CREATE INDEX IF NOT EXISTS ix_matches_season ON matches(season_id, kickoff_utc);
CREATE INDEX IF NOT EXISTS ix_matches_home ON matches(home_team_id, kickoff_utc);
CREATE INDEX IF NOT EXISTS ix_matches_away ON matches(away_team_id, kickoff_utc);
CREATE INDEX IF NOT EXISTS ix_matches_status ON matches(status);

-- ---------------------------------------------------------------------
-- Formazioni
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS lineups (
    match_id    BIGINT NOT NULL REFERENCES matches(id) ON DELETE CASCADE,
    team_id     INT NOT NULL REFERENCES teams(id),
    formation   TEXT,                   -- '4-2-3-1' (NULL se non pubblicato)
    coach_id    INT REFERENCES coaches(id),
    source_id   SMALLINT REFERENCES data_sources(id),
    fetched_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (match_id, team_id)
);

CREATE TABLE IF NOT EXISTS lineup_players (
    match_id      BIGINT NOT NULL REFERENCES matches(id) ON DELETE CASCADE,
    team_id       INT NOT NULL REFERENCES teams(id),
    player_id     INT NOT NULL REFERENCES players(id),
    is_starter    BOOLEAN NOT NULL,
    shirt_number  SMALLINT,
    position      TEXT,                 -- 'G','D','M','F' come da fonte
    grid          TEXT,                 -- 'riga:colonna' sul campo (es. '2:3')
    is_captain    BOOLEAN,              -- NULL = informazione non disponibile
    PRIMARY KEY (match_id, player_id)
);

-- Indisponibili (infortuni/squalifiche) per partita
CREATE TABLE IF NOT EXISTS unavailable_players (
    match_id   BIGINT NOT NULL REFERENCES matches(id) ON DELETE CASCADE,
    team_id    INT NOT NULL REFERENCES teams(id),
    player_id  INT NOT NULL REFERENCES players(id),
    kind       TEXT,                    -- 'Missing Fixture', 'Questionable'
    reason     TEXT,
    PRIMARY KEY (match_id, player_id)
);

-- ---------------------------------------------------------------------
-- Eventi (gol, cartellini, sostituzioni, VAR) - le sostituzioni
-- descrivono anche le modifiche alla formazione durante la gara
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS match_events (
    id               BIGSERIAL PRIMARY KEY,
    match_id         BIGINT NOT NULL REFERENCES matches(id) ON DELETE CASCADE,
    seq              SMALLINT NOT NULL,          -- ordine nella partita
    team_id          INT REFERENCES teams(id),
    player_id        INT REFERENCES players(id), -- autore (gol/cartellino); per le sostituzioni 'player' della fonte
    related_player_id INT REFERENCES players(id),-- assist; per le sostituzioni 'assist' della fonte (l'altro giocatore del cambio)
    minute           SMALLINT,
    extra_minute     SMALLINT,
    kind             TEXT NOT NULL,              -- 'goal','card','subst','var','other'
    detail           TEXT,                       -- 'Normal Goal','Own Goal','Penalty','Missed Penalty','Yellow Card','Red Card',...
    comments         TEXT,
    UNIQUE (match_id, seq)
);
CREATE INDEX IF NOT EXISTS ix_events_player ON match_events(player_id);

-- ---------------------------------------------------------------------
-- Statistiche di squadra per partita
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS team_match_stats (
    match_id          BIGINT NOT NULL REFERENCES matches(id) ON DELETE CASCADE,
    team_id           INT NOT NULL REFERENCES teams(id),
    period            TEXT NOT NULL DEFAULT 'FT' CHECK (period IN ('FT','1H','2H')),
    possession_pct    NUMERIC(5,2),
    shots_total       SMALLINT,
    shots_on_target   SMALLINT,
    shots_off_target  SMALLINT,
    shots_blocked     SMALLINT,
    shots_inside_box  SMALLINT,
    shots_outside_box SMALLINT,
    big_chances       SMALLINT,          -- non fornito da API-Football: resta NULL
    big_chances_missed SMALLINT,
    corners           SMALLINT,
    free_kicks        SMALLINT,          -- non fornito da API-Football: resta NULL
    offsides          SMALLINT,
    fouls             SMALLINT,          -- falli commessi; i subiti = falli dell'avversario (vista)
    yellow_cards      SMALLINT,
    red_cards         SMALLINT,
    saves             SMALLINT,
    passes_total      SMALLINT,
    passes_accurate   SMALLINT,
    passes_pct        NUMERIC(5,2),
    xg                NUMERIC(5,2),
    goals_prevented   NUMERIC(5,2),
    extra             JSONB,             -- statistiche non mappate, conservate così come arrivano
    source_id         SMALLINT REFERENCES data_sources(id),
    PRIMARY KEY (match_id, team_id, period)
);

-- ---------------------------------------------------------------------
-- Statistiche individuali per partita
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS player_match_stats (
    match_id          BIGINT NOT NULL REFERENCES matches(id) ON DELETE CASCADE,
    player_id         INT NOT NULL REFERENCES players(id),
    team_id           INT NOT NULL REFERENCES teams(id),
    minutes           SMALLINT,
    shirt_number      SMALLINT,
    position          TEXT,
    rating            NUMERIC(4,2),
    is_captain        BOOLEAN,
    is_substitute     BOOLEAN,
    goals             SMALLINT,
    assists           SMALLINT,
    goals_conceded    SMALLINT,
    saves             SMALLINT,
    shots_total       SMALLINT,
    shots_on_target   SMALLINT,
    offsides          SMALLINT,
    passes_total      SMALLINT,
    passes_key        SMALLINT,
    passes_accuracy   SMALLINT,
    tackles           SMALLINT,
    blocks            SMALLINT,
    interceptions     SMALLINT,
    duels_total       SMALLINT,
    duels_won         SMALLINT,
    dribbles_attempts SMALLINT,
    dribbles_success  SMALLINT,
    dribbled_past     SMALLINT,
    fouls_drawn       SMALLINT,
    fouls_committed   SMALLINT,
    yellow_cards      SMALLINT,
    red_cards         SMALLINT,
    penalties_won     SMALLINT,
    penalties_committed SMALLINT,
    penalties_scored  SMALLINT,
    penalties_missed  SMALLINT,
    penalties_saved   SMALLINT,
    PRIMARY KEY (match_id, player_id)
);
CREATE INDEX IF NOT EXISTS ix_pms_player ON player_match_stats(player_id);

-- ---------------------------------------------------------------------
-- Classifiche ufficiali (snapshot datati). Le classifiche calcolate
-- dai risultati sono nella vista v_standings_computed.
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS standings_snapshots (
    season_id     INT NOT NULL REFERENCES seasons(id),
    snapshot_date DATE NOT NULL,
    group_name    TEXT NOT NULL DEFAULT '',
    team_id       INT NOT NULL REFERENCES teams(id),
    rank          SMALLINT,
    points        SMALLINT,
    played        SMALLINT,
    won           SMALLINT,
    drawn         SMALLINT,
    lost          SMALLINT,
    goals_for     SMALLINT,
    goals_against SMALLINT,
    form          TEXT,
    description   TEXT,          -- es. 'Promotion', 'Relegation'
    PRIMARY KEY (season_id, snapshot_date, group_name, team_id)
);

-- ---------------------------------------------------------------------
-- Trasferimenti
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS transfers (
    id            BIGSERIAL PRIMARY KEY,
    player_id     INT NOT NULL REFERENCES players(id),
    transfer_date DATE,
    from_team_id  INT REFERENCES teams(id),
    to_team_id    INT REFERENCES teams(id),
    kind          TEXT,          -- 'Loan', 'Free', 'N/A', importo testuale
    source_id     SMALLINT REFERENCES data_sources(id),
    UNIQUE (player_id, transfer_date, from_team_id, to_team_id)
);

-- ---------------------------------------------------------------------
-- Quote (solo da fonti legali: API ufficiale o CSV importati da te)
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS odds (
    id          BIGSERIAL PRIMARY KEY,
    match_id    BIGINT NOT NULL REFERENCES matches(id) ON DELETE CASCADE,
    bookmaker   TEXT NOT NULL,
    market      TEXT NOT NULL,     -- '1X2','OU','BTTS','DC','CORNERS_OU',...
    selection   TEXT NOT NULL,     -- 'H','D','A','Over','Under','Yes','No'
    line        NUMERIC(5,2),      -- 2.5 per OU; NULL per 1X2
    price       NUMERIC(8,3) NOT NULL CHECK (price > 1),
    is_closing  BOOLEAN NOT NULL DEFAULT false,
    fetched_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    source_id   SMALLINT REFERENCES data_sources(id)
);
CREATE INDEX IF NOT EXISTS ix_odds_match ON odds(match_id, market);
CREATE UNIQUE INDEX IF NOT EXISTS ux_odds_snapshot
    ON odds(match_id, bookmaker, market, selection, COALESCE(line, -1), fetched_at);

-- ---------------------------------------------------------------------
-- Pronostici salvati (per audit) e risultati di backtest
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS predictions (
    id           BIGSERIAL PRIMARY KEY,
    match_id     BIGINT NOT NULL REFERENCES matches(id) ON DELETE CASCADE,
    model        TEXT NOT NULL,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    data_cutoff  TIMESTAMPTZ NOT NULL,   -- usati solo dati precedenti a questo istante
    markets      JSONB NOT NULL,         -- probabilità per mercato
    sample_info  JSONB,                  -- partite usate, finestra, ecc.
    reliability  TEXT,                   -- 'alta' | 'media' | 'bassa'
    missing      JSONB                   -- dati mancanti
);
CREATE INDEX IF NOT EXISTS ix_predictions_match ON predictions(match_id, model);

CREATE TABLE IF NOT EXISTS backtest_runs (
    id          BIGSERIAL PRIMARY KEY,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    model       TEXT NOT NULL,
    params      JSONB NOT NULL,
    tune_seasons JSONB,
    test_seasons JSONB NOT NULL,
    metrics     JSONB NOT NULL,           -- globali, per competizione, per stagione
    n_matches   INT NOT NULL
);

-- ---------------------------------------------------------------------
-- Log aggiornamenti, quote API, payload grezzi
-- ---------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS update_log (
    id             BIGSERIAL PRIMARY KEY,
    job            TEXT NOT NULL,
    started_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at    TIMESTAMPTZ,
    status         TEXT NOT NULL DEFAULT 'running' CHECK (status IN ('running','ok','partial','error','skipped')),
    requests_used  INT NOT NULL DEFAULT 0,
    rows_written   INT NOT NULL DEFAULT 0,
    message        TEXT,
    details        JSONB
);
CREATE INDEX IF NOT EXISTS ix_update_log_started ON update_log(started_at DESC);

CREATE TABLE IF NOT EXISTS api_usage (
    usage_date   DATE NOT NULL,          -- giorno UTC (il contatore API-Football si azzera a 00:00 UTC)
    source_id    SMALLINT NOT NULL REFERENCES data_sources(id),
    requests     INT NOT NULL DEFAULT 0,
    last_remaining INT,                  -- ultimo valore 'remaining' riportato dagli header
    PRIMARY KEY (usage_date, source_id)
);

CREATE TABLE IF NOT EXISTS raw_payloads (
    id          BIGSERIAL PRIMARY KEY,
    source_id   SMALLINT NOT NULL REFERENCES data_sources(id),
    endpoint    TEXT NOT NULL,
    params      JSONB NOT NULL,
    fetched_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    payload_gz  BYTEA NOT NULL           -- JSON compresso gzip, per rielaborare senza riscaricare
);
CREATE INDEX IF NOT EXISTS ix_raw_payloads_fetched ON raw_payloads(fetched_at);

-- Coda di lavoro persistente (backfill a puntate rispettando il budget)
CREATE TABLE IF NOT EXISTS sync_state (
    key         TEXT PRIMARY KEY,
    value       JSONB NOT NULL,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

INSERT INTO data_sources (code, name, base_url, priority, notes) VALUES
  ('api_football', 'API-Football (api-sports.io)', 'https://v3.football.api-sports.io', 10, 'Fonte principale'),
  ('csv_odds',     'CSV quote importato manualmente', NULL, 50, 'Es. file storici di quote scaricati da te'),
  ('manual',       'Inserimento manuale', NULL, 5, 'Correzioni manuali: priorità massima')
ON CONFLICT (code) DO NOTHING;

INSERT INTO competitions (code, name, kind, tier) VALUES
  ('J1', 'J1 League', 'league', 1),
  ('J2', 'J2 League', 'league', 2),
  ('EC', 'Emperor''s Cup', 'cup', NULL)
ON CONFLICT (code) DO NOTHING;
