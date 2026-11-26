-- Notizie (solo titolo, fonte, data e link: il testo resta sul sito originale)
CREATE TABLE IF NOT EXISTS news (
    id            BIGSERIAL PRIMARY KEY,
    category      TEXT NOT NULL,
    title         TEXT NOT NULL,
    url           TEXT NOT NULL UNIQUE,
    source        TEXT,
    published_at  TIMESTAMPTZ,
    fetched_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    language      TEXT,
    team_id       INT REFERENCES teams(id)
);
CREATE INDEX IF NOT EXISTS ix_news_cat ON news(category, published_at DESC);
CREATE INDEX IF NOT EXISTS ix_news_team ON news(team_id, published_at DESC);
