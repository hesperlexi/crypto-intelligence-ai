-- Portable schema: runs unchanged on SQLite (default, local) and PostgreSQL.
-- For TimescaleDB, additionally run timescale.sql after this file.
-- All timestamps are UTC epoch milliseconds (BIGINT). JSON payloads are stored as TEXT.

CREATE TABLE IF NOT EXISTS users (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  created_at BIGINT NOT NULL
);

CREATE TABLE IF NOT EXISTS watchlists (
  user_id TEXT NOT NULL,
  symbol TEXT NOT NULL,
  pinned INTEGER NOT NULL DEFAULT 0,
  added_at BIGINT NOT NULL,
  PRIMARY KEY (user_id, symbol)
);

CREATE TABLE IF NOT EXISTS market_data (
  exchange TEXT NOT NULL,
  symbol TEXT NOT NULL,
  timeframe TEXT NOT NULL,
  ts BIGINT NOT NULL,              -- candle OPEN time
  open DOUBLE PRECISION NOT NULL,
  high DOUBLE PRECISION NOT NULL,
  low DOUBLE PRECISION NOT NULL,
  close DOUBLE PRECISION NOT NULL,
  volume DOUBLE PRECISION NOT NULL,
  PRIMARY KEY (exchange, symbol, timeframe, ts)
);

CREATE TABLE IF NOT EXISTS model_versions (
  id TEXT PRIMARY KEY,
  symbol TEXT NOT NULL,
  timeframe TEXT NOT NULL,
  created_at BIGINT NOT NULL,
  data_start BIGINT,
  data_end BIGINT,
  n_samples INTEGER,
  n_oos INTEGER,
  edge_confirmed INTEGER NOT NULL DEFAULT 0,
  active INTEGER NOT NULL DEFAULT 1,
  path TEXT,
  summary TEXT                      -- JSON: weights, folds, edge test, notes
);
CREATE INDEX IF NOT EXISTS ix_model_versions_sym ON model_versions (symbol, timeframe, active);

CREATE TABLE IF NOT EXISTS model_metrics (
  model_version_id TEXT NOT NULL,
  model TEXT NOT NULL,
  metric TEXT NOT NULL,
  value DOUBLE PRECISION,
  PRIMARY KEY (model_version_id, model, metric)
);

CREATE TABLE IF NOT EXISTS predictions (
  id TEXT PRIMARY KEY,
  created_at BIGINT NOT NULL,
  symbol TEXT NOT NULL,
  timeframe TEXT NOT NULL,
  bar_ts BIGINT NOT NULL,           -- open time of the last CLOSED candle the prediction used
  target_ts BIGINT NOT NULL,        -- time at which the outcome becomes known
  model_version_id TEXT NOT NULL,
  price DOUBLE PRECISION NOT NULL,
  p_down DOUBLE PRECISION NOT NULL,
  p_neutral DOUBLE PRECISION NOT NULL,
  p_up DOUBLE PRECISION NOT NULL,
  predicted_class INTEGER NOT NULL,
  neutral_band DOUBLE PRECISION NOT NULL,
  expected_return DOUBLE PRECISION,
  confidence DOUBLE PRECISION,
  detail TEXT,                      -- JSON: per-model probabilities, intervals
  UNIQUE (symbol, timeframe, bar_ts, model_version_id)
);
CREATE INDEX IF NOT EXISTS ix_predictions_sym ON predictions (symbol, timeframe, bar_ts);

CREATE TABLE IF NOT EXISTS prediction_outcomes (
  prediction_id TEXT PRIMARY KEY,
  resolved_at BIGINT NOT NULL,
  actual_return DOUBLE PRECISION NOT NULL,
  actual_class INTEGER NOT NULL,
  correct INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS signals (
  id TEXT PRIMARY KEY,
  created_at BIGINT NOT NULL,
  symbol TEXT NOT NULL,
  timeframe TEXT NOT NULL,
  bar_ts BIGINT NOT NULL,
  signal TEXT NOT NULL,
  decision TEXT NOT NULL,
  score DOUBLE PRECISION,
  confidence DOUBLE PRECISION,
  regime TEXT,
  price DOUBLE PRECISION NOT NULL,
  side INTEGER NOT NULL DEFAULT 0,  -- +1 long setup, -1 short setup, 0 none
  entry DOUBLE PRECISION,
  stop DOUBLE PRECISION,
  tp1 DOUBLE PRECISION,
  tp2 DOUBLE PRECISION,
  tp3 DOUBLE PRECISION,
  rr DOUBLE PRECISION,
  status TEXT NOT NULL DEFAULT 'OPEN',   -- OPEN | STOPPED | TP1 | TP2 | TP3 | EXPIRED | INFO
  tp1_hit INTEGER NOT NULL DEFAULT 0,
  tp2_hit INTEGER NOT NULL DEFAULT 0,
  tp3_hit INTEGER NOT NULL DEFAULT 0,
  stop_hit INTEGER NOT NULL DEFAULT 0,
  closed_at BIGINT,
  return_pct DOUBLE PRECISION,
  model_version_id TEXT,
  payload TEXT,
  UNIQUE (symbol, timeframe, bar_ts)
);
CREATE INDEX IF NOT EXISTS ix_signals_created ON signals (created_at);

CREATE TABLE IF NOT EXISTS paper_accounts (
  id TEXT PRIMARY KEY,
  user_id TEXT NOT NULL,
  starting_balance DOUBLE PRECISION NOT NULL,
  cash DOUBLE PRECISION NOT NULL,
  created_at BIGINT NOT NULL,
  benchmark_symbol TEXT,
  benchmark_price DOUBLE PRECISION
);

CREATE TABLE IF NOT EXISTS paper_positions (
  account_id TEXT NOT NULL,
  symbol TEXT NOT NULL,
  qty DOUBLE PRECISION NOT NULL,
  avg_price DOUBLE PRECISION NOT NULL,
  PRIMARY KEY (account_id, symbol)
);

CREATE TABLE IF NOT EXISTS trades (
  id TEXT PRIMARY KEY,
  account_id TEXT NOT NULL,
  created_at BIGINT NOT NULL,
  mode TEXT NOT NULL DEFAULT 'PAPER',   -- this application never places real orders
  symbol TEXT NOT NULL,
  side TEXT NOT NULL,
  qty DOUBLE PRECISION NOT NULL,
  price DOUBLE PRECISION NOT NULL,      -- fill price incl. slippage
  mark_price DOUBLE PRECISION NOT NULL, -- market price at the time of the order
  fee DOUBLE PRECISION NOT NULL,
  slippage_cost DOUBLE PRECISION NOT NULL,
  realized_pnl DOUBLE PRECISION NOT NULL DEFAULT 0,
  note TEXT
);
CREATE INDEX IF NOT EXISTS ix_trades_account ON trades (account_id, created_at);

CREATE TABLE IF NOT EXISTS backtests (
  id TEXT PRIMARY KEY,
  created_at BIGINT NOT NULL,
  status TEXT NOT NULL,
  params TEXT NOT NULL,
  result TEXT
);

CREATE TABLE IF NOT EXISTS alerts (
  id TEXT PRIMARY KEY,
  user_id TEXT NOT NULL,
  type TEXT NOT NULL,
  symbol TEXT NOT NULL,
  timeframe TEXT NOT NULL DEFAULT '4h',
  params TEXT,
  cooldown_s INTEGER NOT NULL DEFAULT 3600,
  enabled INTEGER NOT NULL DEFAULT 1,
  last_state TEXT,
  last_fired_at BIGINT,
  created_at BIGINT NOT NULL
);

CREATE TABLE IF NOT EXISTS alert_events (
  id TEXT PRIMARY KEY,
  alert_id TEXT NOT NULL,
  created_at BIGINT NOT NULL,
  symbol TEXT NOT NULL,
  type TEXT NOT NULL,
  message TEXT NOT NULL,
  is_read INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS ix_alert_events_created ON alert_events (created_at);

CREATE TABLE IF NOT EXISTS system_health (
  id TEXT PRIMARY KEY,
  ts BIGINT NOT NULL,
  component TEXT NOT NULL,
  status TEXT NOT NULL,
  detail TEXT
);
CREATE INDEX IF NOT EXISTS ix_system_health_ts ON system_health (ts);

CREATE TABLE IF NOT EXISTS app_settings (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);

-- ---- batch-engine (Firebase deployment) tables ---------------------------------------------------
CREATE TABLE IF NOT EXISTS published (
  doc_id TEXT PRIMARY KEY,
  hash TEXT NOT NULL,
  ts BIGINT NOT NULL,
  core TEXT
);

CREATE TABLE IF NOT EXISTS engine_runs (
  id TEXT PRIMARY KEY,
  kind TEXT NOT NULL,
  started_at BIGINT NOT NULL,
  finished_at BIGINT,
  status TEXT NOT NULL,
  detail TEXT
);

CREATE TABLE IF NOT EXISTS bots (
  id TEXT PRIMARY KEY,
  config TEXT NOT NULL,
  state TEXT NOT NULL,
  reset_token TEXT,
  created_at BIGINT NOT NULL
);

CREATE TABLE IF NOT EXISTS bot_trades (
  id TEXT PRIMARY KEY,
  bot_id TEXT NOT NULL,
  symbol TEXT NOT NULL,
  side INTEGER NOT NULL,
  opened_at BIGINT NOT NULL,
  closed_at BIGINT NOT NULL,
  entry DOUBLE PRECISION NOT NULL,
  exit DOUBLE PRECISION NOT NULL,
  qty DOUBLE PRECISION NOT NULL,
  pnl DOUBLE PRECISION NOT NULL,
  fees DOUBLE PRECISION NOT NULL,
  return_pct DOUBLE PRECISION NOT NULL,
  r_multiple DOUBLE PRECISION,
  exit_reason TEXT NOT NULL,
  correct INTEGER,
  info TEXT
);
CREATE INDEX IF NOT EXISTS ix_bot_trades_bot ON bot_trades (bot_id, closed_at);

CREATE TABLE IF NOT EXISTS bot_equity (
  bot_id TEXT NOT NULL,
  ts BIGINT NOT NULL,
  equity DOUBLE PRECISION NOT NULL,
  benchmark DOUBLE PRECISION,
  PRIMARY KEY (bot_id, ts)
);

-- economic calendar (US data releases etc.), kept so past events stay known to replays
CREATE TABLE IF NOT EXISTS econ_events (
  id TEXT PRIMARY KEY,
  ts BIGINT NOT NULL,
  country TEXT NOT NULL,
  title TEXT NOT NULL,
  impact TEXT NOT NULL,
  forecast TEXT,
  previous TEXT,
  actual TEXT,
  notified_at BIGINT,
  updated_at BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_econ_events_ts ON econ_events (ts);

-- futures-market history used as model features: funding rate events and the hourly premium index
CREATE TABLE IF NOT EXISTS derivs (
  symbol TEXT NOT NULL,
  kind TEXT NOT NULL,              -- 'funding' (event time) | 'premium_1h' (bar open time)
  ts BIGINT NOT NULL,
  value DOUBLE PRECISION NOT NULL,
  PRIMARY KEY (symbol, kind, ts)
);

-- v2.2 safety switch: trades a paused coin/timeframe would have taken (tracked like signals, never shown as signals)
CREATE TABLE IF NOT EXISTS shadow_signals (
  id TEXT PRIMARY KEY,
  created_at BIGINT NOT NULL,
  symbol TEXT NOT NULL,
  timeframe TEXT NOT NULL,
  bar_ts BIGINT NOT NULL,
  signal TEXT NOT NULL,
  decision TEXT NOT NULL,
  score DOUBLE PRECISION,
  confidence DOUBLE PRECISION,
  regime TEXT,
  price DOUBLE PRECISION NOT NULL,
  side INTEGER NOT NULL DEFAULT 0,
  entry DOUBLE PRECISION,
  stop DOUBLE PRECISION,
  tp1 DOUBLE PRECISION,
  tp2 DOUBLE PRECISION,
  tp3 DOUBLE PRECISION,
  rr DOUBLE PRECISION,
  status TEXT NOT NULL DEFAULT 'OPEN',
  tp1_hit INTEGER NOT NULL DEFAULT 0,
  tp2_hit INTEGER NOT NULL DEFAULT 0,
  tp3_hit INTEGER NOT NULL DEFAULT 0,
  stop_hit INTEGER NOT NULL DEFAULT 0,
  closed_at BIGINT,
  return_pct DOUBLE PRECISION,
  model_version_id TEXT,
  payload TEXT,
  UNIQUE (symbol, timeframe, bar_ts)
);

-- Scalping log (admin, Nov 2026): every live 15m grade-A demo call (analysis `demo`), logged when issued and followed
-- with the record's exit engine (tracking.evaluate_signal). Separate from `signals` / `shadow_signals`: it never feeds
-- the public record, the safety switch, achievements, reports, Telegram, proofs, training or the bots.
CREATE TABLE IF NOT EXISTS scalp_signals (
  id TEXT PRIMARY KEY,
  created_at BIGINT NOT NULL,
  symbol TEXT NOT NULL,
  timeframe TEXT NOT NULL,
  bar_ts BIGINT NOT NULL,
  signal TEXT NOT NULL,
  decision TEXT NOT NULL,
  score DOUBLE PRECISION,
  confidence DOUBLE PRECISION,
  regime TEXT,
  price DOUBLE PRECISION NOT NULL,
  side INTEGER NOT NULL DEFAULT 0,
  entry DOUBLE PRECISION,
  stop DOUBLE PRECISION,
  tp1 DOUBLE PRECISION,
  tp2 DOUBLE PRECISION,
  tp3 DOUBLE PRECISION,
  rr DOUBLE PRECISION,
  status TEXT NOT NULL DEFAULT 'OPEN',
  tp1_hit INTEGER NOT NULL DEFAULT 0,
  tp2_hit INTEGER NOT NULL DEFAULT 0,
  tp3_hit INTEGER NOT NULL DEFAULT 0,
  stop_hit INTEGER NOT NULL DEFAULT 0,
  closed_at BIGINT,
  return_pct DOUBLE PRECISION,
  model_version_id TEXT,
  payload TEXT,
  fill_status TEXT,
  filled_at BIGINT,
  peak_r DOUBLE PRECISION,
  peak_pct DOUBLE PRECISION,
  exit_reason TEXT,
  managed INTEGER,
  atr DOUBLE PRECISION,
  app_version TEXT,
  engine_version TEXT,
  UNIQUE (symbol, timeframe, bar_ts)
);

-- v2.5 (audit v1): every trade-management decision (logged / skipped / cooldown / re-entry cap / stale / fill /
-- not filled / each exit), with the inputs it was made on
CREATE TABLE IF NOT EXISTS decisions (
  id TEXT PRIMARY KEY,
  ts BIGINT NOT NULL,
  symbol TEXT,
  timeframe TEXT,
  signal_id TEXT,
  rule TEXT NOT NULL,
  inputs TEXT,
  ai_rationale TEXT,
  engine_version TEXT,
  app_version TEXT
);
CREATE INDEX IF NOT EXISTS ix_decisions_ts ON decisions (ts);
CREATE INDEX IF NOT EXISTS ix_decisions_pair ON decisions (symbol, timeframe, ts);

-- v2.6: hourly Gemini market-sentiment scores of the recent crypto headlines (collection only; not used by any decision
-- until ml/sentiment_gate.py has >= 60 days of history to test it). ts = hour bucket; known_at = when it was scored.
CREATE TABLE IF NOT EXISTS news_sentiment (
  ts BIGINT NOT NULL,
  grp TEXT NOT NULL,                -- 'market', 'BTC', 'ETH', 'alts'
  score DOUBLE PRECISION NOT NULL,  -- [-1, 1]
  n_headlines INTEGER NOT NULL,
  newest_headline_ts BIGINT,
  known_at BIGINT NOT NULL,
  source TEXT,                      -- 'headlines' or 'calendar' (no headlines reachable: calendar context only)
  model TEXT,
  PRIMARY KEY (ts, grp)
);

-- v2.7: the admin moved the stop-loss or take-profit 1 of an open call (public, forward-only: the record follows the
-- original level before `at` and the new one from the first 15m candle opening at/after `at`). Never deleted.
CREATE TABLE IF NOT EXISTS signal_adjustments (
  id TEXT PRIMARY KEY,
  signal_id TEXT NOT NULL,
  at BIGINT NOT NULL,
  field TEXT NOT NULL,              -- 'stop' or 'tp1'
  old DOUBLE PRECISION NOT NULL,
  new DOUBLE PRECISION NOT NULL,
  note TEXT NOT NULL,
  by TEXT,
  price_at_change DOUBLE PRECISION
);
CREATE INDEX IF NOT EXISTS ix_signal_adjustments_signal ON signal_adjustments (signal_id, at);

-- v2.9 sealed-signal proof: a SHA-256 fingerprint of each published call (with a secret salt) posted to the public
-- Telegram channel at publication; the full text is revealed when the call closes, so anyone can check it was not
-- changed or added afterwards (services/proof.py)
CREATE TABLE IF NOT EXISTS signal_proofs (
  signal_id TEXT PRIMARY KEY,
  created_at BIGINT NOT NULL,
  text TEXT NOT NULL,
  hash TEXT NOT NULL,
  sealed_post_at BIGINT,
  revealed_post_at BIGINT
);

-- Road to Rich (admin, 2 Nov 2026, services/hesper.py): Hesper, an all-in demo bot (virtual money). Each run starts at
-- $100 and ends at $1,000 (SUCCESS) or by liquidation / a balance too small to trade (FAIL). Rows are never deleted;
-- a finished run is never changed again.
CREATE TABLE IF NOT EXISTS hesper_runs (
  run INTEGER PRIMARY KEY,
  started_at BIGINT NOT NULL,
  ended_at BIGINT,
  result TEXT NOT NULL DEFAULT 'RUNNING',   -- RUNNING | SUCCESS (old goal end) | FAIL | STOPPED (v2.22, by the admin)
  reason TEXT,                              -- goal | liquidated | busted | stopped
  start_balance DOUBLE PRECISION NOT NULL,
  end_balance DOUBLE PRECISION,
  peak DOUBLE PRECISION NOT NULL,
  trades INTEGER NOT NULL DEFAULT 0,
  wins INTEGER NOT NULL DEFAULT 0,
  best_trade TEXT
);
CREATE TABLE IF NOT EXISTS hesper_trades (
  id TEXT PRIMARY KEY,
  run INTEGER NOT NULL,
  signal_id TEXT,
  symbol TEXT NOT NULL,
  timeframe TEXT NOT NULL,
  side INTEGER NOT NULL,
  leverage DOUBLE PRECISION NOT NULL,
  opened_at BIGINT NOT NULL,
  closed_at BIGINT NOT NULL,
  entry DOUBLE PRECISION NOT NULL,
  exit DOUBLE PRECISION NOT NULL,
  qty DOUBLE PRECISION NOT NULL,
  margin DOUBLE PRECISION NOT NULL,
  pnl DOUBLE PRECISION NOT NULL,
  fees DOUBLE PRECISION NOT NULL,
  funding DOUBLE PRECISION NOT NULL,
  roi_pct DOUBLE PRECISION,
  exit_reason TEXT NOT NULL,
  tp_hit INTEGER NOT NULL DEFAULT 0,
  balance_before DOUBLE PRECISION NOT NULL,
  balance_after DOUBLE PRECISION NOT NULL,
  info TEXT
);
CREATE INDEX IF NOT EXISTS ix_hesper_trades_run ON hesper_trades (run, closed_at);

-- v2.63 Last Stand (admin, 21 Nov 2026, services/hesper.LastStand): a second all-in run inside the Hesper Challenge,
-- any starting amount, admin close all / 50%, runs until liquidated. Same columns as the Hesper tables.
CREATE TABLE IF NOT EXISTS laststand_runs (
  run INTEGER PRIMARY KEY,
  started_at BIGINT NOT NULL,
  ended_at BIGINT,
  result TEXT NOT NULL DEFAULT 'RUNNING',   -- RUNNING | SUCCESS (old goal end) | FAIL | STOPPED (v2.22, by the admin)
  reason TEXT,                              -- goal | liquidated | busted | stopped
  start_balance DOUBLE PRECISION NOT NULL,
  end_balance DOUBLE PRECISION,
  peak DOUBLE PRECISION NOT NULL,
  trades INTEGER NOT NULL DEFAULT 0,
  wins INTEGER NOT NULL DEFAULT 0,
  best_trade TEXT,
  goal_reached_at BIGINT
);
CREATE TABLE IF NOT EXISTS laststand_trades (
  id TEXT PRIMARY KEY,
  run INTEGER NOT NULL,
  signal_id TEXT,
  symbol TEXT NOT NULL,
  timeframe TEXT NOT NULL,
  side INTEGER NOT NULL,
  leverage DOUBLE PRECISION NOT NULL,
  opened_at BIGINT NOT NULL,
  closed_at BIGINT NOT NULL,
  entry DOUBLE PRECISION NOT NULL,
  exit DOUBLE PRECISION NOT NULL,
  qty DOUBLE PRECISION NOT NULL,
  margin DOUBLE PRECISION NOT NULL,
  pnl DOUBLE PRECISION NOT NULL,
  fees DOUBLE PRECISION NOT NULL,
  funding DOUBLE PRECISION NOT NULL,
  roi_pct DOUBLE PRECISION,
  exit_reason TEXT NOT NULL,
  tp_hit INTEGER NOT NULL DEFAULT 0,
  balance_before DOUBLE PRECISION NOT NULL,
  balance_after DOUBLE PRECISION NOT NULL,
  info TEXT
);
CREATE INDEX IF NOT EXISTS ix_laststand_trades_run ON laststand_trades (run, closed_at);

-- v2.16 practice leaderboard (3 Nov 2026, services/leaderboard.py). One row per member and calendar month (Dubai time):
-- the first reading of their futures practice account in the month (start_*) and the latest one (last_json). Deposits
-- ("Add funds") are taken out of the return. Winners are decided at the first run after the month ends; never changed.
CREATE TABLE IF NOT EXISTS leaderboard_entries (
  month TEXT NOT NULL,                      -- YYYY-MM, Dubai
  uid TEXT NOT NULL,
  account_id TEXT,
  start_equity DOUBLE PRECISION NOT NULL,
  start_deposited DOUBLE PRECISION NOT NULL,
  start_count INTEGER NOT NULL,
  start_realized DOUBLE PRECISION NOT NULL,
  start_book DOUBLE PRECISION NOT NULL,
  start_at BIGINT NOT NULL,
  last_json TEXT NOT NULL,                  -- latest reading (positions kept slim so it can be re-priced hourly)
  last_read_at BIGINT NOT NULL,
  reset INTEGER NOT NULL DEFAULT 0,         -- the account was reset during the month: not ranked that month
  PRIMARY KEY (month, uid)
);
CREATE TABLE IF NOT EXISTS leaderboard_winners (
  month TEXT NOT NULL,
  uid TEXT NOT NULL,
  username TEXT,
  return_pct DOUBLE PRECISION NOT NULL,
  trades INTEGER NOT NULL,
  decided_at BIGINT NOT NULL,
  PRIMARY KEY (month, uid)
);

-- v2.19 Trade Guardian (4 Nov 2026, services/guardian.py): RECOMMEND-ONLY early warnings on open public calls for the
-- admin (tighten the stop / close now). A recommendation never changes a call by itself: only the admin's Apply sends it
-- through the normal adjust job (services/adjust.py). One row per recommendation (dedupe across ticks and restarts);
-- `shadow` = what the call would have returned with vs without it (evidence; never touches the record).
CREATE TABLE IF NOT EXISTS guardian_recs (
  id TEXT PRIMARY KEY,
  signal_id TEXT NOT NULL,
  symbol TEXT NOT NULL,
  timeframe TEXT NOT NULL,
  side INTEGER NOT NULL,
  level TEXT NOT NULL,                      -- TIGHTEN | CLOSE | NONE (Gemini downgraded the rules' TIGHTEN to no action)
  rules_level TEXT NOT NULL,                -- what the rules said (dedupe key per call)
  severity INTEGER NOT NULL,
  created_at BIGINT NOT NULL,
  expires_at BIGINT NOT NULL,
  status TEXT NOT NULL DEFAULT 'live',      -- live | applied | dismissed | expired | rejected | void | superseded | downgraded
  status_at BIGINT,
  status_reason TEXT,
  shadow TEXT,                              -- JSON once the call has closed
  payload TEXT NOT NULL                     -- JSON: reasons, facts, levels, AI path / explanation
);
CREATE INDEX IF NOT EXISTS ix_guardian_recs_signal ON guardian_recs (signal_id, created_at);
-- 1-minute candles of the coins with open calls (+ BTC), only the last few hours (incremental fetch)
CREATE TABLE IF NOT EXISTS guardian_m1 (
  symbol TEXT NOT NULL,
  ts BIGINT NOT NULL,
  open DOUBLE PRECISION NOT NULL,
  high DOUBLE PRECISION NOT NULL,
  low DOUBLE PRECISION NOT NULL,
  close DOUBLE PRECISION NOT NULL,
  volume DOUBLE PRECISION NOT NULL,
  PRIMARY KEY (symbol, ts)
);

-- v2.22 (owner, 14 Nov 2026): calls the admin withdrew ("Hold") within services/hold.HOLD_WINDOW_MIN of publication.
-- Moved out of `signals` (never in the public record), followed with the same rules for the admin's hold scoreboard.
CREATE TABLE IF NOT EXISTS held_signals (
  id TEXT PRIMARY KEY,
  created_at BIGINT NOT NULL,
  symbol TEXT NOT NULL,
  timeframe TEXT NOT NULL,
  bar_ts BIGINT NOT NULL,
  signal TEXT NOT NULL,
  decision TEXT NOT NULL,
  score DOUBLE PRECISION,
  confidence DOUBLE PRECISION,
  regime TEXT,
  price DOUBLE PRECISION NOT NULL,
  side INTEGER NOT NULL DEFAULT 0,
  entry DOUBLE PRECISION,
  stop DOUBLE PRECISION,
  tp1 DOUBLE PRECISION,
  tp2 DOUBLE PRECISION,
  tp3 DOUBLE PRECISION,
  rr DOUBLE PRECISION,
  status TEXT NOT NULL DEFAULT 'OPEN',
  tp1_hit INTEGER NOT NULL DEFAULT 0,
  tp2_hit INTEGER NOT NULL DEFAULT 0,
  tp3_hit INTEGER NOT NULL DEFAULT 0,
  stop_hit INTEGER NOT NULL DEFAULT 0,
  closed_at BIGINT,
  return_pct DOUBLE PRECISION,
  model_version_id TEXT,
  payload TEXT,
  held_at BIGINT,
  held_by TEXT,
  hold_note TEXT,
  UNIQUE (symbol, timeframe, bar_ts)
);

-- v2.24 proof checks (services/proof_checks.py): would-be calls a filter turned into NO TRADE, followed like the record
CREATE TABLE IF NOT EXISTS rejected_signals (
  id TEXT PRIMARY KEY,
  created_at BIGINT NOT NULL,
  symbol TEXT NOT NULL,
  timeframe TEXT NOT NULL,
  bar_ts BIGINT NOT NULL,
  signal TEXT NOT NULL,
  decision TEXT NOT NULL,
  score DOUBLE PRECISION,
  confidence DOUBLE PRECISION,
  regime TEXT,
  price DOUBLE PRECISION NOT NULL,
  side INTEGER NOT NULL DEFAULT 0,
  entry DOUBLE PRECISION,
  stop DOUBLE PRECISION,
  tp1 DOUBLE PRECISION,
  tp2 DOUBLE PRECISION,
  tp3 DOUBLE PRECISION,
  rr DOUBLE PRECISION,
  status TEXT NOT NULL DEFAULT 'OPEN',
  tp1_hit INTEGER NOT NULL DEFAULT 0,
  tp2_hit INTEGER NOT NULL DEFAULT 0,
  tp3_hit INTEGER NOT NULL DEFAULT 0,
  stop_hit INTEGER NOT NULL DEFAULT 0,
  closed_at BIGINT,
  return_pct DOUBLE PRECISION,
  model_version_id TEXT,
  payload TEXT,
  reject_flag TEXT,
  reject_reason TEXT,
  UNIQUE (symbol, timeframe, bar_ts)
);


-- Members' own Last Stand (2 Dec 2026): one reference book follows every fresh grade-A call (standbook_*); each member's
-- run is a small ledger that holds a share of those positions (member_stand*). Virtual money only.
CREATE TABLE IF NOT EXISTS standbook_runs (
  run INTEGER PRIMARY KEY,
  started_at BIGINT NOT NULL,
  ended_at BIGINT,
  result TEXT NOT NULL DEFAULT 'RUNNING',   -- RUNNING | SUCCESS (old goal end) | FAIL | STOPPED (v2.22, by the admin)
  reason TEXT,                              -- goal | liquidated | busted | stopped
  start_balance DOUBLE PRECISION NOT NULL,
  end_balance DOUBLE PRECISION,
  peak DOUBLE PRECISION NOT NULL,
  trades INTEGER NOT NULL DEFAULT 0,
  wins INTEGER NOT NULL DEFAULT 0,
  best_trade TEXT,
  goal_reached_at BIGINT
);
CREATE TABLE IF NOT EXISTS standbook_trades (
  id TEXT PRIMARY KEY,
  run INTEGER NOT NULL,
  signal_id TEXT,
  symbol TEXT NOT NULL,
  timeframe TEXT NOT NULL,
  side INTEGER NOT NULL,
  leverage DOUBLE PRECISION NOT NULL,
  opened_at BIGINT NOT NULL,
  closed_at BIGINT NOT NULL,
  entry DOUBLE PRECISION NOT NULL,
  exit DOUBLE PRECISION NOT NULL,
  qty DOUBLE PRECISION NOT NULL,
  margin DOUBLE PRECISION NOT NULL,
  pnl DOUBLE PRECISION NOT NULL,
  fees DOUBLE PRECISION NOT NULL,
  funding DOUBLE PRECISION NOT NULL,
  roi_pct DOUBLE PRECISION,
  exit_reason TEXT NOT NULL,
  tp_hit INTEGER NOT NULL DEFAULT 0,
  balance_before DOUBLE PRECISION NOT NULL,
  balance_after DOUBLE PRECISION NOT NULL,
  info TEXT
);
CREATE TABLE IF NOT EXISTS member_stand (
  uid TEXT PRIMARY KEY,
  state TEXT NOT NULL,
  updated_at BIGINT NOT NULL
);
CREATE TABLE IF NOT EXISTS member_stand_runs (
  uid TEXT NOT NULL,
  run INTEGER NOT NULL,
  started_at BIGINT NOT NULL,
  ended_at BIGINT,
  result TEXT NOT NULL DEFAULT 'RUNNING',   -- RUNNING | FAIL | STOPPED (by the member)
  reason TEXT,                              -- liquidated | busted | stopped
  start_balance DOUBLE PRECISION NOT NULL,
  end_balance DOUBLE PRECISION,
  peak DOUBLE PRECISION NOT NULL,
  trades INTEGER NOT NULL DEFAULT 0,
  wins INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (uid, run)
);
CREATE TABLE IF NOT EXISTS member_stand_trades (
  id TEXT PRIMARY KEY,
  uid TEXT NOT NULL,
  run INTEGER NOT NULL,
  symbol TEXT NOT NULL,
  timeframe TEXT NOT NULL,
  side INTEGER NOT NULL,
  leverage DOUBLE PRECISION NOT NULL,
  opened_at BIGINT NOT NULL,
  closed_at BIGINT NOT NULL,
  entry DOUBLE PRECISION NOT NULL,
  exit DOUBLE PRECISION NOT NULL,
  margin DOUBLE PRECISION NOT NULL,
  pnl DOUBLE PRECISION NOT NULL,
  roi_pct DOUBLE PRECISION,
  exit_reason TEXT NOT NULL,
  tp_hit INTEGER NOT NULL DEFAULT 0,
  balance_before DOUBLE PRECISION NOT NULL,
  balance_after DOUBLE PRECISION NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_member_stand_trades_uid ON member_stand_trades (uid, closed_at);
