-- Viste di comodo. Ricreate a ogni migrazione (CREATE OR REPLACE).

-- Partite con orari JST/UTC, competizione e punteggio del 2° tempo calcolato.
-- reg_home/reg_away = punteggio ai 90' (quello su cui si regolano le scommesse).
CREATE OR REPLACE VIEW v_matches AS
SELECT m.*,
       c.code  AS competition_code,
       c.name  AS competition_name,
       c.kind  AS competition_kind,
       s.label AS season_label,
       (m.kickoff_utc AT TIME ZONE 'Asia/Tokyo') AS kickoff_jst,
       ht.name AS home_team, at.name AS away_team,
       v.name  AS venue_name, r.name AS referee_name,
       COALESCE(m.ft_home, CASE WHEN m.et_home IS NULL AND m.pen_home IS NULL THEN m.home_goals END) AS reg_home,
       COALESCE(m.ft_away, CASE WHEN m.et_away IS NULL AND m.pen_away IS NULL THEN m.away_goals END) AS reg_away,
       COALESCE(m.ft_home, CASE WHEN m.et_home IS NULL AND m.pen_home IS NULL THEN m.home_goals END) - m.ht_home AS sh_home,
       COALESCE(m.ft_away, CASE WHEN m.et_away IS NULL AND m.pen_away IS NULL THEN m.away_goals END) - m.ht_away AS sh_away,
       m.status IN ('finished','finished_aet','finished_pen') AS is_played
FROM matches m
JOIN seasons s      ON s.id = m.season_id
JOIN competitions c ON c.id = s.competition_id
JOIN teams ht       ON ht.id = m.home_team_id
JOIN teams at       ON at.id = m.away_team_id
LEFT JOIN venues v  ON v.id = m.venue_id
LEFT JOIN referees r ON r.id = m.referee_id;

-- Una riga per squadra per partita giocata, dal punto di vista della squadra.
-- I "falli subiti" sono i falli commessi dall'avversario (la fonte non li separa).
CREATE OR REPLACE VIEW v_team_matches AS
WITH base AS (
  SELECT vm.id AS match_id, vm.season_id, vm.competition_code, vm.season_label, vm.kickoff_utc,
         vm.status, vm.round_label, vm.stage,
         t.side,
         CASE WHEN t.side = 'H' THEN vm.home_team_id ELSE vm.away_team_id END AS team_id,
         CASE WHEN t.side = 'H' THEN vm.away_team_id ELSE vm.home_team_id END AS opponent_id,
         CASE WHEN t.side = 'H' THEN vm.reg_home ELSE vm.reg_away END AS gf,
         CASE WHEN t.side = 'H' THEN vm.reg_away ELSE vm.reg_home END AS ga,
         CASE WHEN t.side = 'H' THEN vm.ht_home ELSE vm.ht_away END AS ht_gf,
         CASE WHEN t.side = 'H' THEN vm.ht_away ELSE vm.ht_home END AS ht_ga,
         CASE WHEN t.side = 'H' THEN vm.sh_home ELSE vm.sh_away END AS sh_gf,
         CASE WHEN t.side = 'H' THEN vm.sh_away ELSE vm.sh_home END AS sh_ga
  FROM v_matches vm
  CROSS JOIN (VALUES ('H'), ('A')) AS t(side)
  WHERE vm.is_played AND NOT vm.awarded
)
SELECT b.*,
       CASE WHEN b.gf > b.ga THEN 'W' WHEN b.gf = b.ga THEN 'D' WHEN b.gf < b.ga THEN 'L' END AS result,
       ts.possession_pct, ts.shots_total, ts.shots_on_target, ts.shots_off_target, ts.shots_blocked,
       ts.shots_inside_box, ts.shots_outside_box, ts.corners, ts.offsides, ts.fouls AS fouls_committed,
       os.fouls AS fouls_suffered, ts.yellow_cards, ts.red_cards, ts.saves, ts.passes_total,
       ts.passes_accurate, ts.passes_pct, ts.xg,
       os.shots_total AS opp_shots_total, os.shots_on_target AS opp_shots_on_target,
       os.corners AS opp_corners, os.yellow_cards AS opp_yellow_cards, os.red_cards AS opp_red_cards,
       os.xg AS opp_xg
FROM base b
LEFT JOIN team_match_stats ts ON ts.match_id = b.match_id AND ts.team_id = b.team_id AND ts.period = 'FT'
LEFT JOIN team_match_stats os ON os.match_id = b.match_id AND os.team_id = b.opponent_id AND os.period = 'FT';

-- Classifica calcolata dai risultati (3-1-0, solo fase regolare dei campionati).
-- Per tornei con regole particolari (es. rigori dopo il pareggio) fa fede la
-- classifica ufficiale in standings_snapshots.
CREATE OR REPLACE VIEW v_standings_computed AS
SELECT tm.season_id, tm.team_id, t.name AS team,
       COUNT(*)                                   AS played,
       COUNT(*) FILTER (WHERE result = 'W')       AS won,
       COUNT(*) FILTER (WHERE result = 'D')       AS drawn,
       COUNT(*) FILTER (WHERE result = 'L')       AS lost,
       SUM(gf) AS goals_for, SUM(ga) AS goals_against, SUM(gf) - SUM(ga) AS goal_diff,
       3 * COUNT(*) FILTER (WHERE result = 'W') + COUNT(*) FILTER (WHERE result = 'D') AS points
FROM v_team_matches tm
JOIN teams t ON t.id = tm.team_id
JOIN seasons s ON s.id = tm.season_id
JOIN competitions c ON c.id = s.competition_id
WHERE c.kind = 'league'
  AND COALESCE(tm.stage, '') NOT ILIKE '%playoff%'
  AND COALESCE(tm.round_label, '') NOT ILIKE '%playoff%'
GROUP BY tm.season_id, tm.team_id, t.name;

-- Completezza dati per stagione (per sapere cosa manca)
CREATE OR REPLACE VIEW v_data_completeness AS
SELECT s.id AS season_id, c.code AS competition_code, s.label,
       COUNT(m.id)                                          AS matches,
       COUNT(m.id) FILTER (WHERE m.status IN ('finished','finished_aet','finished_pen','awarded')) AS finished,
       COUNT(m.id) FILTER (WHERE m.has_events)              AS with_events,
       COUNT(m.id) FILTER (WHERE m.has_lineups)             AS with_lineups,
       COUNT(m.id) FILTER (WHERE m.has_team_stats)          AS with_team_stats,
       COUNT(m.id) FILTER (WHERE m.has_player_stats)        AS with_player_stats
FROM seasons s
JOIN competitions c ON c.id = s.competition_id
LEFT JOIN matches m ON m.season_id = s.id
GROUP BY s.id, c.code, s.label;
