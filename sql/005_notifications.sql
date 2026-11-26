-- Notifiche Telegram già inviate (per non mandare due volte lo stesso messaggio)
CREATE TABLE IF NOT EXISTS notifications_sent (
    kind     TEXT NOT NULL,         -- 'lineups' | 'value' | 'bet'
    ref      TEXT NOT NULL,
    sent_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (kind, ref)
);
