-- Mercati estesi (marcatori) e confronto con i tipster giapponesi
ALTER TABLE bet_selections ADD COLUMN IF NOT EXISTS player_id INT REFERENCES players(id);

CREATE TABLE IF NOT EXISTS tipsters (
    id          SERIAL PRIMARY KEY,
    name        TEXT NOT NULL UNIQUE,
    kind        TEXT NOT NULL DEFAULT 'persona',   -- 'sito' | 'persona' | 'pubblico' | 'modello'
    url         TEXT,
    note        TEXT,
    auto        BOOLEAN NOT NULL DEFAULT false,     -- true = pronostici scaricati in automatico
    active      BOOLEAN NOT NULL DEFAULT true,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS tipster_picks (
    id          BIGSERIAL PRIMARY KEY,
    tipster_id  INT NOT NULL REFERENCES tipsters(id) ON DELETE CASCADE,
    match_id    BIGINT NOT NULL REFERENCES matches(id) ON DELETE CASCADE,
    market      TEXT NOT NULL DEFAULT '1X2',        -- mercato base come nel bet history
    selection   TEXT,                               -- esito scelto (per 1X2 si ricava dalle probabilità se manca)
    line        NUMERIC(5,2),
    p_home      NUMERIC(5,4),                       -- probabilità 1X2, se il tipster le pubblica
    p_draw      NUMERIC(5,4),
    p_away      NUMERIC(5,4),
    score_home  SMALLINT,                           -- risultato previsto
    score_away  SMALLINT,
    xg_home     NUMERIC(4,2),
    xg_away     NUMERIC(4,2),
    odds        NUMERIC(8,3),                       -- quota indicata dal tipster o presa da te
    note        TEXT,
    status      TEXT NOT NULL DEFAULT 'pending',    -- pending | won | lost | void | manual
    fetched_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_tipster_pick
    ON tipster_picks(tipster_id, match_id, market, COALESCE(line, -99));
CREATE INDEX IF NOT EXISTS ix_tipster_picks_match ON tipster_picks(match_id);

INSERT INTO tipsters(name, kind, url, note, auto) VALUES
  ('J-pred (predict.ropi.jp)', 'sito', 'https://predict.ropi.jp/',
   'Sito giapponese di pronostici J1/J2/J3 basato su rating Elo: probabilità 1X2, risultato e gol attesi.', true),
  ('Samurai DB (modello)', 'modello', NULL,
   'Il nostro modello Dixon-Coles, salvato nello stesso momento dei tipster per un confronto alla pari.', true)
ON CONFLICT (name) DO NOTHING;
