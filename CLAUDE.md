# Crypto Intelligence AI — project notes for future work

Owner: Hesper (admin). Live site: https://crypapp-6a9b9.web.app (must ALWAYS stay active: Android app + existing links;
never redirect or retire it) and the custom domain https://cryptointelai.com (Tasjeel DNS, connected 27 Oct 2026 via
`custom-domain.yml`; www redirects to apex). Support email support@cryptointelai.com. Repo: hesperlexi/crypto-intelligence-ai (public).
Version **3.1.0** (24 Nov 2026; was 2.1.0 since the fresh start 30 Oct 2026: `reset_v1.py`, record counted from the reset) (web + Android TWA). Analysis and demo trading only: **no real orders, ever**.

## Ground rules
- Every result shown to members or the public comes from the real record. Never delete, hide or edit losing trades
  to improve figures (requested once; declined). The v2.0 "fresh start" counts the record from the launch date
  (`record_since` setting); older signals stay in the Signal log. Per-timeframe restarts after a rule change
  (`record_since_tf`, e.g. 15m on 27 Oct 2026 with the costs rule, again 19:10 Dubai after the no-flip fix, flag `reset_15m_v23b`) go through `views.record_clause` — wins and losses alike, shown on Results.
- The Firebase service-account key lives only in the GitHub secret `FIREBASE_SERVICE_ACCOUNT`. The Telegram bot token
  lives in Firestore `owner/telegram` (owner-only rule). Never print or commit secrets.
- The user is non-technical: answer in plain words, short. **Look and alignment matter most to the owner** (17 Nov 2026; Results page: keep as is, owner said skip the redesign):
  every page change is screenshot-checked on desktop and phone (even card edges, no hollow or stretched cards, no wrapping
  controls) and shown as a preview before going live. Commits end with the attribution lines given by the
  session's system reminder.

## Architecture
- **Frontend** `frontend/` React + Vite + Tailwind, Firebase Hosting, PWA + Android TWA (Bubblewrap, GitHub release
  `android`). Data comes from Firestore `views/*` (JSON written by the engine), live prices from Binance WebSockets.
- **Engine** `backend/app` Python, run by GitHub Actions; SQLite state in the Actions cache (`engine-state-*`),
  encrypted backup (every ~6 h, v2.13) as release asset `engine-backup` (`scripts/engine_backup.sh`, auto-restore on cache miss; the job fails rather than start on an empty state).
- **Firestore quota (Spark/free plan: 20,000 writes/day, day = midnight US Pacific).** 27-28 Oct 2026 the always-on
  engine used it up by ~23:00 Dubai and nothing published for ~12 h. `sinks.BaseSink` now counts writes per quota day
  (`fs_writes`), paces coin analyses (`worker.ANALYSIS_EVERY_S`, immediately when `analysis_core` - the call - changes),
  goes lean (essentials only, every 30 min) above `FIRESTORE_DAILY_BUDGET` (15000), and on a 429 pauses writes for 20 min
  (`fs_blocked_until`, lifted early by a successful heartbeat; unpublished views go out afterwards). Heartbeat ≤ 1/min. Health shows
  `firestore_writes_today`. Upgrading Firebase to Blaze removes the hard stop (owner decision).
- Firestore rules: `firestore.rules.template` (deployed by `deploy.yml`). Public docs: `views/wins_today`,
  `config/membership`. Owner-only: `owner/*`, `admin/*`. `presence/{uid}` (last_seen, country from time zone, device; written by the person every ≤4 min, read by admin on Users).

## Workflows (.github/workflows)
- `engine.yml` **always on** (v2.3): one run lives ~5 h 50 min, `scripts/engine_loop.py` runs
  `python -m app.worker tick` every 5 min (10 min after 3000 view writes in a run), cache save after each ~64-min
  segment, keeps the newest 4 state caches; cron */30 only keeps one run queued behind it. `train.yml` daily 02:17 UTC
  (15 slices, then `merge` in group `train-merge`: it waits until no engine run is in progress — the engine loop sees
  the running merge job and stops — merges, backs up and re-dispatches engine.yml) · `watchdog.yml` every 30 min (push to owner if engine is stale
  >75 min; weekly re-enable of schedules) · `deploy.yml` on push (pytest, build, Firebase deploy, Android APK) ·
  `diagnose.yml` (manual, gate replay + policy study → `reports` branch) · `evaluate.yml`, `probe.yml` (manual).
- From this sandbox: `gh workflow run` is blocked (GraphQL) → dispatch with
  `gh api -X POST repos/hesperlexi/crypto-intelligence-ai/actions/workflows/<file>/dispatches -f ref=main`.
  Log downloads are blocked; failed step names: `gh api repos/.../actions/runs/<id>/jobs`. Reports:
  `git fetch origin reports:refs/remotes/origin/reports; git show origin/reports:reports/diagnose-latest.json`.
- Browser futures streams: `wss://fstream.binance.com/market/stream` (aggTrade, kline) and `/public/stream` (depth); the legacy `/stream` path stopped pushing on 2026-04-23.
- Binance futures (fapi) is geo-blocked on the US runners; spot data via data-api.binance.vision; futures history
  from Hyperliquid; live funding fallback OKX.

## How a signal is made (engine v2)
**v2.2 (Oct 2026).** `MODEL_TIMEFRAMES = 15m/1h/4h/12h/1d/3d` (1w chart context only; `log_signal` skips non-model
TFs). Targets (`engine/setup.py`): TP1 exactly 1R closes 50% (stop → break-even), TP2 ∈ [1.25R, 2R] and TP3 ∈ [2R, 3R]
picked by max historical first-passage p·R, capped by S/R; 25% each (`TP_SPLIT`, used by bots, tracking, trade
filter). `risk_reward` = blended exits, min 1.25. 15m history 30000 bars via `CandleStore._deepen` (fills holes, 120
pages/run, flag `deep2:*`). Gold = `PAXG/USDT` (added once, flag `gold_paxg_v21`), shown as GOLD; Pro chart
`FOREXCOM:XAUUSD` (forex.com has no free API).
**v2.2 engine upgrades.** Nightly training = `train.yml` 15 slices (`worker train-shard`, no engine lock) + `merge`
(`worker train-merge`: `trainer.import_bundle`, `prune_files` >7 d inactive, funding + crowd sync, publish, backup).
Bigger-trend check (`analysis.higher_trend_check`: against both next higher TFs → NO TRADE, against one → A→B).
Live record (`tracking.update_signal_outcomes`, v2.4: followed on 15m candles `tracking.PATH_TF` like the bots, so a hit inside a
4h/12h/1d candle shows within minutes; removed coins with OPEN signals keep syncing in `market.sync_all`) uses the bots' stops: break-even after TP1, TP1 after TP2 (one-time
re-follow of TP1/TP2 signals, flag `tracking_be_v23`). Safety switch `services/safety.py` (last 25 closed, ≥20, avg<0 & TP1<40% → pause; paused trades go to
`shadow_signals`; resume when ≥8 shadow closed, avg>0, TP1≥50%; listed on Health). AI targets `ml/target_model.py`
(per-R reach classifiers, used only with Brier skill ≥1% on last 30%; lift × base rate in `setup.pick`). Crowd data
`derivs.sync_crowd` (data.binance.vision daily metrics → `oi_1h`, `ls_top_1h`, `ls_acct_1h`, `taker_1h`; features
`dataset.crowd_features` with a 2-day publication lag); gate key `deriv_gate2|`.
1. `services/analysis.py`: technical tilt + ensemble forecast (`ml/trainer.py`, walk-forward, calibrated).
2. Directional confidence = hit rate of comparable out-of-sample calls (`ml/direction.py`); per-model margin policy.
3. Grades: **A** tilt + AI agree above proven threshold; **B** AI-led where the model has an out-of-sample edge.
4. **Trade filter** (`ml/trade_filter.py`): meta-model on bot-rule trade outcomes, enabled per model only if it
   improved avg R on unseen data; filtered calls → NO TRADE. Enabled gradually as models retrain nightly.
5. **News guard** (`services/news.py`): no new entries 45 min before → 30 min after high-impact US releases.
6. Futures features (funding/premium, `data/derivs.py`, `features/dataset.py`) used only where `ml/deriv_gate.py`
   proves they help.
7. **Let winners run** (v2.3, `ml/runner_model.py`): per coin/timeframe, trained nightly on out-of-sample calls; on only if
   'runner when scored, standard otherwise' beat 'always standard' by ≥0.04R on the last quarter. Runner = nothing closes
   at TP1, stop → BE at TP1, → TP1 at TP2, → TP2 at TP3, whole position at 1:4 (`setup.runner`, signal payload `runner`,
   bots `info.run_target`, tracking single exit). Signal card shows move % and ROI at the suggested leverage.
8. Higher-timeframe context (v2.3) used only where `ml/htf_gate.py` proves it helps (per series, paired Brier test,
   30-day cache `htf_gate1|`; slices pass decisions to the merge via `bundle_record.gates`). `USE_HTF_FEATURES=1` forces it on.
   BTC context aligns to the latest BTC bar opened by the coin bar's open (3d candles start on listing dates).

## Testing mode v2.4 (from 28 Oct 2026, two weeks)
Flag `testing_v24` (`worker.sync_config`): watchlist = `worker.TEST_COINS` (10: BTC ETH BNB XRP SOL DOGE LTC AAVE AVAX + PAXG
gold (XAUT swapped for PAXG same day, flag `testing_v24b`), ranked by proven out-of-sample edges), `config/limits.member_coins_max = 0`, only the 5 futures bots (spot bots
removed, reset_token v24), all bot books + all practice accounts cleared, `record_since` restarted, `record_since_tf`
cleared, `testing_since` shown on Results. Trade limits: auto-trade ≤3 open, ≤6 new/day (`autopaper.MAX_OPEN_CAP`,
`MAX_NEW_PER_DAY`); manual practice futures ≤5 open trades+orders (`paperFutures.MAX_OPEN_TRADES`), spot ≤5 coins.
To end testing: restore the watchlist/limits and re-add spot bots (no automatic undo).

## Bots and auto-trade
- `services/bots.py`: 50/25/25 at TP1/TP2/TP3 (`TP_SPLIT`), break-even after TP1, trail to TP1 after TP2, time exit,
  **reversal exit** (signal flips → close, profit taken / loss cut, then take the new side), no hedging, size
  0.5–1.5x by grade/filter (`size_multiplier`), max 3 same-direction trades. **v2.3 line-up** (flag `fresh_start_v23`,
  27 Oct 2026: all bot books + admin practice trades cleared, `record_since` restarted; 20:39 Dubai all members' practice accounts, trades and auto-trade logs cleared too, flag `members_practice_v23`): 5 spot `signal-ab-{15m,1h,4h,12h,1d}`
  + 5 futures `futures-signal-ab-*` (20x, safe-leverage per trade), all grades A+B. Costs rule (v2.3): a signal needs
  1R ≥ 3x the futures round-trip cost (`analysis.beats_costs`, ~0.45%), spot bots 3x the spot cost; bots skip a trade the
  position cap would shrink below half its planned risk; spot bots' cap 100% of balance (`bots_spotcap_v23`). 15m (v2.3): no opposite 15m call while a 15m call on the
  coin is OPEN (`analysis.ONE_CALL_TFS`); 15m bots never reverse (`bots.NO_FLIP_TFS`), held to stop/targets/time. Scorecard bots
  `futures-signal-ab-1h/4h` mirror the Signals page. One-time migrations use settings flags (`fresh_start_v2`,
  `watchlist_majors_v2`, `defaults_added`). Exchange renames: `RENAMED` in `worker.py` (TON→GRAM, 2026-07-02) rewrites the watchlist once.
- `services/autopaper.py`: members' auto-trade into `paper/{uid}_futures` (settings `auto_paper/{uid}`, log
  `auto_paper_state/{uid}`); same reversal/size/cap rules; manual trades never touched.

## v2.5 engine / audit upgrade (30 Oct 2026, PR #1)
- Record integrity: calls followed only from the first 15m candle opened after `created_at`; recorded entry = card entry
  (ideal entry), pullbacks `fill_status` PENDING → FILLED / NOT_FILLED (`FILL_WINDOW_BARS`, excluded from stats);
  stale candles → NO TRADE (`stale`); one OPEN/PENDING call per coin/timeframe (`record_status`, `call` on analysis rows);
  wall-clock expiry, VOID when no data; `wins_today` also has `closed`/`losses`. Contract: `docs/v1-contract.md`.
- `engine/manage.py`: one implementation of the exit rules (record + bots). Managed exits (give-back, ATR trail,
  time stop) behind `MANAGED_EXITS` = **off**: `research.yml` (read-only replay → branch `research-results`) showed them
  worse on unseen calls (−0.04R vs +0.02R, 30 Oct). Re-entry cooldown/cap. `decisions` table → `views/decisions_recent`.
- Gemini advisor `services/ai_advisor.py` (secret `GEMINI_API_KEY`, `GEMINI_MODEL`, `GEMINI_DAILY_LIMIT` 150): rationale,
  regime label, post-trade review; advisory only, never changes a decision; `AI_PARAMS` off.
- Security: rules validate presence/users/jobs/push_tokens; jobs limited per user/day; test pushes only to the owner.
  App Check (reCAPTCHA v3) site key in `frontend/.env.production`; enforcement is a console switch (not on).
- Brand: `backend/app/brand.py` + `frontend/src/lib/brand.ts` (www.cryptointelai.com, support email, footer).
  web.app host, Firebase authDomain and the Android host stay unchanged. `ENGINE_VERSION` 2.5.0 in config.
- Website: split bundle, SVG logo (`components/Logo.tsx`), glass surfaces, Beginner/Pro mode (`lib/mode.tsx`),
  trust pages (`pages/Trust.tsx`), 404/error pages, security headers in `firebase.json`.

## v2.6 accuracy upgrades (30 Oct 2026, branch `engine-v26`; `ENGINE_VERSION` 2.6.0)
- Proof: `python -m app.research engine` (`research_engine.py`, run by `research.yml` → `research-results/results/engine-*.json`).
  The models' walk-forward out-of-sample calls of every series are replayed through the live decision rules
  (`ml/series_policy.decide`), simulated with the record's exits + 0.15% costs (`ml/series_sim.follow`, proven equal
  to `manage.follow`), one call at a time; first 70% of each series chooses, last 30% is the untouched test.
- Nightly in `train-merge` (`services/series_nightly.py`): `series_policy1|SYM|TF`, `entry_policy1|TF`, `trade_filter2|TF`.
- Settings (default from the 30 Oct test, file `results/engine-20261030T180454Z.json`, 1516 test trades):
  `SERIES_GATE` off (−0.062R vs −0.043R; series edges barely persist, corr 0.17), `SERIES_CONF` off (−0.073R),
  `STRUCT_STOPS` off (−0.087R, drawdown 246R vs 134R), `ENTRY_RULES` **on** (per timeframe, nested choice: market
  entry 15m/12h, confirm 0.1 ATR 1d; −0.040R), `TRADE_FILTER2` **on** (pooled per timeframe, on only where its own
  exam passes: 1d; −0.042R, DD 128R). All proven together: −0.038R, DD 128R vs OLD −0.043R, DD 134R. Gains are small
  and not significant (series bootstrap: better in ~66% of resamples). The pipeline is still negative after costs on
  15m (−0.17R) and 1h (−0.10R); 4h (+0.06R) and 12h are the only positive timeframes.
- Market inputs (item 6): deriv/htf gates are tested per series; ~4 series use futures data, ~8 use higher-timeframe
  context. 3d had no htf map → now tested against 1w. BTC regime/tech in the trade's direction are filter2 features.
- **15m trade calls paused** (owner decision 30 Oct 2026; superseded by v2.8 below): live
  15m decisions → NO TRADE ("TIMEFRAME PAUSED"), chart/forecast unchanged, research replays unaffected; 15m bots removed
  once (flag `pause_15m_v26`) and never re-added. 1h kept by owner choice although −0.10R on the test.
- News sentiment: `services/sentiment.py` hourly Gemini score of the RSS headlines (calendar only if none) →
  table `news_sentiment` (known_at, no look-ahead); `ml/sentiment_gate.py` stub, off until ≥60 days. `NEWS_SENTIMENT`.

## v2.8 timeframe policy + admin close (31 Oct 2026, owner decisions)
- Study `python -m app.research horizon|scalp15` (branch `research-horizon`, workflow `research-horizon.yml`, results
  `research-results/results/horizon-*.json`, `scalp15-*.json`): longer time limits help only 4h (+0.056R → +0.092R);
  1h 200 weak; 12h/1d/15m worse. 15m grade A is ~2-3 calls/week (too few to judge); a nearer TP1 raises win rate, not profit.
- Live: `analysis.PAUSED_TFS` "1d,3d"; `A_ONLY_TFS` "1h"; `DEMO_ONLY_TFS` "15m" (public NO TRADE "DEMO BOTS ONLY", call in
  analysis `demo`, taken only by bots with `demo_only`). Time limit per call `tracking.HORIZON_BARS` (15m 250, 1h 200,
  4h 100, else 30), stored in the call payload `horizon_bars` at publication (older calls keep 30). One-time
  `tf_policy_v28`: 1d bots removed, 1h bots grade A + 200 bars, 4h bots 100 bars, `bots.DEMO_15M` added (grade A,
  `tp1_only`, 20x safe leverage, 250 bars). `worker._off_bot` decides which bots stay off.
- Admin "Close now" (`adjust.close`, job `adjust_signal` with `action: close`): closes an open call at the engine's
  price; candles closed before the click follow normal rules; `signal_adjustments.field = 'close'`, exit_reason
  `admin_close` ("Closed by admin"); bots holding it close too; members notified.

## v2.9 sealed-signal proof (31 Oct 2026)
`services/proof.py`: at publication (`tracking.log_signal`) each call gets `signal_proofs` {text = CIA-SEAL-1|id|symbol|TF|side|
levels|published|salt, hash = SHA-256}. Telegram autopilot (`telegram.proofs`, option `post_proofs`, sent directly, never drafts)
posts the fingerprint within 30 min of publication (older ones marked -1, never back-dated) and the text after close.
Record rows carry `proof` {hash, sealed_at, text only when closed}; `components/SealProof.tsx` (row pill, VerifyBox),
public page `/verify` (Trust kind "verify"). No extra Firestore documents.

## Audit fixes (31 Oct 2026, branch `audit-fixes`)
- Version has one source: `frontend/package.json` (read by `vite.config.ts`, the preview config, `deploy.yml` APK and `brand.py`).
- Rules: `jobs` signed (`by` == token email), readable only by the creator or admin; posts need id `<uid>_<created_at>`;
  payment screenshots must match `^data:image/(png|jpeg|webp);base64,`. New proofs go to `payment_proofs/{uid}`
  (owner write, admin read; payment keeps `proof: null, has_proof: true`); old inline proofs still shown. Users page loads
  the image only in the proof viewer; the admin badge uses two narrow queries (`status == pending`, `payment.status == submitted`).
- Write budget: `sinks.BaseSink` reserves members' writes (people seen in 24 h × `FIRESTORE_MEMBER_WRITES_PER_DAY` 60, cap
  `FIRESTORE_MEMBER_RESERVE_MAX` 8000, engine floor 3000), refreshed hourly from `presence`; lean at `engine_budget()`. Health shows it.
- Published analysis views drop `demo` (`analysis.public_view`); bots keep it. Missing `config/bots` → `worker.policy_default_bots()`.
- Live prices: `useLive()` context ≤2 updates/s; `useFastTickers()` (trade terminal, futures practice) and `useTicker(sym)` full speed.
- Videos: `?v=` = content hash (`lib/media.ts`, `__MEDIA_VERSIONS__`), not the build id.

## 1 Nov 2026 (branch `live-status`)
- Owner decision 1 Nov 2026: the 15m demo bot (`bots.DEMO_15M`) and its trades are **intentionally visible to members**
  (Demo bots / Results); only the public signal stays NO TRADE "DEMO BOTS ONLY".
- Track record live status (`components/RecordDetails.tsx`): OPEN rows show a "Live" price, move %, ROI on margin at the
  card's leverage (signal-card formula, never stored), targets hit, stop in force (admin stop tightened by break-even /
  TP1 rules) and distances; pending pullbacks "waiting for entry". Rows are clickable / keyboard (Enter) → `RecordSheet`
  (portal; bottom sheet on phones): levels with hits, time limit + time left, adjustments, seal, AI note, "Open chart"
  (`/asset/<slug>?tf=` - Asset reads `?tf`), "Practise this trade" (open filled calls → `/paper?...`). Row extras from
  `views.live_fields`: tp1-3_hit, stop_hit, filled_at, `horizon_bars` (payload, default 30), `expires_at`.
  Method text built from `tracking.HORIZON_BARS` (`views.horizon_text`). Results never change.
- Payment screenshots (free plan storage): accepting / rejecting deletes `payment_proofs/{uid}` and clears an inline
  proof in the same batch (`membership.grantMembership/rejectPayment`, shape `writeShapes.paymentWithoutProof`:
  proof null, has_proof false, proof_deleted_at). Users page: "Delete screenshot" in the proof viewer, "Delete all
  checked screenshots" (accepted/rejected only, never `submitted`) with an in-app confirm (`ConfirmSheet`). Deleting a
  user also deletes their proof. Rules already allowed it (admin); rules tests added. `rules-test.yml` also runs on push
  to main and on pull requests (results committed only on pushes).
- Firestore reads (free plan 50,000/day): `BaseSink` counts reads per quota day (`fs_reads`, `reads_today()`, Health
  "Engine reads today"; an empty query counts 1). `sink.query(col, field, op, value)` (==, <, >=). Users fully re-read
  every `worker.USERS_EVERY_S` (1800) into settings `users_cache` (no images); in between only `payment.status ==
  submitted` (proof push stays prompt). Jobs: queued by query; clean-up hourly by `created_at < 3 days`. Auto-trade
  reads only `auto_paper` with `enabled == true`; a member missing from the cache is checked with one `users/{uid}` read.
  Presence estimate reads only `last_seen >= 24 h`. `user_coins` not read while `member_coins_max` is 0.
  Approvals / blocks reach alerts and auto-trade within 30 min. `views/health` stays member-readable (header engine chip).
- Website job wait (`api.queueJob`) gives up after 15 min (`JOB_TIMEOUT_MS`) with a clear message. `*.mp4` cached a year
  (immutable; the app links them with `?v=<hash>`). `scripts/build_manual.py` default version = `frontend/package.json`.

## v2.10 demo-only 1d / 3d (owner decision 1 Nov 2026)
`analysis.PAUSED_TFS` "" and `DEMO_ONLY_TFS` "15m,1d,3d": 1d / 3d calls are never public or recorded; they go to demo bots
`futures-demo-ab-1d` / `-3d` (`bots.DEMO_BOTS`, grades A+B, standard 50/25/25 exits, 20x safe leverage, 30 candles), added
once (flag `demo_1d3d_v210`). Calls published before stay in the record until they close. Signals tabs said "demo only". **Superseded by v2.12.**

## Scalping scorecard (admin, 2 Nov 2026, branch `scalping`)
- 15m is demo-only, so 15m calls never reach `signals`. Every live 15m **grade-A** demo call (analysis `demo`) is logged
  in its own table **`scalp_signals`** (same columns as `signals`) by `tracking.log_scalp` (called in `analysis.analyze`
  after the record's logging; never changes the analysis): record's entry / stop / targets / fill rules (`_plan`), time
  limit `tracking.horizon_for('15m')` (250), one OPEN/PENDING call per coin and the re-entry cooldown/cap (`entry_gate`
  on `scalp_signals`). Followed by `tracking.update_signal_outcomes(rt, table="scalp_signals")` (worker step
  `scalp_outcomes`). It never writes `signals`, `shadow_signals`, `decisions` or `signal_proofs`, and nothing that builds
  the record, safety switch, achievements, weekly report, wins_today, Telegram, proofs, training or bots reads it
  (`market.sync_all` only keeps candles coming for open scalp calls of removed coins). Test
  `tests/test_scalping.py` proves track_record / wins_today / weekly_reports / achievements stay byte-identical.
- Settings: **`scalping_since`** (set once by `worker.sync_config`, flag `scalping_v1`; counting starts there).
  **`scalping_visibility`** lives in Firestore `config/scalping.visibility` ('admin' default when missing | 'members'),
  written by the admin (rules: only fields visibility/updated_at/by). Rule: `views/scalping` readable by the admin, or by
  active members only when that field is 'members'; never signed-out/pending/expired. Rules tests in `tests/rules`.
- View `views/scalping` (`views.scalping`, one document, hash-dedup, `min_interval_s` 900 with `core` = calls
  logged/filled/hit/closed): since, summary (`views.scalping_stats`: win rate, avg/total return, profit
  factor, best/worst, avg hold, TP1-3 hit rates, streak, max drawdown of the cumulative curve), open calls with
  live_fields, last 60 closed/missed calls, curve, 15m demo bot block (`futures-demo-a-15m` from the bots report).
  Before fees. Skipped in lean mode.
- UI: Results tab "Scalping" (`components/Scalping.tsx`, admin or members when opened), Health summary, admin
  visibility toggle with confirm, share PNG drawn in the browser (`lib/scalpCard.ts`, cardCanvas style, "Demo results -
  15m scalping - since <date>"; nothing posted). Record rows open `RecordSheet` with `scalp` (no Adjust/Close).
- **Return only (owner, 2 Nov 2026):** every scalping figure (view, tiles, curve, tables, best/worst, live figures,
  share image, Health summary) is the trade's plain price return % (50/25/25 blended, no leverage), before fees; no
  ROI on margin (`scalping_stats` has no roi fields; rows keep `leverage` as info only; `LiveRoi plain`, `ReturnFigure`
  in `RecordDetails.tsx`). Demo-bot block: equity change % and each trade's P/L ÷ position size ("of position").
- **1-2 Nov rebuild** (`services/scalp_backfill.py`, branch `scalping-2`): one-time migration (flag
  `scalping_since_nov1`) sets `scalping_since` = 1 Nov 00:00 Dubai (2026-10-31T20:00Z), the old value kept in
  `scalping_live_since`. Each closed 15m candle from then to the live start is replayed: call time = `predictions.created_at`
  of the live forecast for that candle (none = engine did not analyse it = skipped), model = that forecast's
  `model_version_id` (file must exist; trained after the candle -> skipped), `analysis.analyze(as_of=close,
  bundle, multipliers=live_multipliers(until=t))`; live-only gates replayed as of t (AI lean threshold from the live
  probabilities, news, safety read-only, filter2 only if trained before t, record one-call read-only), then
  `log_scalp(extra=..., gate=gate_as_of)` (open / cooldown / re-entry judged on closes known by t) and followed at once
  (`update_signal_outcomes(ids=...)`). Rows: payload `backfilled`, `rebuilt_at`, `replay` {as_of, model, live vs replay
  probabilities}, `overlaps_live` (rebuilt call still running when a live call on the coin was logged; both kept).
  Cursor/state `scalp_backfill_state`, done flag `scalp_backfill_v1`; worker step `scalp_backfill` (≤120 s /
  `SCALP_BACKFILL_BUDGET_S`, ≤150 replays / `SCALP_BACKFILL_MAX` per tick); CLI `python -m app.worker scalp-backfill`.
  `prune_keep_versions` stops `trainer.prune_files` deleting the needed model files until done. View: `backfill`
  (state, progress, note), `split` {rebuilt, live}, `counts`; UI "rebuilt" tags + note. Entry rule = the current nightly
  `entry_policy1|15m` (only the latest is stored). Tests `tests/test_scalp_backfill.py`.

## v2.11 public 15m, grade A (owner decision 2 Nov 2026)
`analysis.A_ONLY_TFS` "15m,1h", `DEMO_ONLY_TFS` "1d,3d": 15m grade-A calls are public and counted in the record like 1h/4h
(time limit 250, `record_since_tf['15m']` restarted). One-time flag `public_15m_v211`: the 15m demo bot is replaced by
`futures-signal-ab-15m` (grade A, standard 50/25/25 exits, 250 candles, fresh book). The scalping log keeps logging the
same 15m grade-A calls (`tracking.log_scalp` accepts a public call); the scalping bot block reads `views.SCALP_BOT_IDS`.

**Scalping switched off (owner, 2 Nov 2026, after v2.11):** 15m grade A is in the main record, so the Results "Scalping"
tab and Health summary are removed and the engine no longer logs / follows / rebuilds scalp calls or publishes
`views/scalping` (`tracking.SCALPING_ON`, env `SCALPING=1` restores it). `scalp_signals` and its history are kept.

**Sealed proofs removed (owner, 2 Nov 2026):** no fingerprints at publication (`tracking.SEALED_PROOFS`, env
`SEALED_PROOFS=1` restores), Telegram `post_proofs` default off, no `proof` on record rows, `/verify` page, footer link,
Seal pill and VerifyBox deleted (`components/SealProof.tsx` gone). `signal_proofs` table and old rows kept.
## v2.12 public 1d / 3d grade A + Signals "All" (owner decision 2 Nov 2026, branch `signals-sort`)
- `analysis.A_ONLY_TFS` "15m,1h,1d,3d", `DEMO_ONLY_TFS` "" (`PAUSED_TFS` ""): 1d / 3d grade-A calls are public and counted
  in the record (30 candles, `tracking.HORIZON_BARS` default). One-time flag `public_1d3d_v212` (`worker.sync_config`):
  demo bots `futures-demo-ab-1d/-3d` removed; `futures-signal-ab-1d` / `-3d` added (grade A, standard exits, 30 candles,
  reset_token v212) unless a non-demo bot is already on that timeframe; the record is NOT restarted for 1d / 3d
  (earlier calls keep counting - ground rule). The 3d bot is `bots.FUTURES_3D`
  (not in `BOT_TFS`/`DEFAULT_BOTS`, so no spot 3d bot is ever auto-added); `policy_default_bots()` includes it.
  Frontend `Signals.tsx` TF_NOTES: 15m/1h/1d/3d "grade A". Tests `test_tf_policy_v28.py` (`test_public_1d3d_*`).
- Signals page: timeframe "All" (`components/SignalsAll.tsx` `AllList`) = every coin × timeframe with a trade call from the
  six `/futures?timeframe=` boards (loaded only while "All" is open); "Show waits" adds the waits. Row: coin, TF chip,
  grade, call, entry now ("Ready" = live price inside `plan.entry_zone`, else "Wait for entry"), confidence, entry /
  stop / TP1, status + live ROI. Click → that coin on its timeframe. `SortMenu` (both modes): Ready first (default:
  calls, grade A, in zone, confidence) · Strongest · Newest (`call.created_at`/`bar_ts`) · Coin A–Z · Timeframe (All only).
  URL query: `timeframe` (incl. `all`), `sort`, `waits=1`, `symbol`.

**Less text (owner, 2 Nov 2026):** page subtitles ≤ 1 short line, card notes ≤ 1 sentence; longer details behind "ⓘ".

## Road to Rich (Hesper) (admin, owner decisions 2 Nov 2026, branch `hesper-rich`)
- `services/hesper.py` (`Hesper(BotEngine)`): all-in demo bot, virtual money. Runs start at $100 (`START_BALANCE`); takes only
  fresh public grade-A calls from `signals` (status OPEN, payload grade A, published ≤ `FRESH_MS` 30 min ago, not demo-only /
  paused TFs; best = confidence, tie → newer; a call is never taken twice), one trade at a time (a pullback limit counts).
  Margin = whole balance × `ALL_IN` 0.995, leverage ≤ 25 lowered by `futures.safe_leverage` (liquidation 1.5x the stop distance
  beyond entry), futures fees/slippage/funding. Exits = the bots' `_manage_decision` (50/25/25, BE after TP1, TP1 after TP2,
  runner, call's `horizon_bars` from opening, admin stop/TP1 changes and "Close now" via `adjust._hesper`, reversal except 15m).
  Run ends only by itself when flat: liquidated or balance < $1 ("busted") → FAIL, realised ≥ $1,000 → SUCCESS; next run at
  $100 at once. Tables `hesper_runs`, `hesper_trades` (never deleted; a finished run never changes); state setting
  `hesper_state`, start flag `hesper_v1` + `hesper_since` (set by the first `run`). Worker step `hesper` after `bots`.
- Not a `bots` row → never in the bots report / Results "Demo bots" / record / auto-trade / Telegram / training. View
  `views/hesper` (`hesper.view`, last 100 trades, ≤500 runs, curves of the last 20 runs, `core`, min 900 s, skipped in lean
  mode); rules: admin only. Page `/rich` (`pages/Rich.tsx`, Admin menu "Road to Rich"), share PNG `lib/hesperCard.ts`.
  Tests `tests/test_hesper.py`; preview data `dev/seed.ts` `hesper()`.

- **Open-ended runs (owner, 14 Nov 2026, branch `hesper-open`):** a run no longer ends at $1,000. `GOAL` is a milestone:
  the first time the run's balance (equity at the engine's price) reaches it, `goal_reached_at` is stored on the state and
  on `hesper_runs` (column added by `db.MIGRATIONS`), event `goal_reached`, and the run keeps trading. Runs still end by
  themselves only as FAIL (liquidated / busted). Admin "End run & start new" on `/rich` (confirm sheet, `EndRun`) = job
  `hesper_new_run` {run} (admin only; refused when that run already ended) → `Hesper.stop_run`: open position closed at
  the engine's price (`_reduce` + `_close_trade`, exit reason "stopped by admin"), pending order refunded, run result
  STOPPED / reason "stopped" with its final balance, next run at $100 at once (`_finish`; taken calls carried over), then
  `views/hesper` re-published (core changes → at once). Old SUCCESS / "goal" runs keep their result. View: `open_ended`,
  `current.goal_reached_at`, runs `goal_reached_at`, score `stopped`, `milestones` (SUCCESS or goal_reached_at), `best_end`.
  UI: subline "$100 start · runs until stopped or liquidated · $1,000 milestone", milestone badge on the run card,
  "Stopped · Nx" + "$1k ✓" tags in Runs, tile "Reached $1,000"; share card tile "REACHED $1,000". No extra Firestore writes.
- **Members view (owner, 2 Nov 2026):** admin switch "Who can see it" on `/rich` writes `config/hesper.visibility`
  ('admin' default when missing | 'members'; rules like `config/scalping`). When 'members', active members (approved,
  not expired; never pending/expired/signed-out) read `views/hesper` and get a Results tab "Hesper Challenge"
  (`Rich embedded`, view only: no Share, no switch, line "Demo challenge with virtual money. Not a trading plan.").
  Shown everywhere (admin menu, page, share image) as **"Hesper Challenge"** (owner, 2 Nov 2026); "Road to Rich" is only the
  internal name in code comments. Rules tests in `tests/rules`.

## Safety fixes v2.13 (3 Nov 2026, branch `safety-v213`; no change to signals, grades, the record or results)
- **Lost-state guard.** `scripts/state_guard.py` (engine.yml, train.yml slices + merge, diag-tick.yml) fails the job when no
  usable state was restored (no DB / no settings / no candles) unless repo variable `FRESH_INSTALL=1`; engine loops, cache
  save and backups are skipped then. In code, `worker.migration_guard` (start of `sync_config`): one-time flags listed in
  `worker.MIGRATION_FLAGS` (a NEW migration must add its flag there; a test checks) count as done when SQLite **or**
  Firestore `admin/migrations.flags` has them (mirrored by `worker.mirror_migrations` when the set grows; read again at most
  every 6 h while one is missing); on a DB that looks fresh (no `signals` rows and no flag) every historical migration is
  marked done instead of run (never `clear_all_practice`, bot resets, `record_since` restarts or `reset_v1` on an empty state).
- **Backups** (`scripts/engine_backup.sh`): key = secret `ENGINE_BACKUP_KEY` if set, else SHA-256 of
  `FIREBASE_SERVICE_ACCOUNT`; restore tries both and falls back to older copies (exit 0 restored / 2 none / 1 failed).
  3 rotating slots by 6-hour period; engine.yml runs `ensure` after every hourly segment (backup when the newest is > 6 h).
- **train.yml merge** fails (no merge, no save, no backup) if the engine is still running after 60 min; next night retries.
- **Alerts**: `worker.alert_row` validates member-written alerts (bad ones skipped, insert errors counted
  `bad_alerts_skipped`); rules `validAlert` (keys, type list, symbol `^[A-Z0-9]{1,20}/[A-Z0-9]{2,10}$`, cooldown int
  60..31536000, timeframe list); members may only toggle `enabled`. Alerts page clamps the cooldown.
- **Public reports** (`reports` branch / job logs): `quick_status`, `coin_probe`, `fs_probe`, `audit_live`, `verify_engine` print
  counts only (no coin + side / grade / levels / record rows). Old commits on `reports` still hold such data.
- **Engine code**: `scripts/engine_loop.py` moves only to tag `engine-ok`, which `deploy.yml` (test job, after pytest, on main)
  force-moves forward; no tag yet → code unchanged.
- **Errors**: `app/redact.py` (`redact`, `error_text`, log formatter) strips Telegram tokens (`bot\d+:[\w-]+`), URL query
  secrets, Google keys; used by `rt.record_error`, step errors, providers' `last_error`, Telegram status, job errors and all
  worker logs. `views/health` (member-readable) has no raw error text (`recent_errors_count`, `has_error`); texts go to
  `views/health_errors` (admin only in the rules; Health page reads `/system/errors`). Tests `tests/test_safety_v213.py`.
## v2.13 honest record + stricter grading (3 Nov 2026, branch `honest-v213`, owner-approved audit steps 2-3)
- **Entry (C1)** `tracking._plan`: a call FILLED at publication is recorded at the live / decision price (`a["price"]`),
  targets rebuilt in R from it with the same stop (`entry_rule` {mode market, ideal_entry}); price at/beyond the stop →
  not recorded (`skip_entry` decision). BUY ON PULLBACK / confirm / pullback rules stay PENDING limits. Runner target
  rebuilt from the recorded entry (`_runner_for`). Signal card: `futures_view` shows the RECORDED levels while the call is
  OPEN on the same side (`plan.recorded`, "Entry (recorded)").
- **Net results**: closed calls store `return_net_pct` = `return_pct` − `cost_pct` (`analysis.round_trip_cost(futures=True)`,
  0.15 %) − `funding_pct` (stored hourly `derivs` funding_1h per coin, default 0.01 %/8 h for missing hours; on the open
  share: 100 % → 50 % after TP1 → 25 % after TP2, runner 100 %; longs pay). `tracking.net_pct/result_fields/net_sql`.
  Track record, Signal log summary, wins_today, weekly report, achievements, Telegram/cards, safety switch use NET as the
  headline and judge win/loss on net (>0); `gross_return_pct` kept; ROI on margin = net × leverage. Old rows: estimate.
- **Fills** `engine/manage.py`: stop / break-even / trail exit on a candle opening beyond the level fills at the OPEN
  (`stop_fill`, `GAP_FILLS`); limits fill only when traded THROUGH by one tick (`trades_through`, `TICK_FRAC` 1e-5).
  `series_sim.follow(open_=...)` + `fill` the same (test proves equality with gaps); `fill` mode "ideal" = old record.
- **Restart** flag `honest_record_v213`: **merged into the v2.14 fresh restart** (that one sets the flag; on its own
  `worker.honest_record_v213` only marks the flag, never moves the record). `honest_record_since` no longer shown.
- **Grading (C2)** `REQUIRE_EDGE_FOR_TRADE` (switch kept) default **OFF** since v2.14 (owner, 3 Nov 2026: "no edge rule");
  when on: grade A/B need `fc.edge_confirmed` AND `dv.policy_edge` (`analysis.edge_gate`, `EDGE_RULE` both|policy;
  research `series_policy.decide(require_edge=)`); else NO TRADE "no proven edge …".
- **Fail closed**: trade filter (v1) error, filter2 exception, safety switch exception, news calendar unavailable
  (synced before but older than `NEWS_CALENDAR_MAX_AGE_H` 72 h, or an error) → NO TRADE "CHECK UNAVAILABLE";
  `analysis.gate_failure` → setting `gate_failures` → Health `fail_closed` card "Fail-safe checks". An expired / missing
  nightly entry rule is NOT a failure: the v2.5 rule applies (now honest market entry).
- **Liquidation** `engine/futures.py`: `MAINTENANCE_TIERS` / `maintenance_rate(symbol)` (approx. Binance tier 1: BTC/ETH
  0.4 %, large caps 0.5 %, alts 1 %, PAXG / memecoins 2-2.5 %, unknown 1 %); `liquidation_price` includes the exit fee;
  `safe_leverage` buffer ≥ 1.5 (`MIN_BUFFER`), symbol-aware everywhere (bots, Hesper, autopaper, cards, alerts);
  frontend `paperFutures.MMR_TIERS/mmrOf/liqPrice(…, symbol)`.
- **Auto-trade**: (v2.13 cap 20x, replaced by v2.14 10–50x below); reversal only closes an auto
  position / order opened from the SAME timeframe (`pos.signal.timeframe`); otherwise the new call is skipped.
- Impact study: `python -m app.research v213` (`research_v213.py`, workflow `research-v213.yml`, results
  `research-results/results/v213-*.json`): live record since 30 Oct old / fills / new entry, gross vs net; research replay
  current vs edge-required grading × ideal vs market entry on the 30 % test split. Tests `tests/test_v213.py`.
- **Impact (3 Nov, `results/v213-20261103T153721Z.json`)**: replay test split, 163 series: old record entry (ideal,
  filled at once) +0.10R/trade vs honest market entry −0.04R (the ideal entry inflated results by ~0.14R). Edge required
  (edge test AND policy) leaves 3 test trades (only LINK 12h has both; 1 of 190 active models) → effectively NO public
  calls; `EDGE_RULE=policy` (direction-policy edge only) keeps ~74 % of trades but is still −0.057R. Live record since
  30 Oct: 11 calls, all would fail the edge rule; 2 of 5 closed wins become net losses with market entry.

## v2.14 fresh restart, 10–50x leverage on 15m only, $1,000 practice + Add funds (3 Nov 2026, owner decisions, branch `release-v214`)
- **Fresh restart** (`app/fresh_restart_v214.py`, flag `fresh_restart_v214` in `worker.MIGRATION_FLAGS`, run from
  `worker.sync_config`; dry run `python -m app.fresh_restart_v214 dry-run`). Owner chose "delete permanently", wins and
  losses alike. DELETES (SQLite): `signals`, `shadow_signals`, `scalp_signals`, `signal_proofs`, `signal_adjustments`,
  `decisions`, `bot_trades`, `bot_equity`, `bots` rows (re-created from `config/bots`, same line-up and settings, `reset_token` v214),
  `hesper_runs`, `hesper_trades`, settings `hesper_state/_since/_v1` (next cycle = Run #1 at $100),
  `safety:*`, `honest_record_since/_prev`, `record_restart`, `scalp_backfill_state`, the `published` cache (every view
  re-published from the empty record); Firestore `owner/telegram_drafts` items, `views/scalping`, legacy `views/bot_*`.
  Sets `record_since` = now, `record_since_tf` {}, `record_restart` {at, text "Fresh start <d Mon yyyy, Dubai>: real
  entry prices, after fees."} (Results shows only this line, `views.restart_note` → track_record `restart`),
  `tg_win_last` = now, `honest_record_v213` = true. KEPT: candles, models, training data, predictions, news, users,
  memberships, alerts, Telegram token/options, other settings, and members' `paper*` / `auto_paper*` (owner). Never on a
  fresh / empty DB (guard marks it done; the module also only sets the flag when no history exists); runs once (Firestore
  mirror). Tests `tests/test_v214.py`.
- **Leverage policy — 15m ONLY** (owner, 3 Nov 2026; `futures.POLICY_TFS` = ("15m",), env `LEVERAGE_POLICY_TFS`,
  `futures.in_policy(tf)`). On 15m: `engine_leverage(entry, stop, symbol, grade, timeframe)` = clamp(safe max × grade
  factor, 10, 50), A 100 %, B (or none) 75 %; safe max = `safe_max_leverage` (v2.13 tiers + closing fee, liquidation
  ≥ 1.5× the stop distance, measured up to 125x); safe max < 10 → None = not taken ("stop too wide for 10x minimum",
  `TOO_WIDE_REASON`): `analysis.leverage_gate(..., timeframe)` → NO TRADE "STOP TOO WIDE", record skip_entry, bots /
  Hesper / auto-trade skip. **Every other timeframe keeps v2.13 exactly** (`futures.leverage_for(…, timeframe, cap)` →
  `safe_leverage` capped, never refused for a wide stop): card / record `signal_leverage` ≤ 10x (`CARD_MAX_LEVERAGE`),
  futures bots ≤ their config (20x, `MAX_LEVERAGE` 20), Hesper ≤ 25x (`hesper.MAX_LEVERAGE`), auto-trade v2.13 (cap 20x,
  "signal" = the card's suggestion, else the member's setting, ≤ safe); 15m auto-trades use the engine's choice (member
  setting ignored). `futures_view` sets `plan.leverage_policy` only on 15m; UI shows "10–50x · chosen by engine" only
  then (TradeCall), else "Nx suggested" / "liq." as before. AutoTrade selector = v2.13 + note "15m auto-trades use the
  engine's 10–50x"; Hesper "$100 → $1,000 · all-in · up to 25x (15m: 10–50x)". The fresh restart keeps bot configs
  (leverage 20) - only `reset_token` changes.
- **Practice accounts**: new accounts $1,000 (`writeShapes.PAPER_START`, `newPaperFields`; `autopaper.START_BALANCE`);
  existing accounts unchanged. "Add funds" (Trade → Assets: +$1,000 / +$5,000 / custom) = `paper.addFunds` /
  `paperFutures.addFunds` → `writeShapes.paperTopUp`: balance + amount, `deposited` (total in; older accounts: their
  starting_balance), `deposit_count` +1, `deposits` (last 50). Return / P&L = equity vs `deposited` (Assets shows
  Deposited and P&L). Cap $1,000,000 deposited. Reset → new $1,000 account. Rules (`firestore.rules.template`,
  `validPaper`): new account (new `id`) 0 < start ≤ 1e6, deposited = start, count 0; same account: start fixed,
  deposited never down, a rise ≤ 1e6 total with count +1 and the balance up by the same amount (±0.01); rules tests in
  `tests/rules` ("paper: …").
- **No edge rule** (owner): `REQUIRE_EDGE_FOR_TRADE` default off (see v2.13).
- Impact study: `research_v213.replay` → `leverage_v214` (per timeframe: removed by the 10x minimum, avg / median leverage,
  R before / after) in `research-results/results/v213-*.json`.
- **Leverage impact (3 Nov, `results/v213-20261103T174735Z.json`, test split, current grading, honest entry):** with the
  policy on 15m only, calls removed = **0 %** (15m: 368 trades before and after, 0 too wide; median stop 1.29 %; avg
  25.5x, median 24x; 1.6 % at 50x, 2.7 % at 10x; avg R −0.101 unchanged). Other timeframes unchanged (v2.13). For
  reference, the rule on every timeframe would have removed 4h 49 %, 12h 68 %, 1d 87 %, 3d 94 % (overall 1552 → 1121).

- **v2.18 fresh restart** (owner, 4 Nov 2026 13:10 Dubai, after the morning updates): flag `fresh_restart_v218` (in
  `MIGRATION_FLAGS`), runs once after v2.14 via `fresh_restart_v214.maybe_run(..., flag, token="v218", version="2.18")`:
  the same deletion (record, bot books, Hesper, side tables), record restarts, members' practice accounts kept.

## UI v2.15 design system (3 Nov 2026, branch `ui-v215`, frontend only)
- Shared blocks in `components/kit.tsx`: `Tile` (label / value / sub; `variant` plain | box | strip = a `.metric-strip`
  cell; `big` 28 px), `Badge` (tones bull/bear/warn/accent/mute/ai/text, pill, `caps`), `Segmented` (the `.seg` track:
  timeframes, Futures/Spot, view switches; `strong` = gold fill), `Chip` / `.chip` (standalone filter pills: News,
  Signal log), `TabStrip` (underlined page tabs: Results, Track record). Old names stay as thin wrappers: `ui.Stat`,
  `ui.Badge` (caps), `SignalExtras.Pill`, `TradeCall.GradeBadge`, `ui.Tabs` / `TfTabs`; `ui.tsx` re-exports Tile/Segmented/Chip.
- Type scale 12 / 14 / 16 / 20 / 28 px = `text-xs / sm / base / xl (= lg) / 2xl` (tailwind.config `lg` 20 px, `2xl` 28 px);
  nothing under 12 px on phones (`text-[10/11px]` removed); larger only on the signed-out landing and the Home hero.
- Touch: under 768 px or `(pointer: coarse)` every `.btn`, `.input`, `.seg` button and `.chip` is ≥ 44 px; `.tap` gives a
  small inline control (ⓘ, ★, theme button) a 44 px box without moving the text, `.tap-h` only the height. Desktop stays compact.
- Radius: cards 12 px (`--r-card`, `.panel`, `.tile`, `.metric-strip`), controls 8 px (`--r-control`), pills full (`--r-pill`, Badge, Chip).
- Colours only from theme tokens. Charts/canvas: pass a token name (`"--bull"`, `"--bear"`, `"--accent"`, `"--warn"`,
  `"--ai"`, `"--mute"`) as a line colour; `appearance.themeColor()` resolves it at draw time (charts rebuild on theme
  change). SVG uses `rgb(var(--x))` (FearGreed zones). Achievements' medal canvas keeps its fixed gold (share art).
- "Not published yet" (404-type waits) render as neutral `Empty` inside `ErrorBox` (`ui.isNotReady`); real errors stay red.
- Navigation: phone More sheet grouped Markets (News, Radar) · Tools (Scanner, Backtest, Replay) · Account (Alerts,
  Community, Settings) · Admin (+ Users with the pending count); unread in-app alerts (`useLive().alerts`) badge Alerts.
  Desktop: "Tools" dropdown after Radar (sidebar: Tools group). `/users` wrapped in `AdminOnly`. Below 380 px the header
  wordmark is "Crypto Intel AI".
- Notifications (Android): `NotifyPrompt` key `cia-notify-asked2` {result, at}: only granted / denied are final; a closed
  question ("default") shows "Allow notifications" and re-asks at most once a day. `push.enable` says "You closed the
  question…" for default, wraps the token save ("could not be saved to your account…"), and no longer treats a server
  PERMISSION_DENIED as "blocked". `push.appWithoutChrome()` (was Settings `oldApk`), `push.APK_URL`, `push.ANDROID_STEPS`;
  `components/NotifyHelp.tsx`: `BlockedHelp` (collapsible steps), `ChromeWarning` (Settings, Alerts), `AppChromeBanner`
  (app-wide, Android app without Chrome), `useApkInfo` / `apkVersion` (APK "v2.1.0 (run number)" from `/download/android.json`).
  Settings → About shows "v<version> · build <BUILD_ID>"; the landing footer has an "Android app (APK)" link.
- Removed dead files: `pages/Futures.tsx`, `pages/Track.tsx`, `components/Scalping.tsx`, `lib/scalpCard.ts`.
- Small screens ≥ 280 px (Z Fold cover, 4 Nov 2026, branch `fold-v218`): tested at 280/320/344/360/390. No custom screen
  (an `xs` in `extend.screens` would sort after `sm`); use `max-[359px]:` / `min-[360px]:` (and `min-[340px]`/`min-[380px]`
  for the header wordmark: logo only < 340, "Crypto Intel AI" < 380). More sheet: `.more-grid` (auto-fill
  minmax(7.25rem) → 3 / 2 / 1 columns), labels wrap in their cell, Count `shrink-0`; the panel scrolls, the wrapper
  spans top→bar with `pointer-events-none`. `.seg` buttons 36 px wide (44 tall) < 360 so six timeframes fit a row.
  ROI / Live labels (`RoiFigure`, `LiveRoi`) wrap on phones (`sm:whitespace-nowrap`); Track record phone cards put the
  result on its own row < 360. Coin tiles < 360: 28 px logo, `text-base` price, badge row wraps. Check for overlaps
  with a mobile-emulated browser at a fixed width: `innerWidth` grows when content overflows, so compare to the set width.

## v2.16 growth: coins, AI briefing & coin reports, Telegram funnel, smarter alerts, 7-day card (4 Nov 2026, branch `growth-v216`)
Firebase stays on the free Spark plan (owner, 3 Nov 2026): everything below is paid for by write savings in the same change.
- **Coins**: live watchlist on 3 Nov was 20 (TEST_COINS + PEPE ENA GALA NVDAB ZEC SPCXB MSTRB TRX U UNI, admin-added).
  `worker.GROWTH_COINS` LINK ADA SUI DOT NEAR appended once to `config/watchlist` (not pinned, only if the exchange lists
  them, renames applied) by `worker.add_growth_coins`, flag `coins_growth_v216` (in `MIGRATION_FLAGS`; a fresh DB marks it
  done instead). Removing one later sticks. Candles / 15m deepening / funding / crowd / tick bootstrap handle them as any
  new coin; bots use `symbols: all`. `shard_pairs` now trains missing, then oldest models first within each cost tier.
- **Write savings**: `worker.PERF_EVERY_S` 3600 (perf_ pages changed every candle; ~73 writes/coin/day saved),
  `ANALYSIS_EVERY_S['15m']` 1800 (env `ANALYSIS_15M_EVERY_S`; a changed call still goes out at once), Telegram status doc
  only when something was sent / errors changed / hourly (`telegram.STATUS_EVERY_MS`, was every cycle).
- **AI market briefing** `services/briefing.py`: on hourly analyses, refreshed every 4 h or (≥1 h) when the mood / BTC / ETH
  4H regime group changes (`core`). Facts = engine numbers only (4H mood + breadth, BTC/ETH regime, 24h change and 4H AI
  lean, Fear & Greed, dominance, movers, next 24 h High USD releases, open calls by side). Gemini text (`TASK`, ≥25 calls
  kept free, `AI_RESERVE`) accepted only if `acceptable()`: ai_advisor.clean_text, no predictions / profit / advice
  (`PREDICT_RE`), every number in the input (`numbers_ok`), 2-6 sentences; else `template()`. Bullets always deterministic.
  Stored in setting `briefing`, published as `briefing` inside `views/market_context` (core = its `at`, so it goes out at once).
  Home: `Polish.BriefingLine` replaces the hero sub-line (3 lines + More on phones, facts as Badges).
- **AI coin reports** `services/coin_reports.py`: per coin on hourly analyses (needs 12H): trend (4H + 1D regime groups),
  nearest 4H support / resistance, AI lean + directional confidence 4H / 12H (`direction_view`, `confidence`), open call
  (stop in force after TP1 / TP2), main risk, invalidation. No live price inside. Optional Gemini line per coin (open calls
  first, ≤3 per cycle, ≤40 a day, renewed only when `core` changed and ≥4 h; same checks as the briefing). ONE document
  `views/coin_reports` (min 3600 s, hash-dedup). Asset page `components/CoinReport.tsx` (api path `/coin-reports/<slug>`).
- **Telegram funnel** (`services/telegram.py`, options default on, only while the autopilot is enabled): `post_daily_call`
  = the first grade-A public call of each UTC day (publication order) whose entry FILLED (an earlier pending call holds the
  choice; NOT_FILLED / VOID are skipped), posted `CALL_DELAY_MS` 2 h after the fill, result (after fees) when it closes;
  both sent directly, never drafts (state `tg_daily_calls`, start `tg_daily_since`); replaces the old teaser while on.
  `post_briefing` at 05:00 and 13:00 UTC (briefing ≤5 h old). `post_week7` Mondays ≥06:00 UTC = `views.recent_summary`
  (last 7 days, after fees) card `cards.week7_card`; replaces the old `post_weekly` while on. Settings toggles in `TelegramCard`.
- **Smarter alerts** (`services/alerts.py`): types ENTRY_REACHED, TP2_REACHED, TP3_REACHED, SIGNAL_CLOSED (stop, BE / time
  limit after a target, admin close, NOT_FILLED), SIGNAL_UPDATES (`params.events` ⊆ entry,tp1,tp2,tp3,closed), MOOD_CHANGE
  (4H watchlist mood flips BULL↔BEAR, setting `market_mood`). Symbol `ALL/USDT` = every coin, timeframe `all`. Worker step
  `call_alerts` (`alerts.lifecycle` + `alerts.mood`) after analyses; one per rule per call per event (`alert_marks`), new
  rules primed (`last_state = 'primed'`, past events never sent), ≤ `MAX_EVENTS_PER_DAY` 30 per member. Delivered as
  alert_events (→ `alerts_u_{uid}`) + push (`worker.PUSH_TITLES`). Rules `validAlert` types + timeframe 'all'; rules tests.
  Alerts page: quick-start Chips "My signals: entry / TP / SL" and "Market mood change", event picker, "All coins".
- **Last 7 days** `views.recent_summary` → `track_record.last_7d` (no time stamps inside, so no extra writes; sample note
  under `MIN_SAMPLE` 30) → Results card `TrackRecord.Last7`; same numbers as the Telegram week7 card.
- Tests `tests/test_growth_v216.py`; preview seed: market_context.briefing, views/coin_reports, alerts_u_* events, last_7d.
## v2.16 referrals + leaderboard (3 Nov 2026, owner decisions, branch `community-v216`; Firebase stays on the free plan)
- **Referrals.** Member code: `ref_codes/{code}` {uid, created_at} + `users/{uid}.ref_code` in one batch (`lib/referral.ts`
  `createMyCode`, 8 chars a-z 2-9; rules: active member, once, never changed; `ref_codes` get when signed in, no list). Link
  `https://cryptointelai.com/?ref=<code>`: `referral.captureRef` (on load) keeps the code 30 days in localStorage `cia-ref`
  and strips it from the address. A NEW users record (`session.tsx`, or `membership.submitPayment` when it creates the record)
  gets `referred_by` (referrer uid) + `ref_via` (code) via `writeShapes.newUserRecord(…, ref)`; rules `validReferral`: both or
  neither, code exists and belongs to that uid, not yourself; members can never add / change it later. Reward:
  `membership.grantMembership` is now a transaction; when `writeShapes.referralDue` (friend's FIRST paid approval: price > 0,
  not free, no earlier paid entry, no `referral_reward` yet) the referrer (only if `status == approved`; expired restarts from
  now; no end date = kept) gets `writeShapes.freeMonth` (+1 month, history entry `kind: "referral"`, amount 0, free, `ref_uid`,
  `ref_name`) and the friend `referral_reward` {to, at, by} - once per friend. Returns {to, reward}. Reward entries never
  count as income or payments (`writeShapes.isRewardEntry`, Users `paidLine`). Engine `services/referrals.py`: counts from
  `users_cache` (no reads) → `users/{uid}.referral_stats` {joined, paid, months} written only when changed. UI: Settings →
  "Invite friends" (`components/InviteCard.tsx`, active members), Users: "Invited" filter, "Invited by …" / "Invited N · paid ·
  free mo" lines (`RefLine`), card "Referrals & prizes" (`RewardsCard`).
- **Practice leaderboard** (`services/leaderboard.py`, worker step `leaderboard`; Results tab "Leaderboard",
  `components/Leaderboard.tsx`). Futures practice account only (documented choice). Calendar month, Dubai time.
  return = (equity − equity at month start − deposits) / (equity at start + deposits); equity = wallet + order reserves +
  Σ max(0, margin + P/L at the engine's price) (Trade-page formula; coins outside the watchlist: one public ticker call).
  Ranked: active members WITH a username (privacy; others not shown), not in `owner/leaderboard.excluded`, ≥ 5 closed trades
  (`totals.count` delta), no account reset in the month. Hourly at most (`LEADERBOARD_EVERY_S`), skipped in lean mode. Reads:
  `paper/{uid}_futures` only when the member was seen since the last read (`fs_presence_seen`, saved by
  `sinks.refresh_member_estimate` from the presence query it already makes), the reading is > 6 h old
  (`LEADERBOARD_STALE_S`, auto-trade), or a month began; other accounts are re-priced from the stored reading. Tables
  `leaderboard_entries` (start + last reading per month/uid), `leaderboard_winners` (decided once at the first run after the
  month ends; that reading closes the old month and opens the new one; exact ties share #1). Docs: `views/leaderboard`
  (top 50 usernames, return, trades, last winner, `badges` by username; no uid/email) and `admin/leaderboard` (JSON: every
  entry with uid, start, deposits, equity, `flags` "balance changed without trades" / "return above 300%" / reset; winners),
  written only when changed. Prize: admin "Award prize" (`lib/leaderboard.ts awardPrize`, transaction): +1 free month
  (`kind: "prize"`), `users/{uid}.badges` += `lb:YYYY-MM`, `owner/leaderboard.awarded.{month}.{uid}` (refused twice or for a
  non-approved member); never automatic. "Keep out" = `owner/leaderboard.excluded`. 🥇 shown in Community and the ranking.
- **Cost (free plan):** engine reads ≈ members-with-username × 4/day (6 h refresh) + 1 per active member-hour + 24
  (`owner/leaderboard`); writes ≤ 48/day (two docs, hash-dedup) + referral counts only on change. 50 members ≈ 300 reads,
  ≤ 50 writes/day; 200 members ≈ 1,000-1,300 reads, ≤ 60 writes/day. Members: 1 read per leaderboard / Community open,
  2 writes once per code, 1 read at a referred sign-up, admin +1 read/+1 write per rewarded approval.
- Tests: `backend/tests/test_leaderboard.py`, `test_security.py` (rules template), `tests/rules` ("referral: …", "rewards: …",
  "leaderboard: …"). Preview seed: `dev/seed.ts` `leaderboard()`, sara_k has a code, referrals and a badge.

## v2.17 AI add-on switches + no confidence % for members (owner, 4 Nov 2026, branch `tidy-v217`)
- **AI add-ons stay ON pending a crash / volatility-regime study** (owner decision 4 Nov 07:16; switching them off is
  postponed). The strict holdout test (`research-results/results/aiv3-final-20261103T204940Z.json`, Holm-corrected block
  bootstrap) passed none except the higher-timeframe context of SOL/USDT 15m. Switches (`config.Settings`, default on =
  release-v216 behaviour; env 0 turns one off): `TRADE_FILTER` (v1 per-model filter, `trade_filter_v1`), `TRADE_FILTER2`
  (pooled filter), `RUNNER_MODEL` ("let winners run"), `TARGET_MODEL` (AI target lifts; off = plain historical base rates in
  `setup.pick`), `USE_DERIV_FEATURES` (futures-data gate per series), `HTF_GATES` (higher-timeframe gate per series; when 0,
  only `HTF_GATE_KEEP` = "SOL/USDT|15m" still runs it, `settings.htf_gate_on`). A switched-off add-on is neither trained
  (`trainer.train_bundle` stores `{"enabled": False, "reason": trainer.OFF_REASON}`, `training.train_one` skips the gates,
  `series_nightly.run` skips filter2) nor scored (`analysis.model_forecast` → `trade_filter` / `target_lift` / `runner` None,
  no fail-closed). Bot trade info now also stores `grade`.
- **No confidence % for members** (the next-candle hit rate overstates, negative Brier skill). Grade (`A · strong` /
  `B · moderate`, `TradeCall.gradeWord`) instead on the signal card (Pro "AI view"), Signals All ("Grade" column, sort
  "Strongest (grade)" = grade then the hidden confidence), Home opportunities (`scanner.dashboard` adds `grade`, sorted by
  grade), Asset header, Scanner (sort "Strongest (grade)"), Replay, Demo bots (signal-confidence buckets admin only),
  Track record KPI (admin only), Signal log column (admin only), copy text, coin reports (`coin_reports._expect` has no
  `confidence`; "weak" only), briefing facts (no confidence, so Gemini never sees one), advisor note inputs, alert texts
  (`TRADE_SETUP` message, `CONFIDENCE_ABOVE` text; the Alerts page no longer offers confidence alerts / minimum
  confidence; old rules keep working), manual + PDF. The admin still sees it labelled "Model hit rate (next candle)".
  Internal value kept for sorting, grading, Hesper and research. Tests `tests/test_v217.py`.

## v2.20 Overview + sidebar (owner, 4 Nov 2026, branch `home-v220`, frontend only)
- **Desktop sidebar is the default** (`lib/appearance.tsx`: `nav` default "side"; the saved object used to carry the old
  "top", so only `navChosen: true` - set whenever the person picks Top bar / Sidebar - keeps "top"). Sidebar only at
  ≥ 1024 px (`lg`); 768-1023 px always get the classic header + top nav row, phones the header + bottom bar (unchanged).
  `components/AppNav.tsx`: `Sidebar` (logo, groups main · Markets · Tools (folds, localStorage `cia-side-open-Tools`) ·
  Account · Admin, icons `Ico`, accent bar on the active row `.side-link`, collapse to icons = `appearance.sideCollapsed`,
  bottom: Theme switch light ↔ last dark theme (`cia-last-dark`) + Help & support mailto), desktop top bar `PageTitle`
  (title + one-line subtitle per path, not an h1), `LiveChip` (feed status, ticking clock, engine age from views/health),
  `AlertsBell` (`useLive().alerts`), `ProfileMenu` (initials, username, "Owner" / "Member · until <date>" from the
  users/{uid} listener the session already has; Settings, Alerts, Sign out). Admin group = `ADMIN_NAV` + Users (icon map
  has `/guardian`). App.tsx keeps NAV / ADMIN_NAV / TOOLS_NAV; sidebar groups memoised.
- **Home = Overview** (`pages/Dashboard.tsx` + `components/Overview.tsx`), only real data:
  row 1 BTC price (live ticker + 24h, sparkline = last 24 hourly closes) · Total market cap (`market_context.pulse`, else
  `context.market`; no cap history exists, so the line is BTC dominance 7d, labelled) · BTC 24h volatility (realised vol of
  the last 24 hourly log returns, annualised ×√8760; line = rolling 24h vol over 7 days; plus 24h range) · Market
  sentiment (4H `dashboard_4h.market_status` mood word + Fear & Greed gauge). Candles via `lib/klines.ts useKlines`
  (Binance futures klines, spot fallback, module cache shared by cards and chart: 1h × 200 = one request per 5 min,
  only while visible). Row 2 BTC chart (CandleChart lazy, 1H/4H/1D/1W, choice in `cia-home-chart-tf`) + "Market
  intelligence" = v2.16 briefing (mood chip, 1-2 sentence headline, 3 bullets, View details = full text). Row 3 Global
  market status (BTC, ETH, total cap, F&G, altcoin strength = `market_context.altseason`), Active signals
  (`track_record.live.signals` OPEN; Live % = `RecordDetails.liveOf().move`, no leverage, before fees; status rule
  `Overview.healthOf`: position of the price between the stop in force (0) and the next target (1): Healthy ≥ 0.5,
  Watch 0.25-0.5, At risk < 0.25 or beyond the stop; all targets hit = Healthy; pending = Waiting; rows open
  `RecordSheet`), Trade Guardian card (admin only, `views/guardian` via `/guardian`; renders nothing when missing).
  Row 4 Recent activity (record opens / closes, the member's alert events `/alert-events` = views/alerts_u_<uid>,
  briefing time) and Performance overview (`track_record.live.summary` win rate / total / profit factor, max drawdown
  from `live.curve`, 7-day toggle from `last_7d`; "Too early to judge: N closed since <date>" under 30).
  Below: the old Home (market line + Know why + quick actions on top as `OverviewHead`; Market overview TF tabs,
  My coins, then "More market detail" fold, `cia-home-detail`: regimes, top signals, sentiment, Market insights,
  forecasts, heatmap, opportunities, risks). Old `Polish.DashboardHero` removed.
- Reads: + `views/track_record` (1 per Home open) for everyone, + `views/guardian` for the admin; everything else was
  already subscribed (dashboard_4h, market_context, context, alerts_u, health). No new sockets. Price-driven parts
  subscribe themselves (`useTickerThrottled` 1 s, table rows memoised) so the page does not re-render on every tick.
- Preview: `dev/preview.tsx` mocks Binance klines (random walk ending at the sample price); `dev/seed.ts` has a
  `views/guardian` sample.
## v2.19 Trade Guardian (admin, RECOMMEND-ONLY; owner-approved 4 Nov 2026, branch `guardian-v219`)
- `services/guardian.py`, worker step `guardian` (after `hesper`) + `guardian_publish` (after `jobs`). Flag `GUARDIAN`
  (default on; `GUARDIAN=0` off). No migration flag (nothing one-time; `guardian_mirror_checked` is a plain setting).
  It NEVER changes a call: stop / targets / time limits run exactly as before; only the admin's Apply changes anything.
- Each tick (GitHub Actions: ~5 min, cannot reliably go lower) every OPEN + FILLED `signals` call (also after TP1): 1m
  candles of coins with open calls + BTC (provider `fetch_ohlcv(…,"1m")`, incremental SQLite cache `guardian_m1`, 3 h),
  15m ATR. Deterministic points (constants at the top of the module): adverse move 5/15/60 min in ATR (≤30), distance to
  the stop in force in R (`stop_in_force` = manage rules: admin stop, BE after TP1, TP1 after TP2; ≤25, halved after TP1),
  give-back after TP1 (≤25), BTC shock against (1m ≥0.6 % / 15m ≥1.5 %; not for BTC / PAXG; ≤20), 1m volatility ratio
  while moving against (≤15), own-TF analysis flipped (25) / grade lost (8), funding z ≥3 against (5, estimate; OI not
  used: 2-day lag). Severity <50 nothing, 50–74 TIGHTEN, ≥75 CLOSE. Proposed stop (`propose_stop`): tighter of 15-min
  1m extreme ± 0.1 ATR and price ∓ 1 ATR, ≥0.3 ATR from the price, ≥0.05 R tighter; validated (`stop_problem` ≥0.2 ATR,
  right side, tighter) and by `adjust.validate`. Stale (1m >3 min, BTC stale for alts, analysis older than
  `ANALYSIS_MAX_AGE_MS`, no ATR) → no recommendation, counted `skipped_stale`; 1m vs engine price >2 % → `skipped_price`.
- Gemini (`second_opinion`): numbers only in, {explanation 2–3 sentences, verdict agree|downgrade}; may lower one step
  (CLOSE→TIGHTEN, TIGHTEN→none = status `downgraded`), never raise; rejected when numbers not in the input / predictions /
  advice (`ai_acceptable`: briefing checks + `ADVICE_RE`) → rules + template. Respects `briefing.ai_room` reserve, ≤3 calls
  per tick. `ai.path` ai_agreed | ai_downgraded | rules_only | ai_rejected.
- Table `guardian_recs` (status live | applied | dismissed | expired | rejected | void | superseded | downgraded). Dedupe
  (`should_create`): one per call per rules level; escalation TIGHTEN→CLOSE supersedes; after expired / rejected / void /
  downgraded only when the band persisted `PERSIST_TICKS` (3) ticks; applied / dismissed block that level. Expiry 30 min
  (+10 min grace for a click made in time). Lost DB: rows restored once from `views/guardian`.
- Admin push (no uid, no broadcast; skipped if `ADMIN_EMAILS` empty) per new live recommendation; optional private
  Telegram DM only with env `GUARDIAN_TELEGRAM_CHAT` (refused if it equals the public channel). Never in `decisions`
  (member-readable `decisions_recent`).
- Apply = job `adjust_signal` with `guardian_id` (TIGHTEN: `stop` = the proposed level exactly; CLOSE: `action: close`):
  admin check, `request_problem` (wrong level / signal → refused, recommendation stays live), `revalidate` (expired, call
  closed / pending / changed after the recommendation, price too close) → marked rejected / expired; then exactly
  `adjust.apply` / `adjust.close` (bots, Hesper, member broadcast) → applied. Dismiss = job `guardian_dismiss` (admin only).
- Shadow (`shadow_outcome`, when the call closes): `tracking.evaluate_signal` with vs without the change at the
  recommendation time (applied ones: without = minus the applied adjustment), net R = (return − cost) / original risk %
  (funding ignored, same both sides). `scoreboard`: net / saved / cost, applied vs not, by level. Never writes `signals`.
- `views/guardian` (admin only in the rules; rules tests "guardian: …"): status, live, last 50 history, scoreboard,
  config; hash-dedup, `min_interval_s` `PUBLISH_EVERY_S` 240 (v2.21; was 1800, "Last check" looked late) → ≤≈288 writes/day; lean mode: only a new CLOSE. Reads: 0 per tick (1 once after a lost DB; 1 per Telegram
  DM if enabled). Page `/guardian` (`pages/Guardian.tsx`, Admin menu "Trade Guardian"), seed `dev/seed.ts guardian()`.
  Tests `tests/test_guardian.py`.
## Health command centre v2.19 (admin, 4 Nov 2026, branch `health-v219`, frontend only)
`pages/Health.tsx` rebuilt as a command centre (layout only; nothing dropped): KPI row (Engine LIVE/LATE/STALE + last cycle,
writes today vs lean point / 20,000 with bar, reads vs 50,000, open record calls + closed since restart → Results) ·
"System health" service tiles (dot ok / warn / down / off; tap opens + scrolls to the matching details): engine loop,
market data, futures data (funding map in `views/bots`), news & calendar (`views/news` generated_at / errors), Telegram
(`owner/telegram_status`), training, fail-safe checks, safety switch, database / lean, live prices; a "Trade Guardian"
tile linking `/guardian` appears only when `views/guardian` exists · open signals (top 5, Oldest / Newest, side bar) ·
data sources with freshness · models summary (active, edge, oldest, libraries) · demo bots (return since restart,
open / closed) · safeguards (safety switch + fail-safe lists). Collapsible details: database use, engine &
configuration, market data + candle series table, models table, recent errors (count badge). Not in any view yet
(so not shown): Gemini calls today, backup age, Hyperliquid history freshness. Preview seed: `views/bots`,
`owner/telegram_status`, `views/news.generated_at`.

## Audit Stage 1 fixes (24 Nov 2026, audit reports on branch `audit-v3`, docs/audit)
- Auto-trade: unknown / stale market-risk state → half size (`risk_state.practice_policy`, worker passes "UNKNOWN"); a
  member's daily start balance is recorded on the first run of the day even with no candidates.
- Risk disclosure page moved to `/risk-disclosure` (members' `/risk` = Risk page; signed-out `/risk` still shows the disclosure).
- Header "Data late" after 45 min (publish cadence 30 min). Tablet nav row wraps (no sideways page scroll at 768-1023 px).
- F-30 was a false finding: `isAdmin()` already goes through `signedIn()`, which requires `email_verified`.
- iPhone / iPad "page split in half" (owner, 24 Nov 2026): `.panel { position: relative }` came after the Tailwind
  utilities, so every `panel … fixed` element (NotifyPrompt "Turn on alerts?", UpdateNotice) became a normal flex item
  beside the page (root `div.flex`). Now `:where(.panel) { position: relative }` (zero specificity). Check any new
  fixed/absolute panel with the computed-position scan (class says fixed, computed position must be fixed).
- Coin page **AI opportunity analysis** (`components/OpportunityCard.tsx`, CSS `.opp-*` in observatory.css), right under
  the header: lean (forecast class), models agreeing (per_model votes, disagreeing names), calibrated chance, proven edge
  (`edge_confirmed`), evidence (signal reasons when the signal agrees, model drivers, same-direction timeframes, normal
  risk; ≤5), what would cancel it (stop / nearest support or resistance, bigger-trend conflict, warnings, high risk,
  volatility, US release < 24 h), footer (similar past calls admin only, models trained). Frontend only, explains, never
  decides. Preview seed `assetAnalysis()` (views/analysis_BTCUSDT_4h).
- Overview mood card turns 15M → 1H → 4H every 10 s (`Dashboard.useMoodRotation`, `MoodTfSwitch` `.mood-tf`; tap holds a
  timeframe, Auto resumes; paused on hover / hidden tab; +2 view listeners dashboard_15m / _1h).
- AI Intelligence page (owner's picks, 24 Nov 2026): Market map = Opportunity quadrant (`Command.Galaxy`: x = 24h move,
  y = P(up)−P(down) from the chosen TF's futures board, size = volume, colour = AI lean, labels skip collisions) ·
  Live signals radar kept · Journeys = level ladders (`CommandPlus.SignalLadders`, `.ld-*`) · BTC link map = Racing BTC
  (`Command.Universe`: 7-day hourly closes rebased to 0 %, correlation + beta chips, `.rb-*`) · Market heat kept ·
  Coin deep dive = trading card (`Command.Scan`, `.tc-*`) · background = drifting gold price lines (`components/PriceLines.tsx`,
  portal, `.pl-bg`, cards 80 % opaque on that page). Options mockups were scratch files only.
- **Cloudflare price-alert watcher** (owner, 24 Nov 2026): `chat-worker/src/watch.ts` runs every minute (wrangler cron, inside
  the `ViewStore` Durable Object: tables `wkv`, `wsent`, `wtok`), prices armed levels (Binance spot / MEXC futures-only) and
  sends FCM v1 pushes (same texts + tags as `watch.py`) with a SEND-ONLY service account `cia-alerts-sender` (GitHub secret
  `FCM_SENDER_KEY` → Worker secret by `chat-worker.yml`; role Firebase Cloud Messaging API Admin). The main Firebase key never
  leaves GitHub. Engine step `edge_watch` (`services/edge_watch.py`): armed list (open call levels × primed rules' phones,
  Hesper / Last Stand admin + `|m` member items) → `POST /watch/arm` when changed or every 30 min; `GET /watch/status`
  → setting `edge_watch_status`, sent keys merged into `watch_sent.json`, refused phones deleted from `push_tokens`.
  `push_tokens` read at most hourly (setting `edge_watch_tokens`). `watch.py` stays quiet while `cloud_healthy` (watcher
  ran < 6 min ago, armed < 45 min, no error). Armed list > 6 h old → watcher idles. `EDGE_WATCH=0` off. Tests `test_edge_watch.py`.
- Health fixes (owner, 24 Nov 2026): `data.quality.check_candles` judges only holes in the last 30 days (`RECENT_MS`,
  `recent_missing`) for a fresh series' status (silver's January MEXC holes no longer mark it DEGRADED);
  `worker.delisted_to_mexc` (in `sync_config`, every 6 h): a watchlist coin whose 1d candles stopped > 7 days ago (Binance
  delisted, e.g. XMR) moves to its MEXC perpetual via `add_futures_only` (old candles kept). Website: prices arriving over
  REST every 2 s count as live (`live.tsx`), sidebar says "Every 2 s". Cloud watcher prices: Binance refuses Cloudflare
  (403/451) → OKX spot tickers → MEXC spot (`price_tries` in status). AI check warnings (4h / 1d worse than base rates
  this week) are real model signals, not bugs. Engine rounds avg ~200 s, max ~300 s of the 240 s cycle (analyses ~130 s).
- Auto-trade + bots (owner, 24 Nov 2026): members' daily limit (`MAX_NEW_PER_DAY` 20) now counts only OPENED trades /
  limit orders (state `opened`; before, every skipped look counted and later signals were ignored silently - now logged
  "daily limit … reached"); a call skipped for a limit is looked at again after one candle (was 6). Defaults max_open 10,
  max_same_side 10 (`autopaper.DEFAULTS`, AutoTrade.tsx `DEF`); one-time `auto_limits_10_v31` raised every member's
  auto_paper doc to ≥10 / 10. Bots: `BotEngine.add_capital` tops every bot up to `BOT_CAPITAL` $30,000 once (state
  `deposited`, `deposits`; runs each sync so later bots too; books / open trades kept, risk % unchanged). Return % =
  equity / deposited; report curve shifts pre-deposit points by the deposit (continuous; P/L unchanged), buy & hold
  scaled; Bots page "Capital".
- Admin / Guardian "Close now" on bots (owner, 24 Nov 2026: closed calls still running on bots): `BotEngine.apply_close` now
  closes every bot position on the same coin + side + timeframe opened before the close (also from an earlier candle /
  the previous call - the old signal-candle match missed those); pending entries placed before it are cancelled.
  Worker step `bot_admin_closes` (`reconcile_admin_closes`) re-applies the last 3 days' admin closes each tick (idempotent).
- Version 3.1.0 everywhere (package.json → footer, Settings, APK name). Manual: 1d = demo bots, stale risk = half size, card.
- Telegram news: `post_news` sends only high-impact US releases ~30 min before (a few a week); briefings wait for the owner's
  approval while "Ask me before posting" is on. `quick_status.py` now reports the calendar (`news`).
- Model ablation study: `research-ablation.yml` (`python -m app.research ablation --group g1|g2|g3`) → `research-results/results/ablation-*.json`.

## Other features (where to look)
News & calendar `services/news.py` + `pages/News.tsx` · Radar `services/radar.py` + `pages/Radar.tsx` · Track
record / weekly report / achievements / wins_today `views.py` + `pages/Results.tsx`, `Report.tsx`,
`Achievements.tsx`, `components/WinsToday.tsx` · Telegram autopilot `services/telegram.py` (every win + daily/weekly/teaser as image cards from
`services/cards.py`, Pillow, Inter fonts + logo in `app/assets`) + `components/TelegramCard.tsx` · Live trading stream `frontend/src/lib/stream.ts` · Memberships
`services/membership.py`, `components/Membership.tsx` (prices 15/40/70/130 USDT, USDT only; Binance QR or MEXC UID 00183657; support email in
`config/membership`) · Manual `docs/manual/manual.md` → `python scripts/build_manual.py` (members only, no admin
instructions) · Promo video `frontend/public/demo.mp4` (70 s, original soundtrack).

Member menu: Home · Signals · Trade · News · Radar · Results · Community · Alerts · Settings. Owner extras: Weekly report,
Achievements, Health, Road to Rich, Trade Guardian, Users.

## 31 Oct 2026 features (branch `features-oct31`)
- Sign-in: Google or email + password (`lib/account.ts`, `components/AuthPanel.tsx`: sign in / create / forgot, "Check your
  inbox" with 60 s client resend limit). Unverified email accounts never reach Firestore (rules need `email_verified`).
  Needs the **Email/Password provider enabled in the Firebase console**. `users/{uid}.provider` = google | password.
- Usernames: optional; offered once to new accounts (`UsernameScreen`, "Later" skips, localStorage `ask-username-<uid>`), required
  only to post (Community composer shows `UsernameForm`). Existing members are never blocked. `usernames/{name}` = {uid, created_at} + `users/{uid}.username`
  in one batch (owner: `owner/profile.username`); reserved list kept in step between `account.ts` and the rules.
- Community `pages/Community.tsx`: `posts/{id}` {author_uid, username, text 1-500, created_at, admin?}, 20 per page; rules pace
  posts with `post_meta/{uid}.last` (≥30 s). Trade page: stable newest-first order (`format.byNewest`), memoized rows,
  `PositionDrawer`, pair names switch the chart; auto-trades carry `signal` (`autopaper.origin_of`). Signal log filters
  `components/LogFilters.tsx` (URL query). Privacy page removed (text in `docs/legal/privacy-policy.md`); app-shell footer
  has no links (`SiteFooter links={false}`).

## Testing
`cd backend && python -m pytest -q` in CI. In this sandbox pytest may be missing (PyPI blocked); run test functions
directly. Frontend type-check: `npx tsc --noEmit` (CI). UI preview without Firebase: `cd frontend && npx vite --config
dev/vite.preview.config.ts --port 5193`, `/?preview=admin|member|pending|signedout|unverified|nousername` (mocks in `dev/mocks`, data `dev/seed.ts`).

## V3 polish (owner, 24 Nov 2026)
Trade journal notes removed · Portfolio one 2-column grid · calls closed at market (time limit / admin) shown as "Win/Loss at
market" by result, never a separate "Time limit" line (`statusOf`, `resClass`, ResultsBoard buckets) · record Result cell:
one row of pills, one colour each (Live cyan `res-live`, Let it run violet `res-run`, Updated blue `res-upd`, admin orange
`res-admin`), facts "now · SL x% · TP1 y% · peak" · win card `.win-toast` (no confetti) · logo neurons blink green/red,
links flash as lightning (`Logo.tsx` MESH from make_logo.py seed 13; header uses LiveLogo too). Static logo / app icons:
neurons green/red (`make_logo.py`), maskable = flat #141519 full bleed (no inner square); app colours #111215 (manifest,
index.html, TWA template). Overview top = market mood card (`Dashboard` `.mood-card`: `OverviewHead` + `MarketStatus
embedded` + `TodayLine` | `OrbitDial`). Manual v3.1 (17 sections incl. "Market risk and Portfolio", Markets menu;
screenshots by scratch `v3/mshot.py` = member preview with tour hidden). Research: `research_exits.py` variants
h_x2 / h_x4 / no_limit (`hmult`) + `standard_verdict`; workflow input `variants`.
Share cards V3.1 (owner, 24 Nov: "rework all the shareable cards"): Telegram `cards.py` and website `luxCard.ts` = graphite,
IBM Plex Sans only (`assets/fonts/IBMPlexSans-*.ttf`, converted from @fontsource latin woff, OFL), flat green #0ecb81 / red
#f6465d figures (no glow / foil), neural mesh top-right (cyan links, green/red neurons), logo tile header + gold tag,
solid footer band with a gold rule (`FOOT_Y`, `luxFooter` uses the canvas height); content anchored above the footer;
"Win/Loss at market" labels. Achievements: neural hexagon badge (`Achievements.medal` / `Medal`, `.ach-tile`,
`.badge-neuron`). `components/TelegramButton.tsx` (tap twice to post, `telegramShare.postToTelegram`) on Weekly report,
each achievement and the poster.
Overview mood card dial = `Instruments.ThinkingSpectrum` (owner's pick "H", 24 Nov 2026; replaces `OrbitDial` there): one bar per
coin round the AI core, colour = `leanOf`, length = 0.15 + 0.5·|lean| + 0.35·score, breathing bars `.ts-bar`, cyan core pulses
`.ts-pulse`, gold ring with the Fear & Greed arc. Command page h1 now "AI Intelligence". Time-limit study 24 Nov
(`results/exits-latest.json`): h_x2 / h_x4 / no_limit all FAIL (bootstrap 61-67 %) → time limits unchanged.

## Ideas not done yet
Arabic (RTL) · smarter exits per coin · parallel training matrix · Binance daily metrics
(OI, long/short, taker) as features · iPhone App Store ($99/yr, owner decision) · real-money auto-trading (only after a proven record and a VARA check) ·
MetaTrader 5 link (owner, 16 Nov 2026: noted, NOT now - after testing / launch, only if members ask): view-only MT5
indicator that reads a small signal feed and draws entry / stop / TP1-3 / grade on the member's chart, never trades
(mind free-plan reads); MT5 auto-trading EA or MQL5 copy-trading = real orders → same rule as real-money auto-trading.
Broker crypto CFDs have other prices / spreads than Binance, so levels and results would not match the record.

## v2.21 notifications (4 Nov 2026, branch `notify-fix`)
- Telegram: `post_each_win` now every win after fees (TP1/TP2/TP3, net > 0); new `post_news` (default on): the
  high-impact US release heads-up (same items as the phone push, `news.due_notifications`) sent directly by
  `telegram.post_news` (never a draft). "Ask me before posting" (`approve_first`, default on) still holds wins /
  briefing in `owner/telegram_drafts` until the owner presses Post.
- Members: `worker.ensure_call_alerts` gives the admin (`alerts/auto_calls_owner`) and every active member
  (`alerts/auto_calls_<uid>`) one SIGNAL_UPDATES rule (every coin / timeframe: entry, TP1-3, close) once; settings
  `auto_call_alerts` remembers who got one, so a switched-off or deleted rule is never re-added.
- Results "let it run" (owner, 5 Nov 2026): `views.live_fields` adds `runner` {on, rr, target} for AI runner calls;
  `RecordDetails` shows "Let it run · 1:4", stop at TP2 after TP3 (`stopNow`), next target = final 1:rr (`liveOf`), the
  sheet's level notes ("nothing closes") and the final target row; runner rows' live figure = whole position (no 50/25/25).

## v2.22 (14 Nov 2026, owner-approved)
- **UI** (branch `ui-v222`, live): `components/PositionInfo.tsx` (`PositionGrid` Binance-style block: PNL (USDT), ROI,
  Realized PNL, Size, Margin, Leverage, Entry, Mark, Liq., TP/SL with "All targets"; `botFacts`) on Demo bots positions and
  the Hesper open trade; record sheet "Position (example)" (`RecordDetails.signalFacts`, example margin localStorage
  `cia-ref-margin`, default 100 USDT at the card's leverage; closed targets booked at their price, before fees);
  practice futures positions get `realized` (closes of that position − open fee − funding, `paperFutures.subscribe`).
  Signals page status filter (URL `status`): Active (default, hides closed) / Running / Waiting entry / Closed / All.
  VRVP on every `CandleChart` (`lib/vrvp.ts` series primitive, 48 rows over the visible candles, POC / VAH / VAL; switch
  remembered in localStorage `cia-vrvp`). No engine writes.
- **Engine combination** (branch `engine-v222`, `services/combo_gates.py`, live calls only in `analysis.analyze`): volume
  profile filter (POC/VAH just above a long or POC/VAL just below a short within 0.5 ATR, last 200 bars, flag "VOLUME
  WALL AHEAD"), fee filter (1h/4h stop < 1.5 %, "STOP TOO TIGHT FOR FEES"; 15m left out), same-side cap 8 running calls
  (all coins/TFs, filled only, "TOO MANY SAME-SIDE CALLS"). Env `VP_FILTER`, `FEE_FILTER_TFS`, `FEE_MIN_STOP_PCT`,
  `SAME_SIDE_CAP` (0 = off). Proof: `research_ideas.py` on branch `engine-ideas`, `research-results/results/combo-latest.json`
  (test −0.021R → +0.013R, max DD 130R → 31R, ~half the calls). Record not restarted. Tests `tests/test_combo_gates.py`.
- Live review: `python -m app.research review` (`research_review.py`, branch `review-nov14`): record as stored and
  re-assessed without admin decisions, by TF/side/coin/session, bots, Hesper, Guardian.
- **Admin Hold** (owner, 14 Nov 2026, `services/hold.py`, job `hold_signal`, admin only): within `HOLD_WINDOW_MIN` (15)
  of publication the admin withdraws a call: row MOVED from `signals` to `held_signals` (held_at/by/hold_note; never
  deleted), bots / Hesper `apply_close`, member broadcast "withdrawn", `analysis` gate "WITHDRAWN BY ADMIN" (no new call
  on that coin/TF while the held one would still run). `held_signals` followed by `update_signal_outcomes(table=...)`;
  `hold.scoreboard` → `views/guardian.held` → Guardian page "Hold scoreboard"; public `track_record.withdrawn` {count,
  window_min} → Results line ("N calls were withdrawn ... not counted"). UI: `SignalAdjust` Hold button + `HoldModal`.
## v2.22 live market data + market turn detector (admin, RECOMMEND-ONLY; owner, 14 Nov 2026, branch `market-data`)
- `services/market_data.py` (worker step `market_data`, hourly with the detector, `BUDGET_S` 35 s, OKX 5 req / 2 s): OKX public
  rubik statistics per watchlist coin OKX supports (`support-coin`, daily cache `mkt_okx_support`; BTC / ETH every run, the
  rest rotate via `mkt_data_cursor`): open interest + volume, taker buy / sell, long / short account ratio (hourly, only
  COMPLETED hours) -> SQLite `mkt_okx` (coin, kind, ts, value, `known_at`); recent liquidation orders -> `mkt_liq` (USD =
  sz x ctVal x bkPx); DefiLlama total stablecoin supply (daily, completed days) -> `mkt_daily`. No Firestore writes.
  ETF flows: no clean free JSON source -> not recorded. Status setting `mkt_data_status`.
- `services/turn_detector.py` (worker step `market_turn`): per coin, established 4h trend (EMA50 +- 0.3 ATR + slope, judged
  without the newest 3 bars; 4h and 1d must agree, else "range"); points for a turn against it: 4h swing break (<=30),
  1d swing break (20), 200-bar volume-profile value-area break (15), OKX 24 h taker ratio against the trend (<=15), price
  against the trend with OI +3 % (10), trend-side liquidations >= 3x the 7-day average (10), crowded funding z >= 2 (10).
  >= 50 "turning up/down", 25-49 "weakening", else "trend intact". Market = 0.5 BTC points + 0.5 breadth. Never changes a
  call; not proven to predict turns (test once weeks of OKX data exist - `known_at` makes that look-ahead free).
- `views/market_turn` (admin only in the rules + rules test "market turn: ..."): min 1800 s, `core` = market + coin states,
  skipped in lean mode -> <= ~48 writes/day, 0 engine reads. UI `components/MarketTurn.tsx`: Health ("Market turn" tile +
  card `hc-turn`) and Trade Guardian (compact card). Seed `dev/seed.ts marketTurn()`. Tests `tests/test_market_turn.py`.
- **Glass & crystal look** (owner, 14 Nov 2026, `index.css`): Midnight Gold lightened (ink 26 24 21, panel 37 34 30,
  raised 49 45 40); with Glass on (default) every theme gets translucent cards (`--panel-a` 0.62, blur 18px, saturate
  165 %), a top-left sheen (`--crystal-sheen`), a crystal edge (`--crystal-edge`, bright inset top line), sheen on tiles,
  buttons and bars, and two extra cool / accent background lights so the frosting picks up colour. Glass off = solid.
- **Hesper v2.23** (owner, 14 Nov 2026): "Stop run" (job `hesper_new_run`, now stop only) ends the run (record kept) and
  leaves the challenge idle (state `{"idle": True, ...}`, `run()` does nothing, view `idle`, `current` null); "Start new
  run" (job `hesper_start_run` {amount}, admin, 10–1,000,000 USDT) starts the next run with that amount
  (`Hesper.start_new`). Each run stores `start_balance` / `goal` = 10x start (milestone, `goal_of`); liquidation / bust
  still restart at once with the same amount. Members see the open trade's full PositionGrid with every target.

## v2.24 proof checks (admin, owner-approved 14 Nov 2026, branch `proof-v224`)
`services/proof_checks.py`. (1) **Filter check**: in `analysis.analyze` (live only) the call as formed (`pre_gate`: decision,
setup, grade, flags count) is kept; when a measured filter (`proof_checks.FLAGS`: bigger trend, edge, trade filters, costs,
stop too wide, VP / fee / same-side cap, paused TF, grade A only, call running, news) makes it NO TRADE, `log_rejected`
stores it in **`rejected_signals`** (signals columns + `reject_flag` / `reject_reason`; record's `_plan` with entry rules;
skipped while the record or the table has a call open there; check failures / Hold / safety pause / stale not logged).
Followed by worker step `rejected_outcomes` (`update_signal_outcomes(table=...)`). Never read by the record, bots,
Telegram, training or safety. (2) **AI check**: `calibration` scores live `predictions` per TF (3-class Brier vs base
rates of the 30 days before; last 7 d vs prior; reliability buckets; state ok / drift / no skill / overconfident / too
few, warnings). `tp1_check`: record calls now store payload `expect` {p_tp, expectancy_r} → TP1 expected vs reached.
`checks()` cached hourly in setting `proof_checks`, published as `views/guardian.checks` (no new docs, no reads).
UI `components/ProofChecks.tsx` (`FilterBoard`, `ModelCheck`) on Trade Guardian; Health tile "AI check". Tests
`tests/test_proof_checks.py`.

## v2.25 Performance Lab + Trade chart tools (owner, 14 Nov 2026, branch `lab-v225`)
- `services/perf_lab.py` (worker step `perf_lab`, every 2 h, setting `perf_lab_at`, skipped in lean mode) → ONE admin-only
  doc `views/perf_lab` (rules + rules test): record since `record_clause` in net R; calls with admin adjustments re-followed
  with the live rules only (`no_admin`, `admin`); splits by tf / side / grade / coin / session / entry / runner; weekday ×
  session `heat`; R `histogram`; `curve` (R + drawdown); `streaks`; losers in profit first; hold times; exits; `dots`
  (last 300 closed calls for the orbit); `proof` (proof_checks summary). 0 reads, ≤12 writes/day. Tests `tests/test_perf_lab.py`.
- Page `/lab` (`pages/Lab.tsx`, Admin menu "Performance Lab"): "observatory" look (`.xeno-panel`, `.xeno-sweep` in
  `index.css`, motion off under reduced motion): Orbit (each closed call a glowing dot on its timeframe ring, warn outline =
  admin changed), Pulse (equity), Spectrum (R histogram), "Where it works" split bars, Hive (hex weekday × session),
  Specimens. Seed `dev/seed.ts perfLab()`.
- Trade page chart (`TradeTerminal.ChartPanel`, AI mode): chips EMA / VWAP / Bollinger (browser `lib/ta.overlays`) and
  Structure / Trade plan (engine analysis of the coin; 1m/5m use 15m) via shared `lib/chartLevels.ts`; choice in
  localStorage `cia-trade-chart-tools` (default EMA, Structure, Trade plan). The coin page (`Asset.tsx`) keeps its own set.

## v2.26 chart tools everywhere + Overview layout (owner, 14 Nov 2026, branch `ui-v226`, frontend only)
- `components/ChartTools.tsx` (`useChartTools(symbol, tf, candles, on, fixed?)` + `ToolChips`): EMA / VWAP / Bollinger
  (browser `lib/ta`) and Structure / Trade plan (`lib/chartLevels`, engine analysis; 1m/5m → 15m, 1w → 3d; Replay passes
  the as-of analysis as `fixed`). Choice shared by all charts (localStorage `cia-chart-tools`). Used by the Trade chart,
  the Overview BTC chart and Replay; the coin page keeps its own toolbar.
- Overview desktop: rows 3-4 are two stacked columns (status · Guardian · performance | open calls · activity);
  "More market detail" columns: regime + top risks | top signals + opportunities | sentiment; heatmap fills its row
  (`.card-fill`). Guardian page shows `last_error` only if < 6 h old (amber).
- Observatory look (owner, 14 Nov 2026, `components/Xeno.tsx`): `CosmicBackdrop` (fixed starfield + nebula + slow orbit,
  z -1, mounted in `main.tsx`, fainter on light / glass off), `MarketRadar` (4H watchlist as radar blips inside the
  Overview "Market intelligence" card, `.ai-scan`), welcome page `HoloOrbit` behind the example ticket + `CyberHorizon`
  grid floor. Overview stacks end level (`.ov-stack`: last card fills). Motion off under reduced motion.
- v2.27 alien touches on every page (shared hooks, `index.css` "v2.27"): `PageHeader` title gets `AiGlyph` (orbit icon);
  header underline = beam with travelling glint; `.panel-hero` HUD corner brackets; `.ai-card` aura + scan line; card
  titles a signal diamond; empty states a mini radar; skeletons AI-tinted; active sidebar key glows + blip; primary
  buttons an occasional glint. Welcome page: `Constellation` (coins network with pulses), `SignalWave` dividers, final
  card with `HoloOrbit label={false}` around the logo + `CyberHorizon`. All motion off under reduced motion.
- Bots + Hesper visuals (owner, 14 Nov 2026, `Xeno.tsx`): Results → Demo bots opens with `FleetHero` (`Bots.tsx`):
  `FleetOrbit` (each bot a `BotDrone` saucer on its timeframe ring around the AI core, green/red by return, satellites =
  open positions), fleet tiles, `FleetPulse` (every bot's % return on one oscilloscope); bot cards are `ai-card` with a
  drone in the title; "How the bots work" is an ⓘ beside the heading. Hesper run card: `Mission` (log-scale voyage from
  the start world past 2x / 5x to the 10x world, craft at the live balance, liquidation black hole below).

## v2.28 logo (owner, 14 Nov 2026: "A original with the effects of C")
- `frontend/brand-source/make_logo.py` → `logo.svg` + `art.png` (the original artwork, cropped inside its frame, made
  round) set in a space tile: cyan core glow, gold ring + gold tick ring, dashed cyan ring, tilted cyan orbit + satellite,
  stars, violet nebula, gold rim. `render_logo_assets.cjs` (Playwright) rasterises it into `public/brand/logo-{96,192,384}`
  (.png palette + .webp via Pillow), `public/brand/logo-art-{192,384}.webp` (the round artwork), `public/icons/*`
  (maskable / Apple = full-bleed), `public/favicon.png`, `public/brand/og-image.png`, `backend/app/assets/logo.png`
  (Telegram cards); the manual and the APK use `icons/icon-512.png`.
- `components/Logo.tsx`: `LiveLogo` = the same layers drawn live (tick ring turns, dashed ring counter-turns, core pulses,
  radar sweep inside the artwork, satellite runs its orbit via SVG animateMotion, stars twinkle; `.logox-*` in index.css,
  off under reduced motion). `HeroLogo` (welcome hero + final card, sign-in, access, error / 404) and `LogoSpinner`
  (boot loader "Waking up the AI…" + `.boot-bar`) use it; header / static logos use the still images. Hesper `Mission`
  craft = the round artwork.
- Manual v2.29 (owner, 14 Nov 2026): updated for Overview, chart tools, Signals status filter, exchange-style positions,
  My signals alert, bot fleet, Hesper (open-ended, 10x milestone), withdrawn calls, the new WAIT reasons, record start
  4 Nov; new section 15 "Behind the scenes" with screenshots of the admin tools (Trade Guardian, Filter check, AI check,
  Performance Lab, Market turn, Health; captioned "examples with sample data, not results"; no admin instructions).
  Screenshots `docs/manual/img/*.jpg` (preview seed data, 1600 px JPEG); `build_manual.py` embeds `![alt](img/x.jpg)` as
  captioned figures (`.shot`).

## v2.30 "new signal" notification (owner, 14 Nov 2026: no notification when a signal was generated / a trade taken)
Cause: "My signals" (SIGNAL_UPDATES) knew only entry / TP / closed, and "entry" fires only when a pending limit fills
LATER; since v2.13 most calls are entered at the market price at publication, so nothing fired. `alerts.CALL_EVENTS` now
starts with **"new"** (every published call; type `NEW_SIGNAL`, push title "New signal"; message with grade, entry or
"waiting for entry", stop, TP1-3). One-time: `alerts.NEW_PRIMED_FLAG` marks calls already running as seen (no burst);
`worker.ensure_call_alerts` adds "new" to the existing auto "My signals" rules once (flag `auto_call_new_v230`, in
`MIGRATION_FLAGS`; local table updated too); `AUTO_CALL_EVENTS` includes it for new members. Alerts page: event chip
"New signal". Tests in `tests/test_growth_v216.py`.
- Hesper Challenge pushes (owner: "very important"): `Hesper.run` events (open, limit, fill, expired, new `tp` for a target
  hit on a still-open trade, close / liquidated with `pnl` + `balance`, run_end, goal_reached; each carries `run`) →
  `hesper.push_messages` (text `push_text`) → `sink.send_push` in the worker step `hesper_push`. Admin always (url `/rich`);
  active members too, one copy per uid (url `/results?tab=challenge`), only while `config/hesper.visibility == 'members'`
  (`worker.hesper_members`: one Firestore read, only on a tick with a challenge event). Tests `test_hesper_push.py`.

## v2.31 fast price watch (owner, 14 Nov 2026: "why do notifications need to wait for engine? cant we do it same time?")
`backend/app/watch.py`, run every 30 s by a background thread in `scripts/engine_loop.py` (also during ticks; env
`FAST_WATCH=0` turns it off). Opens the SQLite file read-only, prices the open calls' and Hesper's coins from
data-api.binance.vision (one batch request), and pushes at once when the price touches an entry (pending), TP1-3 or the
stop in force (admin stop, break-even after TP1, TP1 after TP2) — text "price touched TP1 … Confirmed at the 15-minute
candle close." Audience = owners of primed call rules wanting that event (skipped when `alert_marks` shows the engine
already sent it); Hesper = admin + setting `hesper_push_members` (refreshed by the tick ≤ every 30 min). Already sent:
`backend/data/watch_sent.json` (7 days); status `watch_status.json` → Health `engine.watch_*`. The engine's confirmed push
uses the same tag (`<call id>-<event>`, `hesper-<run>-<type>-<coin>-<tp>`) so the phone replaces the early one. Never
changes the record, bots, Hesper or Firestore. Tests `tests/test_watch.py`.

## v2.32 bStocks removed (owner, 14 Nov 2026: MSTRB not on MEXC / not findable on Binance; "after they complete their running trades")
`analysis.RETIRING_COINS` (env `RETIRING_COINS`, default MSTRB/USDT, SPCXB/USDT = Binance bStocks, tokenized shares, spot
only): live calls → NO TRADE "COIN BEING REMOVED" (in `proof_checks.SKIP_FLAGS`). `worker.retire_coins` (in
`sync_config`, before `wanted`) removes each from `config/watchlist` once `coin_busy` is false (no OPEN record call incl.
pending, no bot position/order, no Hesper trade/order); flag `retire_bstocks_v232` (in `MIGRATION_FLAGS`) when all are
gone — afterwards the gate is off, so the admin may re-add them. MEXC's "MSTR" is a different product (other price).
Tests `tests/test_retire_v232.py`.

## v2.33 coin scorecard + coin study (owner, 14 Nov 2026, branch `coins-v233`)
- `services/coin_scorecard.py` → `views/radar.scorecard` (built in the hourly radar step): each watchlist coin from the real
  record (`record_clause`, net, last 30 days or since the record start; per coin from `added_at`): calls, closed, wins, avg /
  total net %, open, blocked (`rejected_signals`). Category best / working (≥3 closed, avg > 0; best = win rate ≥ 50 %),
  losing (≥4 closed, avg < 0), quiet (no public call, ≥7 days watched), early. `suggest_remove` = quiet, or losing with
  win rate < 40 % over ≥6 closed; never pinned coins. Nothing removed automatically. UI `components/CoinScorecard.tsx` on
  Radar ("Your coins: how their signals did"; admin "Suggested to remove" with an inline confirm → `DELETE /watchlist/:x`).
  Tests `tests/test_coin_scorecard.py`; seed `views/radar.scorecard`.
- Coin study `app/research_coins.py` (`python -m app.research coin-candidate --symbols X/USDT` | `coin-baseline`), workflow
  `research-coins.yml` (matrix, one job per candidate + baseline, read-only state copy): listings (Binance spot / USD-M
  futures via data.binance.vision daily files, MEXC spot / futures APIs), candles, `training.train_one` on 15m/1h/4h,
  `research_engine.evaluate` test split (net R). Results `research-results/results/coins-*.json`.
- Study results 14 Nov (`results/coins-20261114*.json`, aggregates in `backend/app/assets/coin_study.json`, read by
  `coin_scorecard.load_study`): current coins −0.044R/trade on the test split (1250 trades). Candidates (fresh models):
  HBAR +0.19R (81 trades), SHIB +0.09 (45) = "add" (≥0.05R, ≥30 trades, Binance + MEXC futures); ETC +0.33 / APT +0.19 /
  BONK +0.07 / SEI +0.06 (<30 trades) = "promising"; FIL +0.08 no MEXC futures; OP −0.47, ARB −0.29 avoid. Watchlist
  coins with a past test ≤ −0.15R over ≥30 trades (and no positive live record) are also suggested for removal
  (UNI −0.20R/74, ZEC −0.19/31, NEAR −0.27/31, LTC −0.16/42, XLM). Re-run `research-coins.yml` and refresh the JSON to update.

## v2.34 News visuals (owner, 14 Nov 2026, branch `news-v234`, frontend only)
`components/NewsViz.tsx` (real data, observatory look, `index.css` "v2.34", motion off under reduced motion):
`Intercept` (top of News) = every headline of the last 24 h as a glowing packet arriving at a receiver dish (x = time,
lane = source, newest pulses; hover/focus shows the title, links open the story), the news-mood series as the carrier
wave; drawn 1:1 at the measured width (`useWidth`, ResizeObserver) so dots never stretch; the dish is its own square SVG
(hidden < 360 px). `OrbitTrack` (top of the calendar card) = next 7 days, high-impact releases as red worlds (next one
pulses), medium as amber, dark bands = the news-guard pause (45 min before → 30 min after). Lead headline `.news-lead` tint.
- Layout (owner: "one is too long one is short"): headlines (lead + 9, "Show N more", footer pinned) | right stack =
  calendar + `CoinConstellation` (coins mentioned as stars around the AI core, size = headlines, tap = filter; the coin
  filter state lives in `News`, phones scroll to the headlines) + `NewsSpectrum` (headlines per hour, 24 h, busiest
  hour gold; `flex-1` so both columns end level).
- v2.36 (owner): News overview cells get visuals: `ReleaseDial` (full ring = next 7 days, now at the top, gold arc = time
  to wait, red world = the release, dark arc = the signal-pause window, countdown inside) and `SignalBeacon` (running =
  gold radar sweep + green blip; paused = red rings pulse, "Resumes in …" from `risk_now.ts` + 30 min; else "Next pause
  in …" = next high-impact − 45 min). Share cards v2.35 (`cards.py`, `cardCanvas.ts`): gold-black kept, gold dust stars,
  faint gold orbit, gold HUD corners, orbit rings round the hero, context tag (`_base(title, tag)`, `header(…, tagText)`).

## v2.37 premium share images (owner, 14 Nov 2026: "a premium look that attracts users")
`frontend/src/lib/luxCard.ts` (weekly report post + story, achievement badge + poster, Hesper card; Telegram cards keep
`cards.py`): warm black with a diagonal gold light, fine gold grain, the round logo artwork as a faint sepia watermark,
gold-foil frame with diamonds, brand line with spaced name + site and a foil-outlined tag, Sora figures filled with a
metallic gold gradient (`foil`; losses stay plain red), left-aligned editorial layout, `curveChart` (week's running total /
Hesper balance, log), `statRow` hairline stats, ledger rows with hairlines, `luxFooter` foil CTA. `views.weekly_report`
adds `curve` (running total in closing order, ROI when every trade has one, else price; ≤61 points) + `curve_basis`.

## v2.38 fixes (owner, 15 Nov 2026: demo bots not loading on some phones; Telegram + achievement cards still old)
- Demo bots: each bot's equity chart mounts only near the screen (`components/LazyMount.tsx`, IntersectionObserver) - the
  page created ~40 canvases at once and blanked low-memory phones; `views/bots` is published slimmed
  (`BotEngine.slim`: latest 60 trades, ≤300 curve points per bot; was ~390 KB). Stats unchanged (computed on everything).
- Telegram cards (`cards.py`) now use the premium look of the website's share images (`_background`, `_frame`, Sora
  `assets/fonts/Sora.ttf` (OFL) via `_s`, `_foil_text`, spaced brand line, foil tag, gain figures in foil, losses red,
  `assets/logo-art.png` watermark). Drafts keep their recipe (`add_draft(..., card)` → item `card`), and `post_draft`
  redraws the card in the current design when the owner posts it (old drafts without a recipe post their stored image).
- Achievements page tiles: SVG `Medal` (foil ring, tick ring, orbit) + `.foil-text` values + `.lux-tile`.
- `luxCard.ts` polyfills canvas `roundRect` (Chrome < 99 / Safari < 16 could not draw the share images).

## v2.39 (owner, 15 Nov 2026)
- Demo bots on Z Fold 4 still not loading: the live data renders fine (UI probe `ui-probe.yml` + `scripts/ui_probe*.{py,cjs}`:
  real views copied into `frontend/dev/live/*.json` on the runner only (gitignored; `seed.ts liveView`), Playwright at
  Fold / phone sizes, errors only → `reports/ui-probe.json`). Cause taken as GPU load: the page is wrapped in `.fx-lite`
  (no backdrop blur, no scan line, no orbit / blip / glint animation on touch screens), the fleet SVG blur filters
  (`fl-glow`, `fp-glow`) are gone, and the fleet picture + each bot card sit in `SafePart` error boundaries.
- Guard study `python -m app.research guard15` (`research_guard15.py`, workflow `research-guard15.yml`, results
  `research-results/results/guard15-*.json`; `series_policy.decide(htf_check=False)` research switch). 15 Nov: live since
  the record start 15m published 12 closed +0.79R avg; blocked 26 (20 closed) +0.28R: GRADE A ONLY 9 closed, 89 % won,
  +0.74R; FILTERED (AI trade filter) −0.23R; same-side cap −0.44R; costs / VP 1 each. Replay test split: allowing grade B
  on 15m adds 87 calls at +0.088R (56 % won), all timeframes −0.0065R → +0.0185R, drawdown 37R → 28R; bigger-trend / VP
  blocked 1 call each (both losers); cap blocked 9 (+0.18R) but drawdown 37R → 65R without it.

## v2.40 15m grades A+B (owner, 15 Nov 2026, after the guard15 study)
`analysis.A_ONLY_TFS` "1h,1d,3d": 15m grade-B calls are public and counted (record not restarted; 15m leverage policy
B = 75 %). The 15m bot `futures-signal-ab-15m` stays grade A (`worker._policy_bot` keeps 15m bots at A). Signals 15m tab
note removed. Other guards unchanged.
- Exit study `python -m app.research exits` (`research_exits.py`, workflow `research-exits.yml` on branch `exits-v240`,
  results `research-results/results/exits-*.json`, 15 Nov): early break-even at +0.5R / +0.7R, lock +0.3R at +0.7R,
  close on give-back, TP1 0.7R / 0.8R vs the live exits on the same out-of-sample calls (15m/1h/4h). None beat the live
  exits overall on both halves; 4h worse with nearly all; 15m TP1 0.8R slightly better (+0.005R vs −0.028R test; small).
  Live exits unchanged. Owner-approved trial: bot `futures-test-tp08-15m` (`bots.TEST_TP08_15M`, grade A, TP1 at
  `tp1_r` 0.8R from its own entry, otherwise = the 15m signal bot), added once (flag `test_tp08_v240`; env
  `TEST_BOT_TP08=0` skips it - tests/conftest.py does). Compare its book with `futures-signal-ab-15m` after ~2 weeks.

## v2.41 lively profit / loss lines (owner, 15 Nov 2026)
Every P/L curve is green above its baseline and red below, with a soft matching glow fill (`components/PnlGradients.tsx`,
userSpaceOnUse gradients split at the baseline, no SVG filters): Demo bots `FleetPulse` (+ end dots and latest % per
bot, lines draw in once: `.fp-live .fp-line` in index.css) and each bot's equity (`LineChart` series `baseline` =
lightweight-charts baseline series, dotted "start" line, end marker), Track record `Curve`, Overview performance
`Sparkline split={0}`, Hesper `BalanceCurve` (baseline = run start), Lab `Pulse` (filter removed), Backtest strategy line.

## v2.42 15m back to grade A + lenient Guardian on 15m (owner, 16 Nov 2026)
15m grade B (v2.40) lost live → `analysis.A_ONLY_TFS` "15m,1h,1d,3d" again. Owner (testing mode, 5 free test members):
the stopped test is left out of the record - setting `record_excludes` [{timeframe 15m, grade B, from 15 Nov 12:00Z, to
the migration time}] (flag `exclude_15m_b_v242`), applied in `views.record_clause` (json_extract payload grade), and
DISCLOSED on Results with its own figures (`track_record.excluded_tests`: calls, won, lost, total net, open). Rows are
never deleted; they stay in the Signal log. Test `tests/test_exclude_v242.py`.
Trade Guardian on 15m only: TIGHTEN ≥ 65, CLOSE ≥ 90 (`guardian.TF_BANDS`, env `GUARDIAN_15M_TIGHTEN_AT/_CLOSE_AT`);
other timeframes 50 / 75.

## v2.43 radar moving on phones + news impact after a release (owner, 16 Nov 2026)
- Demo bots radar sweep moves again on touch screens (`.fx-lite .xeno-sweep` 12 s, transform only); blips / glint stay off.
- News: after a high-impact release (`news.after_release`, in `news_view` with the engine's BTC 15m candles): surprise
  reading when the calendar has the actual (`SURPRISE` rules: hot inflation / strong economy / higher rate = usually
  bearish, weaker jobs = usually bullish; else "Why it matters" from `EXPLAIN`) + BTC's real reaction (release candle open
  → close 1 h / 4 h later; verdict bullish / bearish ≥ ±0.3 %, else calm; "moved against the usual reading" note).
  Calendar rows `after`, view `last_high` (≤ 12 h). UI `News.ImpactNote`: Overview "Just out" block, released High items
  stay in the list 12 h ("out N ago"). Tests `tests/test_news_after_v243.py`.

## v2.44 premium upgrade (owner, 16 Nov 2026, branch `premium-v244`; frontend only, real data, no new Firestore docs)
`components/Premium.tsx` (+ CSS "v2.44" in index.css): `TradeProgress` (signal card: stop → entry → TP1-3 track, live
price dot, filled won / lost part, R from entry), `WhyChips` (grade / trend / AI lean / reward from the card's own row),
`ProofWall` (Track record: Dubai-day calendar of green / red days from the record rows, monthly bars, best / worst week,
trust strip), `Ring`, `Burst` (CSS gold burst), `ResultTicker` (latest closed calls, wins and losses), `FirstWeek` +
`markVisited / wasVisited / useMarkVisited` (localStorage `cia-fw-*`, guide hidden key `cia-firstweek-<uid>`).
`components/ShareSignal.tsx`: signal share image 1080×1350 (luxCard kit) = teaser only (coin, side, TF, grade, move since
entry) - never entry / stop / targets; phone share sheet or download. `components/CoinPassport.tsx` (coin page): our
record on the coin (`views/radar.scorecard`), AI lean strip on the six `/futures` boards, nearest support / resistance
ladder. `components/TodayPulse.tsx` (Home hero): open-signal health ring (`Overview.healthOf`), closed today, ticker;
`FirstWeekGuide` (members, first 14 days from `approved_at`/`requested_at`: alerts, signals, practice, Telegram).
`components/PlanCards.tsx` (Landing + Membership): foil "Best value" card, savings from the monthly price, included list.
Landing: trust strip, FAQ +3 (payment, renewing early, free Telegram). Trade page: practice win toast + burst + win streak.

## v2.45 Command Centre (owner, 16 Nov 2026; an extra page, nothing else changed)
`pages/Command.tsx`, route `/command`, nav "Command Centre" in the Markets group (`App.COMMAND`, sidebar / More / top bar;
icon + title in `AppNav`). Real data only: Crypto galaxy (watchlist from `views/dashboard_4h`: orbit tier = 24h volume
rank, planet size = volume, colour = live 24h change, gold dashed ring = OPEN record call; phones use a tighter
geometry `useNarrow`), Opportunity radar (six `/futures` boards: slice = timeframe, distance = grade + |AI lean|, max 5
per slice, unlabeled grey = AI leaning without a call; no confidence shown), Intelligence core (4H mood, coin trend /
regime, AI up/down, 4H call + grade, decision_basis / news / flags, engine age from `views/health`), Market universe
(BTC hub, 5 largest coins: line width = 7-day hourly-return correlation from public Binance klines in the browser,
7-day change; breadth, alt strength), Mission control (live prices socket, engine age, models, market feed, writes vs
free limit, error count - from `views/health`, never simulated), Deep-space scan (picked coin: dashboard row RSI / ADX /
trend / volatility, ticker volume + spread, analysis 4H levels, 4H call, AI note → `/asset`). CSS "v2.45" (`.cc-*`).
Concept canvas (sample data) = Design artifact "Command Centre concept". Ideas: AI chat for members (Cloudflare Worker
free + separate Gemini key, reads only on-page data, member sign-in check, daily cap) - owner: later.

## v2.46 (owner, 16 Nov 2026)
- Practice-win toast (`TradeTerminal`): own 2.8 s timer (was reset by price updates and never closed), `cheer-life`
  pop / hold / float-away animation, bigger `Burst big`, tap to close.
- MSTR/USDT: Binance USDⓈ-M stock perpetual (Strategy) added like gold - `TradeTerminal.FUT_ONLY` {XAUT GOLD, MSTR STOCK},
  shown on the Futures tab when `listedPairs().fut` has it: live chart, order book, demo trading; no AI signals (engine is
  spot-only); `paperFutures.MMR_TIERS.MSTR` 2.5 %.
- `components/CommandPlus.tsx` on Command Centre: `SignalJourneys` (OPEN record calls: stop → entry → TP1-3 track,
  targets lit when hit, stop in force mark, live craft, R), `HeatGlobe` (sun-lit globe, Tokyo / Dubai / London / New York
  stock sessions lit while open, BTC last-hour volume vs 48 h from public klines, next US release from views/news),
  `CoinCompare` (up to 3 coins: 7-day lines from public klines, trend / AI lean / volatility / RSI from dashboard_4h,
  our record from views/radar - read only once the panel is used). Trade page: `PracticeBadges` (first win, 10 trades,
  5-win streak, +10 % account, 20 trades without liquidation) from the practice account already open. Firebase: + views/news
  on Command Centre (1 read), + views/radar only on use; everything else already loaded or public Binance data.
- Command Centre redesign (owner: "match the concept, more attractive"): Opportunity radar = live calls only (3 strongest
  per timeframe drawn on the slice centre line, label outside the dot with a panel-colour outline `.rd-label`, lit slice
  where a timeframe has calls, 5° instrument tick ring, gold centre, top 4 calls as chips `.rd-chip` below). Market
  universe = solar system: BTC gold sun (7-day % inside), 5 biggest coins on elliptic orbits - closer orbit + thicker
  flowing beam (`.un-flow`) = higher 7-day hourly correlation with BTC (% shown), planet size = 7-day move.


## v2.47 (owner, 16 Nov 2026)
- Command Centre timeframe switch (`cc-tfbar`, Segmented 15M-3D, remembered `cia-cc-tf`): galaxy (`views/dashboard_<tf>`,
  ring = OPEN record call on that timeframe), AI core, breadth, deep-space scan (analysis + call of that timeframe) follow
  it; the radar keeps all six slices and outlines the chosen one. 1 read per switch (the dashboard view).
- Radar page `components/RadarScope.tsx` (top of /radar, real radar look, gold phosphor): views/radar picks (gold) +
  extended (amber) as contacts; BTC centre; range = 7-day outperformance vs BTC (sqrt scale, rings +5/+15/+30/+50 %);
  bearing fixed per coin (hash); dot size = volume surge; CSS conic sweep `.scope-sweep` (6 s) with afterglow, each blip
  `.scope-ping` delayed by its bearing so it lights as the sweep passes; 3° tick ring + bearings; readout (contacts,
  sweep, last scan) + contact list (BRG / VOL / 30d / 7d) → scrolls to the pick card (`#pick-<SYM>`). No extra data.
- v2.48 MSTR findable (owner, 17 Nov 2026): coin searches (Home "My coins", Scanner) are spot-only, so MSTR never showed.
  `binance.searchFuturesOnly` (USDⓈ-M perps with no spot pair) + `components/FutOnlyHits.tsx` under both search boxes:
  "Futures only … open in Trade ›" → `/paper?market=futures&symbol=X/USDT`. Trade pair menu: search box, futures-only
  pairs (`FUT_ONLY`) also on the Spot tab (tap switches to Futures), shown even when the listing check fails.
- v2.49 MSTR/USDT AI signals (owner, 17 Nov 2026: "we want to have it on signals"): MSTR has no Binance spot pair and
  Binance futures is blocked on the runners, so `data/futures_only.py` (`FUT_ONLY` {"MSTR/USDT": "MSTRSTOCK_USDT"},
  `MexcFutures`) serves its candles / ticker / book / trades from MEXC futures public REST inside `BinancePublicProvider`
  (same shapes; 12h / 3d built from 4h / 1d, epoch-aligned; empty windows before listing skipped). `search_markets`
  lists it; `watch.py` prices it from MEXC. Added once to the watchlist (flag `mstr_v249`, env `ADD_MSTR=0` in tests).
  Signals only where its nightly models prove an edge, like every coin; no crowd/funding features (not on Hyperliquid).
  Frontend: `binance.isFutOnly` (`FUT_ONLY_PAIRS`) routes charts / book to USDⓈ-M futures and keeps it out of spot
  batches and streams; Asset page streams futures; Trade "learning" note until its first analysis. Probe
  `mstr-probe.yml` → `reports/mstr-probe.json`. Prices can differ from Binance MSTRUSDT by a few cents.
- v2.50 (owner, 17 Nov 2026): premium top bar (`tb-*` in index.css: gold hairline `.tb-premium`, `LiveChip` = market
  clock capsule with gold seconds + date + engine age, `compact` on phones via `StatusPill`; ringed avatar `.tb-avatar`,
  "Member · N days left"). Results Proof wall: the day calendar is replaced by `DailyBars` (Premium.tsx: last 14-30 Dubai
  days, green/red day bars + gold running total, hover/tap details). `bots.SCORECARD_IDS` / `Bots.tsx SCORECARD` = all
  public timeframes (15m, 1h, 4h, 12h, 1d, 3d), not only 1h / 4h.
- v2.51 (owner, 17 Nov 2026): Results track record redesigned (`components/ResultsBoard.tsx`, no line/bar charts: period
  switch all / last 7 days, win-rate ring + won/lost/open, facts incl. best/worst week; "How the signals ended" stacked
  bar + outcome table; "Recent form" tiles of the last 20 closed + month totals). `ProofWall` / `Curve` no longer on the
  page (compact hero unchanged). Light theme "Ivory" is now cream (ink 240 235 223, panel 250 246 237, no pure white).
  Alternate row shading: `main table tbody tr:nth-child(even)`, `main .divide-y > *:nth-child(even)`, `.zebra`.
- v2.52 audit step 1 (owner, 17 Nov 2026; audit doc "Crypto Intelligence AI — Audit v2.51"): Firestore on-device cache
  (`lib/firebase.ts` `persistentLocalCache` + multi-tab; `dropLocalCache` on sign-out and once per account when the role
  becomes expired / blocked, flag localStorage `cia-cache-wiped-<uid>-<role>`; `session.watchRole` ignores a cached
  "no record" so an offline start never creates a record). Background pause: `lib/awake.ts` `usePageAwake` (hidden ≥ 60 s →
  `useApi` listeners and the `views/meta` listener detach; shown data kept; re-attach on return). Firebase chunk +24 KB gz
  (cache code). Icons / og-image recompressed (libimagequant, stored truecolor, ~2x smaller). Removed dead `ProofWall`,
  `DailyBars`, `FuturesPaper.tsx` and their CSS. PyTorch install kept in engine / train: 7 active 15m bundles still hold
  LSTM / GRU / Transformer members (loading them needs torch) - skip it once those retrain without deep models.
- Model value study `python -m app.research models-value` (`research_models.py`, workflow `research-models.yml`, results
  `research-results/results/models-value-*.json`, 17 Nov: 233 active series): Random Forest best in 154 series, skill > 0 in
  70 %, mean weight 0.41; ARIMA skill < 0 in 91 % of series (weight 0.08 in 80); technical rules < 0 in 79 %; boosted trees /
  logistic positive on 15m but strongly negative on 12h / 1d / 3d. Ensemble skill > 0 in 91 % (15m), 84 % (1h), 74 % (4h),
  33 % (12h), 14 % (1d), 4 % (3d); calibration error 1-2.5 % (15m-4h) vs 4-10 % (12h-3d). Nothing changed live.
- v2.53 (owner, 17 Nov 2026): light theme "Ivory" softened (low glare: ink 222 216 202, panel 234 229 217, raised 216 209 193,
  text 38 34 28; bull / bear / warn / accent deepened, all ≥ 4.4:1 on raised; glass sheen / edge / input dimmed).
  Command Centre "Market heat" = `components/MarketGlobe.tsx` (lazy): real Earth (Natural Earth 1:110m land via
  world-atlas → `src/data/land110.json`, dynamic import) on a canvas with `d3-geo` orthographic, turns 6°/s (~20 fps, only
  on screen / tab visible, still under reduced motion), drag to spin, night side from the real sun, TSE / DFM / LSE / NYSE
  glow while open (UTC winter hours, weekdays). Insights: exchange status + countdown, BTC change and volume share per
  session (Asia 0-8, Europe 8-14, US 14-21, Late US 21-24 UTC) over the last 24 closed 1h candles, hourly volume heat,
  last hour vs 48 h, next high-impact US release with countdown. Old `HeatGlobe` removed. No Firestore reads.
- Model-set study `python -m app.research modelset --timeframes X` (`research_modelset.py`, workflow `research-modelset.yml`,
  one job per timeframe on branch `models-v253`, results `research-results/results/modelset-<tf>-*.json`): retrain each coin
  as control (all models) / no_arima / rf_only, judge on the test split (net R), series bootstrap vs control.
- v2.54 alignment pass (owner, 17 Nov 2026: "cards not aligned"): Health = KPI row · System health / Open signals / Data
  sources · Models / Demo bots / Safeguards · Market turn (full width) · details; service tiles `auto-rows-fr`, line clamped
  to 2, an odd last tile spans the row. CSS `.grid-even` (cards fill their grid cell) and `.ov-stack` last-card fill also for
  wrapped cards; Settings columns use `ov-stack`, paired grids stretch; Users prices / limits `grid-even`; Report image +
  side cards (`ov-stack`); Signals coin list sticky beside the long signal card on computers (scrolls inside). Check script:
  scratchpad `align.js` (uneven bottoms / unfilled rows per page).
- v2.55 (owner, 17-18 Nov 2026, branch `redesign-v255`): Health = status banner (`.hc-banner`, meters, service chips) +
  flowing cards (`.hc-flow`). Results: only a period switch added (since start / Today / This week / Last 7 days /
  Last 30 days, `ResultsBoard.periodStart`, viewer's local time; "since start" = the same live figures; owner: do not
  redesign Results). Command Centre order: galaxy alone (wide orbits `KX`) · Intelligence core + Mission control ·
  radar + universe · signal journeys (slim lanes `.sj-*`, comet, flaring targets) + Coin vs coin · Market heat ·
  Deep-space scan (unchanged). Live prices: every trade on every device (`live.LITE` only with localStorage `cia-live-lite`=1);
  `connected` = spot OR futures stream delivered < 10 s ago (`futLive`). Health cards = two level stacks (`.hc-col`).
- **v2.56 THE INTELLIGENCE OBSERVATORY** (owner brief, 18 Nov 2026, branch `obs-v256`, frontend only): design system in
  `frontend/src/styles/observatory.css` (loaded after index.css, wins over older passes): deep-space tokens for theme id
  "gold" (now named "Observatory"), Geist for text and numbers (Sora for titles), obsidian cards (`--lift`, hairline,
  no card blur on phones), the "horizon" (gold→blue line) under the top bar / page titles / lead cards, gold only for
  active / primary / key figures, AI = electric blue edge. Removed v2.27 glints (title glyph, diamonds, HUD corners,
  button glint, AI scan line). Sidebar `SideStatus`; top bar compact title. Pages: Home = Intelligence Deck
  (`components/Deck.tsx` `MarketDial`, `OpportunityBoard`; live lanes = `CommandPlus.SignalJourneys`); Signals tickets
  (direction light, AI reason `.sc-reason`, age, coin rail `.sig-pick`, glowing `ptrack`); Command Centre `MissionStrip`,
  galaxy constellations / orbit lights / hologram `.cc-holo`; charts: faint grid, gold dashed crosshair, Geist
  (`chartColors` gridV/cross/crossBg); `TabStrip` = `.obs-tabs`; `kit.TickFlash` live price flash; coin page planet header.
  Batch 5: Results outcome pills `.res-pill` + row edges `.res-row-*` + form stats `.rb-formstats`; Trade `.obs-buy/.obs-sell`;
  Community feed + rail (practice leaders from `views/leaderboard`, posting limits). Hesper Challenge page layout untouched
  (owner likes it; only shared colours apply). Live 18 Nov 2026.
- **v2.57 no ARIMA on 12h** (owner, 18 Nov 2026, after the model-set study `results/modelset-*-latest.json`):
  `settings.model_exclude` (env `MODEL_EXCLUDE`, default "12h:arima"; "" = every model everywhere) → `models.default_models(fast,
  timeframe)` used by `trainer.train_bundle` and `worker._missing_models(summary, tf)` (so 12h bundles without ARIMA are not
  retrained again and again). Study: 12h no-ARIMA +0.090R vs +0.009R/trade, better in 99% of resamples, DD 66R vs 76R;
  15m without ARIMA clearly worse (0.00R vs +0.07R) → kept; 1h/4h/1d/3d no clear difference → unchanged. Live 12h models
  switch at their next nightly retrain. Tests `tests/test_model_exclude_v257.py`.
- **v2.58 logo planet** (owner, 18 Nov 2026): Command Centre galaxy centre = `Command.LogoPlanet` (the round logo artwork
  `/brand/logo-art-384.webp` clipped to a sphere, light from the upper left `lp-shade`, breathing gold atmosphere `.lp-atmo`,
  tilted ring behind + in front, blue moon on the ring via SVG animateMotion, skipped under reduced motion). Live.
- **v2.59 UX round** (owner, 18 Nov 2026, live): Signals card details fold (`.sc-more`, localStorage `cia-sc-details`), coin
  rail phones only; Home "More market detail" without repeated opportunities / F&G gauge ("Market context" + Top risks |
  regime); sidebar Admin folds (`NavGroup.icon`, count when closed); `TickerTape` only on `/`, `/signals`, `/paper`
  (`App.TAPE_PATHS`); top bar `PriceChips` BTC/ETH ≥ 1400 px (socket, no reads); phone theme switch in the More sheet;
  coin page dossier (`.asset-dossier`: chart + report | trade call, report joins the side when no call, chart height
  460-760 follows the side column; missing analysis = `.asset-wait` line).
- **v2.60** (owner, 18 Nov 2026, live): computers with the sidebar show the page title in the top bar (`AppNav.PageTitle`
  `.tb-title`; CSS `.nav-side .page-title` hidden, `PageHeader` classes `ph-nosub` / `ph-noact` drop an empty header,
  `phoneSub` = sub only where the page title shows); BTC/ETH `PriceChips` ≥ 1600 px off tape pages. Results 4 tabs
  (Track record · Demo bots [+ Hesper Challenge switch] · Signal log [+ Model accuracy switch] · Leaderboard; old `?tab=`
  values map via `Results.PARENT`; Tools tab dropped). Trade chart toolbar two rows (`.tt-tools`), badges after positions,
  phone badge strip. Admin menu = Control room (`/health`; tabs Health · Trade Guardian · Performance Lab) · Hesper
  Challenge · Share kit (`/report`; tabs Weekly report · Achievements) · Users (`components/AdminTabs.tsx`,
  `ADMIN_ALIASES` light the sidebar entry). Inter no longer loaded (Geist; canvases too).
- **v2.61 Ask Cintel** (owner, 18-20 Nov 2026): member AI chat = Cloudflare Worker `chat-worker/` (free plan, deployed by
  `chat-worker.yml` with repo secrets `CLOUDFLARE_API_TOKEN`, `CLOUDFLARE_ACCOUNT_ID`, `CHAT_GEMINI_API_KEY` (own Gemini
  project); KV `cia-chat`; address https://cia-chat.cryptointelai.workers.dev). Verifies the Firebase ID token (Google
  JWKs), checks membership by reading `users/{uid}` via Firestore REST with the member's own token (+ forwarded App Check
  token), caches the role 30 min in KV, daily caps MEMBER_DAILY 20 / ADMIN_DAILY 100 / GLOBAL_DAILY 400 (Dubai day). Gemini
  answers ONLY from the page's figures sent by the app (`lib/chat.ts pageContext`), no advice / predictions; model list
  `GEMINI_MODEL` tried in order on 404/429/500/503 (gemini-2.5-flash is closed to new keys), working one remembered.
  `/diag` = Gemini check + model list + last problem (no keys). UI `components/AskAI.tsx` ("✦ Ask Cintel", round on
  phones); `VITE_CHAT_URL`, `VITE_CHAT_MEMBERS=1` = members (live 21 Nov 2026; 0 = owner only). `deploy.yml` concurrency = newest run wins.
- **v2.62 Money flow** (owner, 20 Nov 2026): page `/flow` (`pages/Flow.tsx`, `components/MoneyFlow.tsx`), all from Binance
  futures public streams / REST in the browser (no Firestore): `FlowRiver` canvas (aggTrade: buyers in green from the left,
  sellers out red to the right, forceOrder bursts amber), `FlowStats`, `WhaleBalance` + `WhaleWatch` / `WipeOuts` (calm
  lists: merged per coin/side, new rows every 4 s, pause on hover / button), `LiquidityMap` (futures depth 1000, 40 price
  bands, walls, 30 s), `FundingBars` (markPrice), `NetFlowSankey` (24 h taker-buy vs total quote volume of 1h klines, moving
  dots). Preview mocks in `dev/preview.tsx` (FlowSocket, depth, kline taker fields).
- **v2.62 order-flow recorder + big-money alerts** (`backend/app/flow_watch.py`, thread `start_flow` in
  `scripts/engine_loop.py` every 20 s, `FLOW_WATCH=0` off): OKX public trades / books / liquidations of watchlist coins with
  an OKX USDT swap (`mkt_okx_support.ct_val`) → own SQLite `backend/data/flow.db` (`flow_5m`, `book_5m`, `liq_5m`,
  `flow_alerts`; state `flow_state.json`; 120 days) - research data, NOT used by calls until tested (known_at = bucket
  end). Whale size = clamp(24h USD volume × 2e-5, 25K, 500K). Alerts type `BIG_MONEY` (rules + `alerts.ALERT_TYPES` +
  Alerts page preset "Big money moves"): whale burst (net ≥ 8× whale and ≥ 6× the 24 h median, ≥ 3 big trades) or
  forced-close wave (≥ max(10× whale, 6× 24 h average)); 45 min cooldown per coin/kind; push only (url `/flow`); price
  after 15 m / 1 h / 4 h stored → `flow_watch.stats` in Health `engine.flow_alerts`. Plan (owner approved): after ~4-6
  weeks test flow / book / liquidation features with the research replay and switch on only where they help.

## v2.63 Last Stand (owner, 21 Nov 2026)
`services/hesper.LastStand(Hesper)`: a second all-in run inside the Hesper Challenge page (switch "Main run | Last Stand",
`/rich?c=laststand`, members `/results?tab=challenge&c=laststand`). Same calls/rules as Hesper, own state `laststand_state`,
tables `laststand_runs` / `laststand_trades`. Never starts by itself (`AUTO_START`/`AUTO_RESTART` False): the admin starts
each run with any amount ≥ $5 (job `laststand_start`), ends it (`laststand_stop`), or closes its trade (`laststand_close`
{fraction 1 | 0.5}, `admin_close`; half close sets `leg_scale` so TP legs take 50/25/25 of what is left - bots.py reads it,
default 1). After a liquidation it waits for the admin. Published inside `views/hesper` as `laststand` (`worker.publish_hesper`,
no new doc/rule). Pushes titled "Last Stand · run #N". Share images (`lib/hesperCard.ts` drawLastStandCard / drawTradeCard /
drawRunCard) for both challenges, each with "Post to Telegram" (`lib/telegramShare.ts`: JPEG into `owner/telegram_drafts`,
then job `telegram_post`). Tests `tests/test_laststand.py`.
Last Stand leverage (v2.63b, owner "a bit aggressive"): up to 50x on every timeframe, liquidation 1.15x the stop distance beyond the entry (`LastStand.MAX_LEVERAGE`, `LIQ_BUFFER`; Hesper stays 25x / 1.5x). The stop still comes first.

## v2.64 15m trade filters off (21 Nov 2026, Claude's call at the owner's request "decide, I want best results")
Live check (`app/guard15_live.py`, workflow `guard15-live.yml`, `research-results/results/guard15-live.json`): since 16 Nov
0 of 152 15m calls were published; the AI trade filters ("FILTERED") blocked 67 (72 % won, +0.38R avg net), the same-side
cap 59 (+0.29R), bigger-trend 6 (all lost). `analysis.FILTER_OFF_TFS` "15m": neither trade filter (per-series nor filter2)
blocks on 15m; scores are still computed. Bigger-trend, costs, grade A only and the same-side cap stay. Re-check with
`guard15-live.yml` in ~1 week; the cap needs a replay before any change.
- v2.64 also: auto-trade up to 10 open / 20 new a day (`autopaper.MAX_OPEN_CAP` / `MAX_NEW_PER_DAY`, UI `AUTO_MAX_OPEN`);
  number boxes in Auto-trade settings use `NumField` (free typing, clamped on leaving the box - before, every keystroke was
  clamped so a box could not be cleared). Cap study `app/research_caps.py` (workflow `research-caps.yml`, results
  `research-results/results/caps-*.json`). 1d / 3d stay public for now (1d live 3 of 3 won; 3d publishes nothing).
- v2.64 safety net (owner: "we don't need bad results"): `analysis.filter_off(rt, tf)` - the 15m filters stay off only while
  the published calls they would have blocked (payload `filter_bypassed`) are not losing; ≥10 closed with avg net R < 0 →
  filters block again for good (setting `filter_off_revoked|TF`; Health `engine.filter_off`). Replays (as_of) keep the
  filters on. Test `tests/test_filter_off.py`.
- v2.64 same-side cap 8 → 12 (`combo_gates.SAME_SIDE_CAP`), from `research-results/results/caps-latest.json` (886 test
  calls): total +15.1R → +34.1R, better in both halves (4.0 → 16.6, 11.2 → 17.5), avg 0.027 → 0.049R, max drawdown
  32.6R → 37.4R. Cap 24 / none earned more (+53R) but drawdown 49R - not taken. 1d negative in every variant (−0.10 to −0.15R, 28 calls).
- v2.64 1d demo-only again (`analysis.DEMO_ONLY_TFS` default "1d"; replay −0.10 to −0.15R in every cap variant, ensemble
  skill > 0 in only 14 % of 1d series): one-time flag `demo_1d_v264` (in `MIGRATION_FLAGS`) removes the public 1d bots and adds
  `futures-demo-ab-1d` (grade A, reset_token v264). Open 1d calls run to their end. tests/conftest.py sets `DEMO_ONLY_TFS=""`
  for the older policy tests; `tests/test_demo_1d_v264.py` covers the migration. Signals 1D tab note "demo only".

## v2.65 audit + risk controller study (21 Nov 2026)
- Audit doc (Claude Docs) "Crypto Intelligence AI — Engine Audit (21 Nov 2026)": inventory, evidence, plan, rejected ideas.
- `app/research_verdict.py`: ONE verdict for every study (same unseen calls; PASS = better in both halves, drawdown ≤ 15 %
  deeper, week-block bootstrap ≥ 80 %, ≥ 100 calls differ, else INCONCLUSIVE / FAIL). `research_caps.collect` returns the
  live-guarded test calls. `app/research_risk.py` (workflow `research-risk.yml`, `research-results/results/risk-*.json`):
  BTC-shock pause (rarely triggers), daily / weekly loss stops, correlation-weighted BTC exposure caps (FAIL: −15 to −21R),
  4h abnormal-volatility pause, regime split. Best: volatility pause + loss stop 3R / 6R: +34.1R → +48.4R, drawdown
  37.4R → 31.9R, both halves better, bootstrap 98 %, but 86 calls differ → INCONCLUSIVE.
- Hence SHADOW mode: `services/risk_shadow.py` records `risk_shadow` {volatile, day_r, week_r, loss_stop, would_block} in
  every published call's payload (never blocks; `analysis.PRIVATE_FIELDS` keeps it and `filter_bypassed` out of member
  views). The weekly check-up compares would_block calls with the rest and promotes only on proof.
- Deep audit (21 Nov, doc tab "Deep audit v2.64"; live counts `app/audit_usage.py`, workflow `audit-usage.yml` →
  `research-results/results/usage-latest.json`): `ml/challenger.py` is NEVER called (every retrain goes live via
  `trainer.register`); drift / calibration are display-only; the 15m/1h/4h blocking filter is the per-model v1 trade filter
  (on in 46 of those 129 models; pooled filter2 is off there, on only 12h / 1d); regime ensemble weights used by 137 models,
  never compared with plain weights. v2.65 plan in the doc (7 changes, each behind `research_verdict`).

## v2.65 capital-protection veto + champion/challenger (21 Nov 2026, live)
- Study `app/research_v265.py` (workflow `research-v265.yml`, `research-results/results/v265-latest.json`): the veto
  package (drift + abnormal volatility + loss stop 3R day / 6R week) PASSES `research_verdict` on 886 unseen calls:
  +34.9R → +53.2R, max drawdown 37.4R → 30.0R, worst streak 14 → 11, profit factor 1.13 → 1.23, both halves better
  (15.9 → 30.0, 19.0 → 23.2), bootstrap 98 % (5th pct +3.8R), 113 calls differ. Each rule alone was INCONCLUSIVE.
  The per-model trade filter v1 cannot be replayed (contexts carry no feature matrix): INCONCLUSIVE, judged on live data.
- Live: `services/risk_shadow.assess(rt, symbol, timeframe=)` (volatile, loss stop, `drift` = last 100 resolved live
  forecasts vs the bundle's OOS hit rate, block below ref − 2 se) applied LAST in `analysis.analyze` (after safety / news /
  stale, before demo-only) to every live call → NO TRADE flag "CAPITAL PROTECTION" (in `proof_checks.FLAGS`, so blocked
  calls are followed in `rejected_signals`). Env `RISK_VETO=0` turns it off (assessment still recorded in `risk_shadow`).
- Champion / challenger wired (`services/training._challenge` → bundle `challenger` → `bundle_record` →
  `trainer.register`/`activate_or_hold`; log setting `challenger_log`, last 400). Shadow by default
  (`CHALLENGER_ENFORCE=0`: every retrain still goes live); turn on after a week of logs shows sensible refusals.
  `save_bundle` caches only an activated bundle. Tests `tests/test_challenger_v265.py`. `ENGINE_VERSION` 2.65.0.
- v2.65 worst move per call: `engine/manage.follow` tracks `trough_r` (worst R against the call while open; fill candle =
  its close; a stop = the stop fill) → column `trough_r` (`db.MIGRATIONS`, every signal-like table) via `tracking.TRACKED`.
- v2.65 tiny prices (owner: BONK TP/SL unreadable): `format.pricePrecision` keeps 4 significant digits after the leading zeros below 0.01 (0.00002153, max 12 decimals) - used by `fmtPrice`, charts and the adjust inputs; `hesperCard.fmtPx` uses it too.
- v2.65 Anthropic (owner, 21 Nov 2026: ANT/USDT - Aragon, delisted 2023 - had been added by mistake for "Anthropic"):
  `futures_only.FUT_ONLY["ANTHROPIC/USDT"] = "ANTHROPIC_USDT"` (MEXC pre-IPO perpetual since 14 Apr 2026; probe
  `anthropic-probe.yml` → `reports/anthropic-probe.json`: 222 daily bars, OKX also lists it, Binance USDⓈ-M ANTHROPICUSDT
  since 2 Jun 2026). One-time flag `anthropic_v265` (in `MIGRATION_FLAGS`, gated by `ADD_MSTR` like MSTR) replaces ANT/USDT
  with ANTHROPIC/USDT in `config/watchlist`. Margin tier 2.5 % (engine + `paperFutures`). Frontend `FUT_ONLY_PAIRS`
  ANTHROPICUSDT, Trade label "PRE-IPO". Signals only where its nightly models prove an edge. Test `tests/test_anthropic_v265.py`.

## Manual v3 (21 Nov 2026)
`docs/manual/manual.md` (16 sections, `## Title {#id data-kicker="NN" data-line="..."}`, HTML blocks `cards/steps/tip/note/pro/pair/glossary/faq`
with `markdown` attr) → `python scripts/build_manual.py` (dark/gold design, Sora + Inter, 2-pass clickable contents with
page numbers via pypdf) → `frontend/public/manual.pdf`. Screenshots `docs/manual/img/v3/` (m-* = phone). Owner rule: no prices,
payment details or changing limits in the manual (point to the website / Settings → Membership). Old version in `docs/manual/legacy/`.

## v2.66 premium instruments (owner, 21 Nov 2026, frontend only)
`components/Instruments.tsx`: `CoinBead` (real coin logo as an SVG sphere; GOLD = "Au", initials when no logo), `OrbitDial`
(Home hero, replaces `Deck.MarketDial`: logos around a gold-rimmed dial grouped bull → neutral → bear, names radial,
Fear & Greed arc, BTC live centre; hover shows that coin), `SonarScope` (Market intelligence card, replaces `Xeno.MarketRadar`:
up coins top half, down coins bottom, distance = strength, phosphor sweep, 3 strongest per side labelled). Command Centre
`Universe` = tilted solar system (BTC logo sun with corona, 5 logo planets, beams, starfield with faded edges). CSS `.ins-*`,
`.uv-*` in observatory.css (motion off under reduced motion). Preview seed has 29 coins on dashboard rows.

## v2.67 signal journeys + Cloudflare edge views (owner, 22 Nov 2026)
- Journeys show up to 12 running calls (`CommandPlus.JOURNEY_MAX`, same-side cap is 12) + "+N more" → Results. Owner picked:
  Home = `SignalDeck` arc gauges (`.gd-*`: SL left → last TP right, risk arc red, entry tick gold, target diamonds lit when
  hit, live price needle, Healthy / Watch / At risk); Command Centre = `SignalJourneys` summary strip (`.fc-sum`) + slim rows
  (`DeckRow`, `.sl-*`: entry dot gold, target dots, price dot + trail, R, next target; best first). Shared `legOf`.
- **Edge views** (free Cloudflare, to cut Firestore reads AND writes): engine `sinks.BaseSink.view` also queues every
  member view matching `sinks.EDGE_RE` (same regex in `chat-worker/src/index.ts` and `frontend/src/lib/edge.ts`; a test
  checks) → `flush_edge` POSTs chunks ≤ 450 KB to `<EDGE_URL>/ingest` (header `X-Edge-Key` = sha256("cia-edge-v1|" +
  FIREBASE_SERVICE_ACCOUNT), set as Worker secret `EDGE_KEY` by `chat-worker.yml`) → Durable Object `ViewStore` (SQLite, free
  plan). Table `edge_published` (hash per view). Every 10 min the engine reads one view back (`_edge_probe`). While the edge
  is healthy (`edge_status.ok_at` < 30 min, no later fail) those views go to Firestore at most every `EDGE_FS_EVERY_S` (900 s;
  a changed `core` still at once); any failure → every change to Firestore again. `EDGE=0` turns it off. Health
  `engine.edge` + `engine.firestore_writes_by` (writes per view family today, setting `fs_writes_by`).
- Worker `GET /v?n=a,b&e=etags` (Firebase token + member check as the chat; role cached in memory + KV 2 h; views kept in
  isolate memory 20 s; responses assembled as text - free plan CPU) → `{views: {name: {etag, at, data}|{same}|{none}}}`;
  `/edge-health`. App: `lib/edge.ts` `edgeView` used by `api.view()` for eligible names: one batched poll every 30 s while
  visible; on 401/403/network/none that view (or all) falls back to the Firestore listener (retry after 5 min). Kill switch
  localStorage `cia-edge-off=1` / `VITE_EDGE_VIEWS=0`. Off in preview. Cloudflare token has no D1 / R2 rights (cf-probe.yml).
- v2.68 (22 Nov 2026): the Worker's chat counters and role cache moved from KV (1,000 writes/day free, per account) to the
  Durable Object (`/kv/get|put|spend`, table `kv`); KV keeps only the diag notes (model memo written only when it changes).
  One Worker on purpose: Cloudflare's free limits are per account, so a second worker adds no room.
- v2.68 health split (owner: members must not see plan / writes): `views/health` = `health.member_view` (status, generated_at,
  engine.last_tick_finished, market_data status/quality, models_summary {active, newest}); the full status is
  `views/health_admin` (admin only in the rules + rules test). Health page reads `/system/admin`; Command Centre Mission
  control shows "Free-plan budget" and "Errors" only to the admin. Scripts read health_admin first.

## v2.68 member features + slot reserve (owner, 22 Nov 2026)
- `components/WhySignal.tsx` "Why this signal?" under the reason chips (why / what would cancel it / main risk; from the
  analysis row + coin report read only when opened). `components/WelcomeTour.tsx` 5 steps, once per account
  (localStorage `cia-tour-<uid>`, `?tour=1`, Settings → "Take the tour" = event `cia-tour`). `components/PracticeCoach.tsx`
  on Trade (futures): last closed trade review + habits of the last 20 (own practice account only).
- Public results page `/record` (Trust kind "record", footer link "Our results"): `views/public_record` (`views.public_record`
  from track_record, min 1800 s; rules: public read) - summary, by TF, last 7 days, daily running total, last 30 CLOSED
  calls (no open calls, no levels, no grades). Landing `components/LandingProof.tsx`: record strip + "How one signal plays out".
- Speed: Google Fonts load non-blocking (`media=print` swap); `sw.js` shows the saved shell after 2.5 s on slow networks.
- Home: Live signals full width (gauges 6 per row ≥ 1280 px), Opportunity board below as a wide grid; heatmap last tile
  fills its row (`.heat-grid`). Signals list rows get the slim progress rail (`.sig-rail`).
- Same-side limit reserve (`combo_gates.SAME_SIDE_RESERVE`, env `SAME_SIDE_RESERVE=0` off): when 12 same-side calls run,
  a timeframe with none on that side may still open one. Slot study `research_slots.py` (workflow `research-slots.yml`):
  reserve +32.8R → +34.2R, drawdown same, 27 calls differ (INCONCLUSIVE, owner's request, no harm seen); per-TF caps
  4/5 FAILED (4h cut by a third). Per-coin exits study `research_exits_coin.py` (`research-exits-coin.yml`): FAIL
  (+56.3R → +48.3R) - live exits unchanged. `research_verdict.verdict(..., affected=)` for same-call outcome changes.
- Engine round timings: Health admin `engine.step_seconds(_avg/_max)`, `round_seconds_avg/max` (setting `step_times`, last 48).

## v2.69 silver watch-only + write / timing fixes (owner, 22 Nov 2026)
- **Silver** = app symbol `XAG/USDT` (shown as SILVER, "Ag" bead/avatar; browser charts = Binance USDⓈ-M XAGUSDT, Pro chart
  FOREXCOM:XAGUSD), engine candles from MEXC `SILVER_USDT` (`futures_only.FUT_ONLY`, since 29 Dec 2025; probe
  `silver-probe.yml` → `reports/silver-probe.json`). Added once, **pinned** (scorecard never suggests removal), flag
  `silver_v269` (in `MIGRATION_FLAGS`, gated by `ADD_MSTR`). Margin tier 2 %.
- **Watch only** (`analysis.WATCH_ONLY_COINS`, env, default "XAG/USDT"; `analysis.watch_gate`): a live trade call becomes
  NO TRADE flag "WATCH ONLY" with the call kept in `watch` {decision, grade} → never in `signals` / record / performance,
  bots, Hesper, Last Stand, auto-trade, alerts, Telegram, same-side cap. Applied before the demo-only step. Followed privately
  in `rejected_signals` (flag "WATCH ONLY" in `proof_checks.FLAGS`) → Trade Guardian filter board shows how its calls did.
  `futures_view` adds `watch` {action, side, grade} (row `side` stays 0); `TradeCall.verdictOf` shows "▲ WATCH" /
  "Watch only: the AI would go long" + amber note, with the plan levels. Tests `tests/test_silver_v269.py`.
- MEXC candles: `mexc_rows` widens high / low to cover open / close (ANTHROPIC had ~9 % malformed 15m bars), volume ≥ 0;
  stored ones fixed once by `worker.clean_mexc_candles` (flag `mexc_clean_v269`).
- Writes: `sinks.EDGE_FS_EVERY_S` 900 → **3600** (measured 22 Nov: ~13.8K writes/day pace with 900 - the Firestore backup
  copies of analysis_/perf_ views were the bulk). Engine cycle 5 → **4 min** (`engine_loop.EVERY_S`, env `ENGINE_EVERY_S`;
  rounds avg 156 s, max 188 s; analyses ~103 s of it). `worker.SCHEDULE_MIN` 4.

## v2.70 Overview redesign (owner, 22 Nov 2026: "doesn't look premium")
`components/MarketBoard.tsx`: `MarketBoard` = ONE board for every watchlist coin (replaces My coins tiles, Market regime,
Top risks, Forecast table, Heatmap): row = coin (★ pinned / mine) · live price · 24h (tint by size) · trend (regime words
`regimeOf` + 5-segment strength) · signal · AI outlook bars 15M-24H (faint = no edge) · watch (risks); TF switch, view
Table | Heatmap (localStorage `cia-board-view`; heat tiles flex so the last row ends level), filters All / Uptrend /
Downtrend / Pinned, sort by header (Coin / 24h / Trend), first 12 + "Show all", "Manage coins" = `MyCoins startEdit`.
**v2.71 (owner):** heatmap is the default view; crystal tiles (`.mb-tile` tinted glass by move size `--t`, top sheen, bright edge, coloured glow, Sora figures) with the live price beside the 24h %; tiles `flex 1 1 12rem` (30 coins = even rows).
`IntelBrief` replaces `AiBriefCard` + sonar (mood, headline, breadth bar from `market_status`, 3 facts, leaders /
laggards 24h, "Read full briefing"). Home order: hero · live signals · opportunity board · BTC chart + brief · board ·
performance / activity / market context · Market insights. `GlobalStatusCard` and the "More market detail" fold removed.
CSS `.mb-*`, `.ib-*`, `.ctx-notes` in observatory.css. Phones: board row = coin (signal · trend) | price | 24h.
- **v2.72 futures-only coins from the website** (owner: "we are displaying futures, so why not?"): Manage coins search shows
  Binance spot hits AND USDⓈ-M perpetuals with no spot pair ("+ X · futures"; `binance.searchFuturesOnly`); `POST /watchlist`
  accepts either. Engine `worker.add_futures_only` (in `sync_config` when spot search misses): `futures_only.mexc_contract_for`
  (MEXC `<BASE>_USDT`, state 0) → `FUT_ONLY` + setting `fut_only_extra` (loaded by `Runtime` and `watch.py` via
  `futures_only.load_extra`); none on MEXC → rejected as before. `views/meta` watchlist rows carry `fut: true`; frontend
  `binance.markFutOnly` (from meta + `listedPairs` in `live.tsx`, `futVer` restarts the spot stream). Search matches tickers
  only (no names). Test `tests/test_futures_add_v272.py`.

## v2.74 Command Centre = Observatory (owner's pick of 3 concepts, 22 Nov 2026; mockups in session only)
Order: MissionStrip · galaxy (`Galaxy`, desktop W 960 / KX 1.5) beside `Readout` (glass panel `.cc-readout`: planet under
the pointer else the locked one - price, call + grade from the chosen TF's futures row, trend, RSI, volume, AI lean,
AI note, "Deep-space scan") · "Signals in flight" one card (`Radar` | `SignalJourneys`, `.cc-flight`) · Universe | Mission
control (`.cc-forces`, Mission = one-column list) · Market heat (full width) · Deep-space scan · Coin vs coin. `Core`
card removed (the readout covers it). v2.73: the planet card no longer floats over the galaxy.

## v2.75 "all 15" (owner, 22 Nov 2026)
- **`views/derivs`** (`services/market_extras.py`, worker step `market_extras` hourly, setting `market_extras_at`, skipped
  in lean mode; member-readable, not on the edge list): per coin from data already recorded (`mkt_okx` OI / L-S / taker,
  `mkt_liq`, `derivs` funding_1h → `funding_8h_pct`, 7 daily points per 8 h); `liq_maps` (ESTIMATE, top 6 coins by OI:
  OI rises over 7 d = new positions at that hour's close, split by taker buy share, leverage mix `LEVERAGE_MIX`, levels the
  price has crossed since dropped, 40 bins ±15 %); `volatility` (Deribit public: DVOL BTC/ETH, options put/call OI, max
  pain of the next expiry with ≥10 % of the largest expiry's OI); `macro` (Yahoo chart API: S&P 500, Nasdaq, DXY, gold,
  US 10y + BTC–S&P 30-day daily-return correlation; stooq is blocked on the runners); `unlocks` (DefiLlama free datasets
  `defillama-datasets.llama.fi/emissions/<slug>`, `UNLOCK_SLUGS` checked on the runner; the api.llama.fi endpoint is paid).
  Probe `data-probe.yml` → `reports/data-probe.json`. Tests `tests/test_market_extras_v275.py`.
- UI `components/Derivs.tsx`: `CoinDerivatives` (coin page: OI, crowd long %, taker buys, funding + 7-day bars, 24 h
  liquidations, `LiqMap`), `VolOptionsCard` + `MacroCard` (Overview row after Market insights), `UnlocksList` (Overview
  Market context card), `BoardFutures` (Market board "Futures" column ≥ 1280 px). Coin page cards get the crystal look.
- `components/SizeCalc.tsx` position-size calculator ("Size it" on active signal cards; "Position-size calculator" in the
  Trade journal; inputs remembered in localStorage `cia-calc`; liquidation = `paperFutures.liqPrice`). `components/TradeJournal.tsx`
  on Trade (futures): month summaries + last closed practice trades with private notes (localStorage `cia-journal-<uid>`, no writes).
- Speed: coin logos self-hosted `public/coins/*.svg` (spothq/cryptocurrency-icons 0.18.1, CC0; `/coins/**` cached 30 days);
  Command Centre loads only the chosen timeframe's futures board until "Signals in flight" is near (IntersectionObserver).
- Phone galaxy: names only for the 6 biggest coins, coins with a running call and the locked one.

## v2.76 site tidy (owner, 22 Nov 2026: "scan the website, add or remove" → "all")
- Coin search: `components/CoinSearch.tsx` (watchlist from `/meta`, GOLD / SILVER aliases, Enter = Binance spot + futures-only
  search, "/" focuses, opens `/asset/<slug>`) in the desktop top bar (xl+, not on /coins) and as a full-screen sheet from the
  phone header (`App.SearchButton`). CSS `.csx-*`.
- `/coins` page (`pages/Coins.tsx`, Markets menu "Coins"): search + `MarketBoard` (table by default, own keys `cia-coins-view`,
  `cia-coins-tf`). Scanner page deleted; `/scanner` redirects to `/coins`.
- Backtest / Replay admin only (routes in `AdminOnly`, Tools menu only for the admin). "Analysis only" chip ≥ 1600 px.
- Overview: Market insights + Volatility & options + Traditional markets in one "Market details" fold (open by default,
  `cia-home-details`). Demo bots: compact cards (5 key figures, "Details" opens the rest, remembered `cia-bot-open-<id>`).
- Landing: "Tools beside every signal" (calculator, futures data, liquidation map; drawings are illustrations);
  Wins of the day rows end level (`WinsToday.evenCut`: two left-over cards share the last row, a lone one is left out at that width).

## v2.77 share images "Midnight & gold" (owner brief, 22 Nov 2026)
- One design family for every share image. Telegram cards `services/cards.py` (Pillow) are now 1080 x 1350 (4:5):
  midnight-navy background (cool light top right, faint warm light bottom left), one thin gold orbit arc, faint stars,
  hairline frame with gold corner marks, header = round logo + spaced wordmark + context line + gold-outlined kind tag +
  gold→navy hairline, footer = site + note + brand line. Gold only for brand marks / entry / key labels; gains green,
  losses red (`_figure`, never dressed up), silver text. Signature = the trade rail (`_rail`: stop → entry → TP1-3,
  reached points lit). PNG palette with k-means refine (`_png`, ~70-85 KB; no grain - grain made 600 KB).
  Cards: result/win, wins (+ closed/wins/losses tally), weekly (running total curve), week7 (win-rate ring), teaser
  (GO LONG / SHORT + rail + levels), briefing (mood dial from breadth above 4H EMA50 + key facts panel), NEW `news_card`
  (countdown, impact meter, why it matters, the −45/+30 min signal pause) - `telegram.post_news` now sends it as a photo;
  `news.due_notifications` items carry `event`, `at`, `mins`, `why` (strings). `win_item` carries stop / tp1-3 for the rail.
- Website share images use the same identity through `lib/luxCard.ts` (palette `L`, `luxBackground`, `luxBrand`,
  `figure` green/red (+ `gold` option), `curveChart` green/red, `luxFooter`); weekly report, achievements, Hesper /
  Last Stand cards inherit it. `ShareSignal` redrawn: pills, coin, move since entry, rail without prices with the live
  "now" dot, "How it is managed" (runner calls: nothing closes before 1:4). Hard-coded old golds swapped in share canvases.

## v2.78 market turns (owner, 23 Nov 2026: losing streak after the 21 Nov bounce; "pause higher timeframes until the direction is decided")
- Overview: the live-signal gauges (`SignalDeck`) removed (owner: too crowded); Opportunity board follows the hero.
- Loss review `app/loss_review.py` (workflow `loss-review.yml`, `research-results/results/loss-review.json`): 22-23 Nov 9
  closed calls, all SHORT, −2.5R (4h shorts 0/4) after BTC/ETH turned up on 21 Nov; no recent change touched the calls.
- Study `app/research_turn.py` (workflow `research-turn.yml`, `results/turn-latest.json`, 921 unseen calls, baseline =
  live pipeline +19.8R / DD 45R): pause / close on BTC 2-day breakout, BTC 4h regime flip, the coin's own 2-day 4h break,
  or an AI turn model (gradient boosting on BTC 1h features + breadth, trained only before the test; precision up 19 % vs
  12 % base, down 17 % vs 15 %) - NOTHING passed; closing early cuts the TP2/TP3 winners. Owner's "pause 4h+ (or 1h+) after
  a turn until BTC's 4h regime is a clear trend again" (`pause_study`: reversal / breakout / AI / any events, settle 1 or 3
  bars, max 48/120 h, or always while undecided) - every version worse (best +18.1R, ai|4h+|settle1). Closest candidate:
  coin break + pause 24 h + close in profit +24.9R, both halves better, bootstrap 62 % → FAIL (not live).
- Built instead (owner-approved): `services/turn_watch.py` `against()` (coin closed a 4h candle beyond its previous
  12-candle range against the call within 24 h). Trade Guardian (recommend-only): reason `turn` (100 pts → CLOSE "Lock
  profit") only when the call is in profit after 0.15 % costs; losing calls keep their stop. Shadow: published calls store
  `risk_shadow.turn` (would the pause have held it?); Guardian logs the first break per running call in setting
  `turn_shadow_log` (last 500). Re-test on live calls in ~3 weeks; the AI turn model gets OKX / order-flow data later.
  Tests `tests/test_turn_watch_v278.py`.

## v2.79 liquidity-sweep guard (owner, 23 Nov 2026: "stop run / liquidity grab - that's where things change"; live only if better)
- Study `app/research_sweep.py` (workflow `research-sweep.yml`, `results/sweep-latest.json`, 921 unseen calls, baseline
  +19.8R / DD 45R). Sweep = 1h candle pokes >= 0.1 ATR beyond the 48-hour low (high) and closes back inside. FILTER "no new
  call against a sweep within W hours": coin|any|6h **PASS** +39.1R, DD 31.6R, halves 1.2→11.3 / 18.6→27.8, bootstrap 94 %,
  204 held back (also PASS: coin|vol|6h, btc|any|6h, btc|any|12h, btc|vol|12h; 12-24 h coin windows FAIL). With the
  OI-flush + taker confirmation (Binance archive `derivs` oi_1h / taker_1h, 38 coins): INCONCLUSIVE/FAIL - adds nothing.
  SIGNAL "trade the reclaim": heavy loss (−0.16 to −0.22R per trade, thousands of trades) - not used.
- Live: `services/sweep_guard.py` (`against(rt, symbol, side)`, `recent_sweep`, env `SWEEP_GUARD=0` off,
  `SWEEP_GUARD_HOURS` 6) in `analysis.analyze` (live only, after the turn shadow, before the capital-protection veto) →
  NO TRADE flag "LIQUIDITY SWEEP" (in `proof_checks.FLAGS`, so held-back calls are followed in `rejected_signals`).
  Tests `tests/test_sweep_guard_v279.py`.
- Liquidation history: Binance's free archive (`data/futures/um/daily/liquidationSnapshot`) stopped on 2024-03-31; free
  alternatives need a key (Coinalyze, free, 40 calls/min, owner sign-up) or are paid (CoinGlass from $29/mo, Amberdata,
  CoinMetrics). OI / long-short / taker history (Binance archive metrics) is already in `derivs` (≤400 days).

## v2.80 Coinalyze liquidations (23 Nov 2026)
- `app/data/coinalyze.py` (secret `COINALYZE_API_KEY`, never in code): worker step "liquidations" hourly (setting
  `coinalyze_at`; full history once a day `coinalyze_full_at`, else last 48 1h bars) → `derivs` kinds `liq_long_<iv>` /
  `liq_short_<iv>`. Coinalyze keeps only ~1500-2000 intraday points (4h ≈ 1 year, 1h ≈ 2-3 months); daily full.
- Study `app/research_liq.py` (`research-liq.yml`, `results/liq-latest.json`, 23 Nov: 862 calls with history, baseline =
  live pipeline + sweep guard +33.7R / DD 31.6R): liquidation-flush pause (coin/btc, k3/k5, 8h/24h) and "sweep needs a
  liquidation spike" — **all FAIL / INCONCLUSIVE, nothing live**. Data keeps building; re-test when 1h history is longer.

## V3.0 (owner brief "Master Development Prompt V3.0", 24 Nov 2026)
- Phase 1 docs (Claude Docs): "Crypto Intelligence AI — V3.0 Phase 1 Audit & Plan", "Incident report — losses of 21–23
  November 2026". Read-only tools: `app/reset_inventory.py` (`reset-inventory.yml`), `app/v3_review.py` (`v3-review.yml`).
- **Owner decisions 24 Nov:** Hesper main run journey = concept A "Path to Superintelligence" (seed → 2x Learning → 5x
  Reasoning → 10x Superintelligence core; liquidation = "Shutdown" grid); Last Stand = concept C "The Singularity" (goal =
  Singularity point, liquidation = "Null" void). Logo = B+D blend: original gold artwork, soft-black tile, gold neurons +
  cyan links, cyan dashed ring, NO space (stars / nebula / satellite gone). Themes: Graphite (dark) + Ivory (light) only.
  Results page IS redesigned (supersedes 17 Nov "keep as is"). Names / menu / Overview layout of the plan approved
  (Command Centre → "AI Intelligence", galaxy → Market map, Mission control → System status, Deep-space scan → Coin deep
  dive, Signals in flight → Live signals; menu Overview · AI Intelligence · Risk · Signals · Trade · Portfolio · Results).
  Reset = ARCHIVE testing results (not delete), members' practice trades untouched, only after the exact phrase
  RESET TESTING RESULTS. Design reference = owner's Replit mockup (Redesign.rar): Instrument Serif titles, DM Sans text,
  DM Mono figures, graphite surfaces, champagne/logo gold, hairlines; logo colours gold #E8B637 (primary), #F6E37A,
  #9C7417, cyan #5DF1DD (AI only), indigo #342D63. Design previews in session: overview-desktop/phone.png, logo-blend.png.
- **Stage 2 (live 24 Nov):** `services/risk_state.py` market risk state (12 factors, points 0/1/2; 0-1 NORMAL, 2-3 CAUTION,
  4-5 HIGH, ≥6 SEVERE, RECOVERY 6 h after HIGH/SEVERE; missing BTC data never "safe"), worker step `risk_state` every tick,
  settings `risk_state` / `risk_state_log` / `risk_state_series`, `views/risk_state` (members). Calls store
  `risk_shadow.state` (SHADOW: may block only after a research_verdict PASS). `turn_detector.publish` saves
  `market_turn_last`. Practice auto-trade (`autopaper.protection`): `follow_risk` (HIGH half size, SEVERE nothing new),
  `daily_loss_pct` 5 (realised, UTC day, deposits excluded; state `auto_paper_state.day`), `max_exposure_pct` 50 (margin
  + order reserves); UI fields still to add (Stage 5). `CHALLENGER_ENFORCE` default ON (log 21-23 Nov: 284 decisions, 7
  refusals). engine.yml last step queues the next engine run and dispatches a missed nightly training (GitHub skipped
  schedules 24 Nov). Tests `tests/test_v3_risk.py`.
- **Stage 3 done (24 Nov 2026 13:49 Dubai):** `app/fresh_restart_v3.py` (flag `fresh_restart_v3` in MIGRATION_FLAGS): every
  testing-result table copied to `archive_v3_<table>` (+ `archived_at`), counts checked, then emptied, one transaction;
  `bots`/`published`/`edge_published` cleared; Hesper/Last Stand/safety/record settings reset (old values in setting
  `archive_v3_settings`), `record_since` = reset time, restart line "V3.0 fresh start …", bots reset_token v3; audit in
  setting `reset_v3_audit`. Members' practice (paper*, auto_paper*) untouched. Backup restore verified first
  (`backup-verify.yml` → `results/backup-verify.json`: integrity ok). To restore old history: INSERT INTO t SELECT <cols>
  FROM archive_v3_t. Tests `tests/test_fresh_restart_v3.py`.
- **V3 "adaptive BTC volatility & capital flow" brief (24 Nov 2026, ChatGPT prompt from the owner):** audit
  `app/v3_guard_audit.py` (`v3-guard-audit.yml`, `results/v3-guard-audit.json`): the live engine had NO BTC-movement guard
  blocking calls (only coin-level guards); live since 4 Nov 102/106 published calls were shorts (+21.7R), BTC 24h > +3 %
  was the worst condition (published −2R, blocked −19R). Capital-flow data: funding 929 d, OI / L-S / taker 427 d
  (archive, 2-day lag), liquidations 4h 252 d / daily 4 y, OKX 40 d; ETF flows / exchange netflows: no free source.
  Study `app/research_btc.py` (`research-btc.yml`, `results/btc-latest.json`, 953 unseen calls, baseline +12.7R / DD 39.7R):
  BTC shock guard `shock|12h|z1.5|6h` **PASS** (+23.1R, DD 30.1R, both halves, bootstrap 82 %, 124 differ; every shock
  variant raised R and cut DD) → **live** `services/btc_shock.py` (flag "BTC SHOCK", env `BTC_SHOCK_GUARD=0` off);
  spot-vs-leverage (funding-crowded) split adds nothing; 15m opportunity strategies (recovery / continuation /
  exhaustion) all lose (−0.21 to −0.27R per trade, PF 0.5-0.65) → not built. Note: out-of-sample LONG calls lost
  (normal-BTC longs 116 calls −38.9R) while shorts won (+43.8R) - the long side needs its own study.
- **V3.0 design part 1 live (24 Nov 2026, branch `v3-design`):** `styles/v3.css` (loaded last): Graphite (theme id "gold")
  + Ivory; retired dark themes map to Graphite (`appearance.normalizeTheme`); fonts: **IBM Plex Sans only** (owner 24 Nov:
  "follow the Binance font structure" - BinancePlex is built on it), self-hosted @fontsource 400/500/600/700, titles 600,
  figures `.num` tabular 500, no mono / serif / Google fonts; share canvases use it too. Faint
  neural mesh background (`--mesh`, hidden on phones); `CosmicBackdrop` removed. Logo B+D (`brand-source/make_logo.py`
  → `render_logo_assets.cjs`; PNGs palette-quantised); `LiveLogo` = still tile + gold pulse + turning cyan ring.
  Overview (`components/V3Home.tsx`: MarketStatus (views/risk_state), MyCapital + MyPositions (practice futures account,
  `/auto-paper` = auto_paper/{uid}), Decisions; then Market today strip, BTC chart + brief, MarketBoard, activity /
  performance / context, details fold). New pages `/risk` (`pages/Risk.tsx`) and `/portfolio` (`pages/Portfolio.tsx`,
  saves daily_loss_pct / max_exposure_pct / follow_risk). Menu: Overview · AI Intelligence (/command) · Risk · Signals ·
  Trade · Portfolio · Results | Markets: Coins · Money flow · Radar · News. Command Centre names: Market map, Live signals,
  BTC link map, System status, Coin deep dive. Hesper journeys `components/Journeys.tsx` (AscentJourney main run,
  SingularityJourney Last Stand). Still to restyle: Signals, Trade, Results (full redesign), News, Coins, Settings, share
  images; space visuals left in Landing, Demo bots (FleetOrbit), News (Intercept/OrbitTrack), Lab, Xeno.tsx.
- **V3.0 part 2 live (24 Nov 2026):** phone Overview folds (`Dashboard.PhoneFold`, keys `cia-fold-*`), Demo bots "Bot league"
  (FleetOrbit / drones gone), AI core = logo medallion, no stars / orbit / grid floor on Landing, News "Headline stream" /
  "Coins in the news", Lab section names, Results "Quality of the results" (`ResultsBoard.Quality`: expectancy, profit
  factor, avg win / loss, largest drop, per timeframe, <30 warning), share images graphite + logo gold + corner mesh
  (`luxCard.luxBackground`, `cards._background`). Hesper Challenge history restored after the reset (`app/restore_hesper_v3.py`,
  flag `restore_hesper_v3`; post-reset run moved to `archive_v3b_*`; old state settings back).

## 24 Nov 2026 (v3.1 audit)
- Telegram news heads-up: with "Ask me before posting" on it waits in drafts (kind `news`, `expires_at` = release time; `post_draft` refuses after it). Off: sent directly.
- Cloud watcher prices: Binance, then OKX / MEXC / Gate / KuCoin / Bybit spot (tries show matched/wanted); `MAX_SENDS` 32. `watch.cloud_healthy` also needs `priced > 0` when armed.
- `delisted_to_mexc` stores coins MEXC does not list in setting `delisted_no_source` (Health explains them). XMR removed from the watchlist once (owner, flag `remove_xmr_v31`).
- quick_status: `jobs_summary`, auto-trade `max_same_side` / `last2h`.
- 25 Nov 2026: `analysis.only_recorded`: a trade decision the record did not take (re-entry pause after a (admin-)closed call, same candle ...) is NO TRADE ("NOT IN RECORD") for bots and auto-trade; the running call on the same side stays tradable. One-time `bots_unrecorded_v31` (`BotEngine.close_unrecorded`) closed public-timeframe bot positions with no OPEN record call.
- Firestore read quota (50k/day) ran out 24 Nov evening: Worker `roleOf` now checks the engine member list first (`edge_watch._members` → `/watch/arm` `members`, DO `/watch/member`), never caches a failed check; `lib/edge.ts` returns fallen-back views to the edge every 5 min. quick_status no longer lists every view (~800 reads) and reports the edge side when Firestore refuses.
- Read quota guard (`FirestoreSink._rguard`): reads use no retries / 20 s; after a quota refusal reads are refused for `READ_BLOCK_S` (600) via setting `fs_reads_blocked_until`, so a read-quota outage no longer stalls the cycle (24-25 Nov: views froze ~01:04 Dubai).
- Journeys v3.1 (owner, 25 Nov 2026): `components/TradeJourneys.tsx` `SignalJourneysV2` replaces the level ladders on AI Intelligence. Crystal ball `Orb` (liquid green profit / yellow breakeven ±0.1R / red loss; level = progress to the last target or to the stop). Looks: "Lane" quantum lane (default, owner) and "Rail" neural rail (Claude), switch remembered in localStorage `cia-journeys-look`. CSS `.jo-*`, `.jq-*`, `.jr-rail/line/flow/node/pulse` (observatory.css; `.jr-row/head/month` belong to the trade journal).
- v3.1 1d without Random Forest (25 Nov 2026): `MODEL_EXCLUDE` default "12h:arima,1d:random_forest". Ablation (group g1) then confirm group `rf` (`research-ablation.yml` inputs tfs/groups; `research_engine` now also reports `tune_old` = earlier 70 %): last 30 % −0.087R → +0.026R (97 % of resamples), earlier 70 % +0.049R → +0.107R (94 %), Brier 0.664 → 0.670. 1d is demo-only; 1d models switch at their next nightly retrain.
- Engine speed (25 Nov 2026, profile `diag-tick.yml` mode=profile → `scripts/profile_analyses.py`): analyses took ~177 s of a 240 s cycle (rounds 249 s avg). `analysis.model_forecast` memoises live forecasts per cycle (process) per coin/TF/bundle (`rt._fc_memo`, deep copies; replays bypass) - horizon forecasts had re-run every model ~7x per coin; `models.proba3` sets a forest`s `n_jobs=1` for ≤64 rows (process-pool start/stop cost ~55 s a cycle; same numbers). Bundle loading (~54 s/cycle, fresh process per tick) remains.
- MEXC-only coins live price (owner, 25 Nov 2026: Anthropic "waiting for live price"): Worker `GET /px?s=BASE,..` (public, ≤6 coins, MEXC contract ticker, 5 s isolate cache; MSTR→MSTRSTOCK_USDT, XAG→SILVER_USDT, else BASE_USDT); `lib/live.tsx` futures layer polls it every 10 s for futures-only coins Binance does not list (spot or futures), while visible.
- Record ↔ bots alignment + minute following (owner, 25 Nov 2026): (1) bots on public timeframes trade the record call itself (`BotEngine._record_call`: OPEN, same side, FILLED within `RECORD_FRESH_MS` 15 min; entry = recorded entry (fill_raw), stop / TP1-3 / runner / leverage = the call's; no record call → not taken; demo bots / demo-only TFs keep their own plan; env `RECORD_MIRROR=0` restores; tests/conftest sets 0). (2) `services/m1tail.py`: closed 1-minute candles (table `m1_tail`, 2 h fetch window, one request per coin per cycle) appended after the last closed 15m candle - record (`evaluate_signal(tail=)`, FILLED calls only) and decision bots / Hesper (`BotEngine._path` → 6-tuples with duration, `m1tail.mark` = ts+1 for a minute) so hits show at the next cycle; `M1_TAIL=0` off. (3) Admin "Close now": `adjust.close` settles the record row (`update_signal_outcomes(ids=)`) and the bots (`BotEngine.settle`) in the same cycle. Tests `tests/test_record_mirror.py`.
- 25 Nov 2026 (owner): one-time `bots_unrecorded_trades_v31` (`BotEngine.remove_unrecorded_trades`): bot trades closed "closed by admin" with no record admin close within 10 min and no record call on that coin/TF/side → moved to `bot_trades_removed` (kept), cash and later equity points set back. Real record trades (wins and losses) untouched. MEXC-only coins' charts: Worker `GET /kl?s=&tf=&limit=` (MEXC contract klines in Binance shape, 12h/3d from 4h/1d, 20 s cache) used by `binance.klines/fklines` when `mexcOnly`; Pro chart Anthropic = `MEXC:ANTHROPICUSDT.P`.
- **Owner removal (25 Nov 2026, testing mode, explicit exception to the ground rule):** `services/owner_removals.remove_anthropic_25nov` (flag `remove_anthropic_25nov_v31`): the two ANTHROPIC/USDT calls of 25 Nov (15m short 18:40 stopped, 1h admin-closed win) removed from `signals`, bots (`bot_trades`, cash + equity set back) and both challenges (trades, later balances of the run, state cash/trades/wins); copies kept in `removed_record`, `removed_bot_trades`, `removed_challenge_trades`.
- **Challenges v3.2 (owner, 25 Nov 2026, live):** Hesper + Last Stand take up to `SLOTS` 5 fresh grade-A calls at once (one per coin); size = stop costs `RISK_PCT` of equity (Hesper 10, Last Stand 15; env `HESPER_RISK_PCT` / `LASTSTAND_RISK_PCT`, 0 = old all-in), margin ≤ free cash, leverage caps unchanged; each position keeps its own follow-up config (`info.cfg`, `Hesper._manage_all`); 2 losses in a row → `pause_until` +4 h; a single liquidation no longer ends the run (FAIL when flat and cash < MIN_BALANCE). View `current.opens/pendings/slots/risk_pct/pause_until`; Last Stand close per trade (`laststand_close` {fraction, id}) or all. tests/conftest sets CHALLENGE_SLOTS=1 + risk 0 for older tests; `tests/test_challenge_slots.py`.
- Owner removal 25 Nov 2026: 15m bot PAXG trade opened 24 Nov 20:29 Dubai (break-even stop) removed (`owner_removals.remove_paxg_bot_trade_24nov`, flag `remove_paxg_bot_24nov_v31`), copy in `removed_bot_trades`.

## V3.2 Stage 1 - Fable 5.2 audit fixes (26 Nov 2026, branch `stage1-fable-fixes`, checkpoint tag `checkpoint-pre-stage1` = 97bd3e3)
- **R-01 guards fail closed.** `btc_shock.status` / `sweep_guard.status` return block / clear / unavailable (missing, fewer than
  MIN_BARS, newest closed 1h candle older than `BTC_SHOCK_MAX_AGE_H` / `SWEEP_GUARD_MAX_AGE_H` = 2 h, or an error).
  `risk_shadow.assess` lists rules it could not evaluate in `unavailable` (volatility: missing / <110 / stale 4h; loss stop:
  query error; drift: error only - "not enough forecasts yet" is `drift_state` insufficient_history, shown, not blocking).
  `analysis.entry_guards` (sweep → BTC shock → capital protection, same order as before) turns unavailable into NO TRADE
  "CHECK UNAVAILABLE", `rt.record_error` + Health `gate_failures` (btc_shock, sweep_guard, capital_protection). New entries
  only: exits, stops, reversals untouched (NO TRADE = side 0 for bots). `against()` kept for research/display.
- **R-02 meta-model thresholds out-of-fold.** `ml/oof.py`: 5 time-ordered folds, expanding window, embargo in bars
  (filter v1 / runner: 30 = their label horizon; filter 2: max(30, record horizon)). Live threshold = quantile of OOF
  scores; `validated` = kept share on the unseen last fold within 10 points of keep_fraction. Filters and runner run in
  SHADOW until validated AND owner switch `TRADE_FILTER_ENFORCE=1` / `RUNNER_MODEL_ENFORCE=1` (after 2 weeks of
  `filter_shadow_stats|<model>|<tf>` kept share within tolerance). Shadow records `filter_bypassed`, `filter_shadow`,
  `runner_shadow` (private, in the record payload). v2.64 safety net kept on every timeframe (≥10 shadowed calls with
  avg net R < 0 → `filter_off_revoked|TF`, the filter blocks again). Old bundles (no `threshold_method`) = in-sample = shadow.
- **R-03 research verdict.** `MIN_SHARE` 0.95, `p_value` per verdict, `finalize()` (Holm over every verdict of a study,
  `n_variants` incl. computed-but-dropped ones, `register()` to fix variants before outcomes, seed / fingerprint / engine
  version, holdout status); a historical PASS is at most "PROVISIONAL PASS", `promotable` False. Forward holdout = record
  calls from 2026-11-26 00:00 UTC (`HOLDOUT_START`); `read_holdout` refuses until 300 closed; `verdict` refuses trades
  inside it unless `holdout=True`; `research_engine._split` ends HORIZON bars before it (split frozen from then on).
  Every study main + `research.py` run through `run_study` / `finalize`.
- **R-14 honest entry.** `analysis.live_quote` → `price_quality` {price, source ticker|last_close, quality live|missing|
  stale|invalid, ts, age_s} (`TICKER_MAX_AGE_S` 300 = one cycle; the snapshot is taken once per tick). `tracking._plan`
  refuses a FILLED market entry unless quality is live (call not recorded → `only_recorded` makes it NO TRADE); pending
  fills (pullback limit, confirm / pullback rules) unchanged; payload stores `price_quality`. Bots skip a non-record market
  entry without a live ticker.
- **R-10 horizon.** `build_setup(..., horizon=tracking.horizon_for(tf))` (15m 250, 1h 200, 4h 100, others 30): target odds
  and TP2/TP3 picks over the call's own horizon. `distribution.first_passage_rates` = one-pass version (identical numbers).
- **R-16** `risk_state` step runs before `analyses`. **R-18** dead duplicate body after `return` in `combo_gates.cap_block` removed.
- **R-13 training freshness.** Slices pick due models with `worker.trainable` (is_current, or newest candle within
  max(2 bars, `TRAIN_MAX_LAG_H` 6 h): the slice's state copy can be ~1 h old, which silently dropped 15m pairs). Manifests
  list pairs / not_trainable / not_reached / not_exported; the merge reports due, trained, missing shards (`SHARDS`),
  `stale_models` (>48 h) and `problems`, and records status "warn" instead of "ok". The 25 Nov 11:29 UTC merge (0 of 15)
  was a daytime re-run: shards=15, records 0, failed 0 (nothing due was exported); exact per-pair cause needs those logs.
- Tests: test_guards_fail_closed_v32, test_oof_thresholds_v32, test_research_verdict_v32, test_stage1_v32, test_train_merge_v32.
- **Stage 1 verification (26 Nov 2026, follow-up commit on the same branch):** (1) every research / review entry point runs
  on `research_verdict.frozen_copy` (private sqlite copy, holdout period removed: candles closing after HOLDOUT_START and
  rows of every table with a time column at / after it); `research.py` refuses a non-sqlite state; `research_coins`
  strips again after fetching candles; holdout status is read read-only from the source. `verdict` also refuses trades
  closing inside the holdout. Confirmation reads go only through `read_holdout_once` (ledger file; each 300-call
  forward window used once; `read_holdout` always refuses). (2) `live_quote` also rejects future-dated tickers
  (> `TICKER_MAX_FUTURE_S` 60 s ahead), a ticker of another symbol, and a price more than max(`TICKER_MAX_DEV_ATR` 4 x ATR
  of the timeframe, `TICKER_MIN_DEV_PCT` 0.5 %) from the analysis close ("deviant"). (3) Hesper / Last Stand enter only at
  the coin's live ticker when a feed is installed (never the 15m-close fallback). (4) The merge proves each import
  (`imported_verified`: active version = the record and the bundle loads). Tests: test_stage1_verify_v32.

## V3.3 Stage 2 - portfolio intelligence, capital protection, fast radar (26 Nov 2026, branch `stage2-portfolio`, checkpoint tag `checkpoint-pre-stage2` = ad27d60; NOT deployed)
- **Portfolio risk controller** `services/portfolio_risk.py` (`PORTFOLIO_GATE` enforce | shadow | off). Unit R = one trade's
  planned risk; at the reference 0.25 %/trade (`RISK_PER_TRADE_PCT_REF`; NOTE the bots still risk 1 %/trade and
  `RiskProfile` defaults to 1 % - no 0.25 % default exists in code; not changed). Limits (env): open 8R, per side 6R, BTC-correlated
  same side 5R (1h corr >= 0.7 over 72 h; unknown corr = correlated), per coin 1R across timeframes (de-risked = stop at
  BE frees it), no long + short on one coin, record drawdown 10R -> HALT 24 h -> PROBATION (open / side / corr limits
  halved, per-coin rule kept) -> NORMAL at <= 6R or after 7 days; +3R deeper during probation halts again. Remaining risk =
  open share x (entry - stop in force) / original risk; pending = 1R. Record: `analysis.portfolio_gate` after the entry guards
  (not demo-only TFs / watch-only coins; the call's own coin+TF call is left out) -> NO TRADE "PORTFOLIO LIMIT" /
  "PORTFOLIO DRAWDOWN" (in `proof_checks.FLAGS`: followed in rejected_signals); unreadable data -> "CHECK UNAVAILABLE",
  Health gate `portfolio`. Bot books and Hesper / Last Stand books: `book_check` before an entry. Entries only. Settings
  `portfolio_state`, `portfolio_state_log`; Health admin `portfolio`. Existing guards, same-side cap 12 and the -3R/-6R
  loss stop unchanged.
- **Market intelligence** `services/market_intel.py`: every field {value, status confirmed | delayed | unavailable, as_of,
  age_h, source}; closed candles / known_at only. Market (worker step `market_intel` before analyses, setting
  `market_intel`, Health admin): BTC regime 4h/1d, BTC trend, volatility, breadth, risk state. Coin (`coin_context`): RS vs
  BTC, liquidity + spread, funding, OI (OKX, else Binance archive = delayed), Coinalyze liquidations. CONTEXT ONLY: stored in
  `risk_shadow.intel` of each live call; nothing decides on it (test checks).
- **Fast Opportunity Radar** `services/fast_radar.py` (display only; `FAST_RADAR=0` off): watchlist setting
  `fast_radar_coins` / env `FAST_RADAR_COINS` / `DEFAULT_COINS`; Binance spot 1h closed candles + 24 h ticker + book;
  volume / volatility expansion, RS 24h / 7d, trend, momentum, liquidity, spread, regime fit; warnings (parabolic, thin,
  wide spread, wick-heavy, one-candle pump, volume without price, short history, risk-off); transparent points. Published
  in `views/radar.fast` (hourly radar step). UI `components/FastRadar.tsx` on Radar. Only worker.py imports it (test).
- **Reports**: `services/ml_shadow.py` (would-block vs let-through net R with 95 % intervals, by TF / regime / filter,
  would-run, scored-candle kept share, model ages, add-on validation from bundle summary `addons`, new in
  `trainer._summary`); `perf_lab` adds `by_regime`, `by_tf_side`, `ci95_avg_r`, `max_losing_streak`, `portfolio`,
  `ml_shadow`, `basis`. UI `components/LabRisk.tsx` at the end of Performance Lab. Enforcement of filters stays off.
- Tests: test_portfolio_risk_v33, test_market_intel_v33, test_fast_radar_v33, test_ml_shadow_v33.

## V3.4 Stage 3 - advanced trading intelligence (26 Nov 2026, branch `stages-3-7`; NOT deployed)
- **Market regime** `services/market_regime.py` (worker step `market_regime` after `market_intel`, `MARKET_REGIME=0` off):
  one market label (strong/weak bull/bear, sideways, breakout, breakdown, unstable, uncertain + high/low volatility
  overlay) from BTC 4h/1d regime, BTC 4h structure + volume, volatility, breadth, ETH vs BTC, altcoins vs BTC, BTC
  dominance (`market_snapshots`, fetched_at <= now), funding, OI, liquidations, spot volume. Every input in `evidence`
  with its data status; `agreement` = share of directional inputs agreeing (a count, not a probability); confidence
  high/medium/low; a new label is confirmed after 3 runs and 30 min (`transition`), log `market_regime_log`. Setting
  `market_regime`, member view `views/market_regime` (edge list, min 1800 s). Calls store `risk_shadow.regime`. Never decides.
- **Opportunity score** `services/opportunity_score.py`: 12 components (trend, momentum, relative, volume, liquidity,
  volatility, regime, entry, reward, stop, costs, correlation) 0-100 with readings; overall = plain mean (equal weights,
  none proven better), `coverage`, positive / negative evidence, rejection reasons, freshness, warnings. On every
  analysis as `opportunity`; trade calls also `risk_shadow.opportunity`. `evaluate()` tests each component on its own
  (top vs bottom third net R with 95 % intervals) → Performance Lab `opportunity_check` (record + held-back calls). Never decides.
- **Fast radar v3.4** (`services/fast_radar.py`): meme / alt watchlists (setting `fast_radar_watchlists`, env
  FAST_RADAR_MEME / FAST_RADAR_ALT; defaults DOGE PEPE BONK SHIB WIF FLOKI PENGU PUMP SPX FARTCOIN | SOL HYPE SUI SEI JUP
  INJ TIA WLD; legacy `fast_radar_coins` still works); Binance spot, else MEXC spot (`api.mexc.com`, interval 60m), else
  `not_covered`; new detections (momentum acceleration, RS breakout vs BTC, trend continuation, liquidity deterioration,
  sudden spread expansion vs last scan, BTC regime incompatibility); category ranks; top 5 per category with score > 0 =
  "appeared" → table `radar_opportunities` (first seen, then 4/24/72 h move and vs BTC, worked = beat BTC over 24 h;
  `track_summary` in `views/radar.fast.tracking`, before costs, not a trade result). State `fast_radar_state`.
- **Isolated Fast Opportunity paper strategy** `services/fast_strategy.py` (run after the radar scan, `FAST_STRATEGY=0`
  off): reads only setting `radar_fast_snapshot` (never the radar module); long only, top 3 per category, no warnings,
  liquidity ok, above 1h EMA20/50; no entries in down / breakdown / unstable / uncertain regimes or HIGH/SEVERE risk;
  0.25 % risk (capped in code), notional ≤ 20 % equity, stop 2 ATR(24, 1h), BE after +1R, target 2R, trend exit below
  EMA50, 72 h time exit, closed 1h bars only (stop first; gapped stop fills at the close); fee 0.10 % + slippage (meme 15 /
  alt 8 bps) + half spread both ways; one per coin, a radar bar never twice, 24 h cooldown, 2 losses → 12 h pause,
  drawdown 8R → halted; central `portfolio_risk.book_check` before every entry. Table `fast_trades`, state
  `fast_strategy_state`, config `fast_strategy_config`. `promotion()` (report only, never automatic): ≥300 closed under
  the current `config_hash`, CI of avg R > 0, PF ≥ 1.1, DD ≤ 15R, no negative category / regime with enough trades, ≥5
  coins with 20+ trades, no errors 7 d, a forward holdout verdict. Shown only in Performance Lab (`fast_strategy`).
- **Exit research** `research_exits_v34.py` (`python -m app.research exits-v34`, workflow `research-exits-v34.yml` on
  push to `stages-3-7`, results `research-results/results/exits-v34-*.json`): R trail 1.0/1.5 after TP1, splits 34/33/33
  and 70/15/15, half time limit, targets 1/2/3R and 1/1.5/2R, +0.25R lock at TP1, failed-breakout exit, EMA20 trend
  exit; `research_exits.follow_x` options are off by default (self-check = live simulator); 40 registered verdicts, Holm.
  Live exits unchanged whatever it finds.

## Stage 5 design decisions (owner, 26 Nov 2026)
Approved: 6 destinations (Overview · Market Intelligence · Opportunities · Portfolio · Performance · Settings & System),
every page kept as a tab, old links redirect. Remove: AI Intelligence galaxy map + logo planet + solar-system BTC link
map, Radar page sweep, Overview breathing AI-core dial, drifting price lines background, Lab orbit / hexagon charts,
duplicated market board / live signals. **KEEP (owner): the spinning Earth globe, News Intercept dish + orbit calendar,
the logo animations unchanged.** Keep the Hesper Challenge page and its journeys; keep the "Lane" journeys look but
calmer; Results gets tabs + sample-size labels, track record kept. Stage 5 is built only after Stages 3-4, with
desktop + phone screenshots before anything goes live.

## V3.4 Stage 4 - AI/ML governance (26 Nov 2026, branch `stages-3-7`; NOT deployed)
- **Activation needs validation** (`ml/trainer.validate_candidate`, used by `save_bundle` and `import_bundle`): the file
  loads and holds that version with models, ≥ `MODEL_MIN_OOS` (30) out-of-sample predictions, a data range, a finite
  metric; any problem → stored INACTIVE (live model kept). Then the champion check (`CHALLENGER_ENFORCE`, on). Every
  decision in setting `model_activation_log` (last 400). `register(..., problems=)` - production callers always pass it (test).
- Nightly merge `outcome` {completed, held, failed_validation, failed_training, unverified, skipped_older, not_reached,
  not_trainable}, lists `invalid` / `held_by_champion`; held by the champion is not a problem, failed validation is.
- **Model registry** `services/model_registry.py` → `views/model_registry` (admin only, rules + rules test; every 2 h with
  the Lab, min 7200 s): per coin × TF version, trained at, data range, samples / OOS, models, top features, inputs,
  ensemble validation (Brier, ECE, precision / recall up / down, directional accuracy + n, ROC AUC), live hit of the last
  100 resolved forecasts vs OOS (drift at −2 se), status active / stale (> 48 h) / missing / held / invalid with reasons,
  last activation; `trade_quality` (closed record calls by confidence bucket, timeframe, market regime, net R + 95 %
  intervals - what calls earned, not next-candle hits); last nightly merge outcome.
- **ML shadow recommendations** (`ml_shadow.recommend`, in the Lab's `ml_shadow`): each trade filter on its own (its
  would-block vs its allowed calls, earlier / later half); "evidence supports enforcement (owner decision)" only with
  ≥ 100 blocked closed calls, 95 % intervals apart, worse in both halves, kept share within 10 points of design; runner
  stays in shadow (its runner result is not observed). Nothing is enforced automatically.
- **Strategy selection** `services/strategy_select.py`: measured suitability per strategy (main by TF × market regime,
  fast by category × regime; ≥ 30 trades and the 95 % interval above / below 0 = suitable / unsuitable, else unproven;
  setting `strategy_suitability`, refreshed with the Lab). `advise` → analysis `strategy_fit` {action TRADE | WAIT |
  NO TRADE | STRATEGY UNSUITABLE | INSUFFICIENT DATA, reason}; advisory only, the decision stays the one trade authority.
  The fast strategy steps aside on a coin where the main record holds the opposite side (`main_conflict`).

## V3.4 Stage 5 - six destinations + premium pass (26 Nov 2026, branch `stages-3-7`; NOT deployed)
- Menu = six destinations (`frontend/src/lib/hubs.ts` `HUBS`): Overview · Market Intelligence (AI Intelligence, Market
  regime, Risk, Coins, Money flow, News) · Opportunities (Signals, Fast radar, Radar) · Portfolio (Positions & risk, Trade)
  · Performance (Results, Community, admin: Hesper Challenge, Performance Lab, Backtest, Replay) · Settings & System
  (Settings, Alerts, System status, admin: Control room, Trade Guardian, Users, Share kit). Every page keeps its address;
  `components/HubTabs.tsx` shows the family tabs above each page; sidebar / tablet row / phone bar (Overview · Market ·
  Signals · Portfolio · More) light the destination of the current page (`hubOf`, aria-current; sidebar via
  `ADMIN_ALIASES` = `HUB_ALIASES`). Redirects /market, /opportunities, /performance. Old Tools/Admin menus and the
  control-room `AdminTabs` strip are gone (Share kit keeps its pair).
- New pages: `/regime` (`pages/Regime.tsx`: label, agreement, data quality, evidence table with `DataStatus`, pending
  change, log, Volatility & options + Traditional markets moved here), `/fast` (`pages/Fast.tsx`: Experimental banner,
  meme / alt `FastRadar category`, "How past appearances did"), `/system` (`pages/SystemStatus.tsx`, members: engine,
  market data, models, regime inputs; admin link to Control room). `components/DataStatus.tsx` (Live / Delayed /
  Estimate / Unavailable + legend).
- Signal cards: `components/SetupScore.tsx` (setup checklist 0-100 "not a chance of winning", parts, for / against,
  warnings, held-back reasons) + strategy fit line, from board rows `opportunity` / `strategy_fit` (`engine/futures.futures_view`).
  Live signals (journeys, calmer `.jo/.jq` CSS) now live on Signals (`LiveJourneys`, folded on phones, key `cia-sig-journeys`);
  AI Intelligence links there instead.
- Removed (owner-approved): Overview `ThinkingSpectrum` dial - RESTORED by the owner the same day (26 Nov, "include this with its time frames": dial beside the mood text, 15M/1H/4H rotation; `StatusPanel` is now a strip under both: regime, Fear & Greed, signals running,
  engine, market data with status tags), Radar page `RadarScope` sweep, AI Intelligence `PriceLines` + dead `LogoPlanet`,
  Lab orbit + hive (→ `ResultStrip`, `HeatGrid`), the Overview market board (→ link to Coins). **Kept (owner):** spinning
  Earth globe, News Intercept + orbit calendar, logo animations, Hesper Challenge page and journeys.
- Overview "My capital" shows today's drawdown (closed + open, UTC day). Portfolio adds `Exposure` (size, at risk to stop,
  BTC correlation of each position from public 1h candles, long / short exposure in BTC-linked coins). Results Quality adds
  recovery factor, "Paper results" label, closed count + date range, fees already taken off. Lab adds market-regime split,
  setup-checklist check, Fast strategy card; Control room adds `ModelRegistry`. Preview seed: market_regime,
  model_registry, fast radar categories / tracking, board rows opportunity / strategy_fit, perf_lab stage 3-4 fields.

## V3.4 Stages 6-7 (26 Nov 2026, branch `stages-3-7`; NOT deployed)
- `react-router-dom` 6.26.2 → 6.30.6 (open-redirect / XSS advisories; same major). Firebase 10.14.1 advisories
  (undici, grpc-js: Node-side packages, not used by the browser bundle) need a major Firebase upgrade that touches sign-in:
  left for an owner decision. `pip-audit -r requirements-worker.txt`: none. Secret scan: only the public web API key and
  test fixtures.
- Market regime step at most every `MARKET_REGIME_EVERY_S` (600 s; build ~0.1 s for 32 coins).
- `docs/operations.md`: deploy, rollback (code + env switches), DB compatibility (additive only), model rollback,
  restart / outage / failed-training recovery, what is never automatic.
- `tests/test_e2e_v34.py`: normal path is advisory only, poor-liquidity rejection, restart with an open paper position,
  stale regime never used. Exit study v3.4 (`results/exits-v34-latest.json`, 26 Nov): nothing passes after Holm
  (split_33 raw PASS, corrected FAIL; trend_20 / tp_tight clearly worse) → live exits unchanged.

## V3.5 Telegram cards (owner, 26 Nov 2026, branch `cards-v35`)
`services/cards.py` redrawn: 1280 x 1024 landscape (Telegram showed the tall 4:5 cards trimmed, hiding the logo / footer),
safe frame 64 px, audit section J look (graphite, one gold accent, green / red only for P/L, cyan only for AI, IBM Plex Sans,
no glow / mesh / gradients). Headline = NET price move; leverage ROI is a secondary line ("leverage magnifies losses too");
"Paper trading" line on every card; fewer than 300 closed = "too few to judge". Every text goes through `_t` (box recorded);
`layout_boxes` + `overlaps` power `tests/test_cards_v35.py` (no overlaps, inside the safe frame, long names / tiny prices / huge figures).
- 26 Nov 2026 (owner): phone More sheet solid (`#more-sheet .popover` opaque in v3.css; the page behind showed through and
  looked like repeated menu items); collapsed sidebar theme / help icons share `.side-ico` (equal centred boxes).
  Owner removal (testing mode, flag `remove_waiting_ena_26nov_v31`, `owner_removals.remove_waiting_and_ena_26nov`): record
  calls still WAITING for entry (fill PENDING) published since 25 Nov 18:00 Dubai + their bot / challenge orders (reserved
  cash back), and the challenges' ENA/USDT trade(s) since then (balances set back); copies in `removed_*`.
- Telegram approval (owner, 26 Nov 2026: "keep everything autopost - except the wins and trades"): "Ask me before posting"
  holds only `telegram.APPROVE_KINDS` (win, wins; owner 11:10: daily free signal auto too); briefings, news heads-ups, week7 / weekly reports and
  the daily free trade's RESULT (win or loss - never held back) post directly (`needs_approval`).

## V3.5 logo (owner, 26 Nov 2026: chose the neural arc + C + rising arrow + "AI" + gear design; "brighter, HD, gold, 3D, crystal glass")
- `frontend/brand-source/make_logo_v35.py` → `logo-v35.svg` (graphite glass tile), `logo-v35-mark.svg` (bare mark) and
  `src/data/logoV35.ts` (the five parts as strings, ids prefixed `__P__`, replaced per instance). 3D = SVG lighting
  filter `metal` (bevel + two speculars + drop shadow) + two glass shine passes (`shine`, `streak`) per part.
  `render_logo_v35.cjs` (Playwright) → brand/logo-{96,192,384}.png(+webp via Pillow), brand/logo-art-{192,384}.webp
  (mark on a round graphite disc), icons/* (tile; apple / maskable = mark on full-bleed graphite), favicon, og-image,
  backend/app/assets/logo.png + logo-art.png. Old `make_logo.py` / `render_logo_assets.cjs` are the previous logo.
- `components/Logo.tsx` `LiveLogo` (also AnimatedLogo / HeroLogo / LogoSpinner): inline SVG, each part moves on its own
  (v3.css "V3.5 logo"): 1 neural arc rocks ±4° (`lg5-neural`), 2 C breathes (`lg5-c`), 3 arrow draws itself + head pops
  (`lg5-line` / `lg5-head`, its dark cut too), 4 "AI" floats (`lg5-ai`), 5 gear turns (`lg5-gear`, inside the fixed
  `gearClip`). Still under prefers-reduced-motion. `Logo` = still PNG. Manual screenshots retaken (member preview) + PDF rebuilt.
- **Android app update prompt** (owner, 26 Nov 2026): `frontend/package.json` "apkLevel" (raise by hand only when the APK
  itself changes: icon, name, Android settings) → deploy.yml puts it in the TWA start URL `/?apk=<level>` and in
  `/download/android.json` `level`. `push.ts` stores the installed level (`cia-apk-level`; opened from the app without it and
  nothing stored = old APK = 1; query removed). `NotifyHelp.AppUpdateBanner` (under the header, Android app only, installed <
  newest): "New app version ready" + Update (APK link) / Later (3 days); Settings → About "Update available". Same signing
  key, so installing over the old app keeps the sign-in. Level 2 = V3.5 logo.
- 26 Nov 2026 (owner): phones start in Compact density (`appearance.densityChosen`; an explicit choice in Settings is kept;
  index.html applies the same rule before the first paint). Home-screen icon: manifest / apple-touch-icon URLs `?v=35`;
  index.html marks an install that already had saved data `cia-installed = old`; `NotifyHelp.IconUpdateBanner` (standalone,
  old, not the Android APK): iPhone "delete and Add to Home Screen again" (iOS never refreshes a home-screen icon), Android
  Chrome "updates by itself within about a day" + reinstall steps; Got it / Later (3 days). `.mood-grid` one column
  `minmax(0,1fr)` below 1024 px (the mood card was wider than 280 px phones).
- **Android notifications fix** (owner, 26 Nov 2026: testers could not turn notifications on in the APK). Cause: Google's
  androidbrowserhelper marks "asked" (`PrefUtils.HAS_REQUESTED_NOTIFICATION_PERMISSION`) the first time the website asks;
  one dismissed / declined Android question then reads as BLOCK on the website for good, and the site auto-asked on load
  (surprise dialog). Fix (apkLevel 3): `scripts/android_force_chrome.py` patches the APK: LauncherActivity asks
  POST_NOTIFICATIONS itself once at start on Android 13+ (`shouldLaunchImmediately` false → `launchTwa` after the answer;
  pref `cia_notify.asked_at_launch_v1`); `NotifySettingsActivity` (deep link `cryptoai://notifications`, framework APIs only)
  asks again while Android allows it, else opens the app's notification switch, then returns to `/settings?notify=on|off`.
  Website: `push.appNotifyLink()` (intent URL, fallback `/settings?notify=update` on older apps); `NotifyPrompt` never asks on
  load (tap only), registers the phone silently once allowed, shows "Notifications are off for this app" with Turn on
  notifications (level 3) / Update the app (older), Later 3 days (`cia-notify-fix-later`); Settings + Alerts buttons use the
  link when blocked; ANDROID_STEPS rewritten; `.notify-solid` (opaque). Java checked with javac + stubs (no SDK here).
- Notifications fix v2 (owner test 26 Nov 20:53: "Turn on notifications" only reloaded the app): the app-level switch was on
  but a notification CHANNEL (the site's, e.g. "General") was off or the browser still held the old "blocked" answer.
  `NotifySettingsActivity.enabled()` now also requires no channel at IMPORTANCE_NONE (Android 8+); allowed-but-channel-off
  opens the app's notification settings; `back()` restarts the app (NEW_TASK | CLEAR_TASK) so Chrome re-reads the
  permission. `?notify=on` while the page still reads blocked → "close the app fully and open it again". apkLevel 4.
- Notifications fix v3 (owner 21:04: still only reloads - the website's intent link never reached the app, Chrome fell back
  to the page). apkLevel 5: the LAUNCHER itself shows a native AlertDialog "Notifications are off · Turn on / Not now" at
  start whenever the permission, the app switch or any channel is off (`ciaNotifyOff`; Not now = 24 h `cia_notify.later_until`);
  Turn on = ask Android while it allows, else the app's notification settings; the TWA launches after (Chrome re-reads the
  permission). Website fallback `/settings?notify=reopen` → "close the app fully and open it again". `push.reportFix` writes
  `user_state.push_error` {stage notify-fix, code, perm, level}; `push-errors.yml` prints it as job notices.
- Notifications fix v4 (owner's phone = Android 10: no runtime question; the phone allowed notifications but CHROME's own
  site setting for the origin was blocked - push_errors 20:45 "permission denied", Chrome/158, before it ran in Samsung
  Internet). apkLevel 6: `NotifySettingsActivity` with the phone allowing → opens the browser's site settings for the app
  (`com.google.androidbrowserhelper.trusted.ManageDataLauncherActivity`, same as the "Site settings" icon shortcut) and
  finishes; website `NotifyPrompt` re-checks permission on focus / visibility / every 2 s while the message shows and
  registers the phone once allowed (`reportFix("granted-on-return")`).
- Notifications fix v5 (owner 22:48: Chrome's site page showed Allowed, the app still said "blocked in phone settings").
  apkLevel 7: `NotifySettingsActivity` stays behind Chrome's site page and on `onRestart` (person came back) restarts the
  app fully (`back()`, CLEAR_TASK) so Chrome re-reads the setting; Settings → Notifications card re-checks the permission
  on focus / visibility / every 2 s (it read it once at mount, so it kept saying "blocked") and registers the phone at once.
- Notifications diagnostics (26 Nov 23:20, apkLevel 8): owner still blocked after v5. `push.reportFix` used to run before the
  sign-in was ready (no uid → nothing saved, so no report since 21:26); now waits ≤ 20 s and saves permission + Permissions
  API state, standalone/tab, referrer and the app's own view (`?d=`: sdk, app switch, each channel id:importance, "site" =
  went via Chrome's site page). Read with `push-errors.yml`. Signature vs assetlinks checked (`twa-probe.yml`): match.

## V3.5 per-timeframe quota (owner, 27 Nov 2026: "a quota for each time frame rather than limited signals on all time frames")
Ops review `scripts/ops_review.py` (workflow `ops-review.yml`, counts only, annotations): 30 h after the 26 Nov update only
6 calls (all 12h shorts, open, in loss); 15m held back mainly by GRADE A ONLY (~20/day before and after); the portfolio
limit held back 5 x 4h + 1 x 12h (six 12h shorts filled the shared 6R direction / 5R BTC-correlated limits); nothing broken.
Owner chose 3 per timeframe and keep the shared safety. `portfolio_risk.LIMITS.tf_quota` (env `PORTFOLIO_TF_QUOTA`, default
on) + `max_tf_side_r` 3 (`PORTFOLIO_MAX_TF_SIDE_R`): record calls (`record_gate` → `check(..., timeframe=)` →
`_check_tf`) are limited per timeframe and direction (remaining R, break-even trades count 0, pending 1); the shared open /
direction / correlated limits no longer apply to the record. Kept shared: 1R per coin across timeframes, no long + short on
one coin, the drawdown brake (halt / probation halves the quota). Bot / challenge books (`book_check`) keep the shared
limits. Same-side cap 12 (`combo_gates`): each timeframe may still open while it has < `SAME_SIDE_TF_QUOTA` 3 running calls
on that side (was 1). Tests `tests/test_tf_quota_v35.py`.
- Overview mood dial empty on open (owner, 27 Nov 2026: "loads only after going to another page and back"): `lib/edge.ts`
  skipped views registered while the first edge poll was still waiting for the sign-in token (`busy`) until the 30 s
  timer; now `again` re-polls right after, and the poll waits for `auth.authStateReady()` instead of falling back to
  Firestore for 5 min when the sign-in is not restored yet.
- Fast radar 1H + 4H (owner, 27 Nov 2026: "make 1hr and 4hr live"): `fast_radar.features(k, btc, bar_h)` (24 h / 7-day
  windows in bars, `tf`, `short_history`), `closed_rows(..., bar_ms)`, `_scan_4h` (closed 4h candles of the coins the 1h scan
  reached, Binance / MEXC "4h"; judge + liquidity / BTC-regime warnings; no 1h-only detections) → `views/radar.fast.tf_4h`.
  Tracking and the isolated paper strategy stay on 1h. UI: `FastRadar` 1H / 4H switch per card (localStorage
  `cia-fast-tf-<category>`), meta line on its own row so both cards align. Seed `fastRadar().tf_4h`. Test in
  `tests/test_fast_radar_v33.py`.
- Looks switch (owner, 27 Nov 2026: "one small round switch"): `TradeJourneys.LookCycle` = small round gold button
  (`.look-cycle`), each click moves to the next look. Live signals (`SignalJourneysV2`, key `cia-journeys-look`): Lane ·
  Rail · Race track (`.rc-*`) · Liquid tubes (`Tubes`, `.tb-*`) · Target (`Target`, `.tg-*`). Overview mood dial
  (`Instruments.MoodDial`, key `cia-mood-look`): Spectrum (`ThinkingSpectrum`) · Liquid orb · Chronograph · LED stadium
  (`.md-*`). Same data, animations off under reduced motion.
- **Quant desk** (owner, 27 Nov 2026, `/desk`, Market Intelligence tab after AI Intelligence, members; `pages/Desk.tsx`,
  CSS `.qd-*` in observatory.css, dark terminal look in every theme): owner's reference = a trading-bot terminal video;
  same layout, ONLY our data (track_record, `/decisions` = views/decisions_recent, dashboard_1h, BTC klines, live prices).
  Panels: record, payoff bowtie, model book (BTC 1h + running BTC call band), running total, phase portrait (running calls),
  Live R streams (replaced the neural-shell torus, owner 28 Nov: every running filled call's R over the last hour, history
  from public 1m klines then live price every 2 s, Stop / Entry / TP1 lines, labels pushed apart), live trades, quant metrics, edge significance (R histogram, 95 %
  range, "TOO EARLY" < 30), decision trace, signal arrival heat grid. Seed `views/decisions_recent`.

## v3.6 autonomous pass (29 Nov 2026, branch `fable-autonomous-v36`, PR #3; owner approved and merged 29 Nov, Results page left untouched)
Report `docs/audit/v36-autonomous-report.md`. (1) Research anchor models: `research_verdict.restore_anchor_models` (the frozen
copy re-activates the newest pre-holdout version per series - nightly retraining had emptied the study base: 13 of 22 15m
series left on 29 Nov) + `anchor_versions` kept by `trainer.prune_files` (`RESEARCH_ANCHOR_KEEP`, default on; files would
have been pruned from 2 Dec). (2) `views.record_quality` → `track_record.live.quality` (whole record: one outcome class per
call, TP1-3 / stop rates, expectancy % and R with 95 % interval, drawdown, verdict only ≥ 30) + `live.by_side`;
owner 29 Nov 10:06 (after "don't change the result page"): approved once told the numbers stay the same - `ResultsBoard.Quality`
uses the engine figures for "since start" (it derived them from the newest 150 rows) and adds ONE line "Targets reached: TP1 / TP2 /
TP3 / stopped before any target / average per signal in R". Nothing else on Results changed; preview seed `live.quality`. (3) Study `python -m app.research tpsl-v36`
(`research_tpsl_v36.py`, workflow `research-tpsl-v36.yml`, `results/tpsl-v36-latest.json`, 522 test calls, base +8.8R /
DD 39.2R): stop 0.75x / 1.25x / 1.5x, single exits at 1R / 1.5R / 2R, 50/50 at 1R+2R, same-candle order - none passes →
TP/SL unchanged. Sessions carry no information. Longs lose on both parts (tune -0.106R, test -0.216R, intervals below 0);
"skip longs" raw PASS (+8.8 → +39.4R) but FAIL after Holm over 39 tests → not live, watch `by_side`, next study = long
side by regime. `research_exits.follow_x` options `stop_scale`, `same_bar`; replay returns `coverage` (series in / out).

## v3.7 security pass (29 Nov 2026, branch `security-v37`)
Rules re-read end to end. Fixed: `views/alerts` (the owner's alert rules + events) and `views/backtests` were readable by every
member though no member page uses them → admin only; members may queue only `test_push` jobs (`backtest` / `replay` are admin
pages since v2.76; the rules still let members queue them). Rules tests updated. Checked and fine: users (status / end date /
history / rewards never member-writable), referrals, usernames, payment proofs, paper accounts (`validPaper`), alerts, presence,
push tokens, config, admin / owner docs; auto-trade settings are clamped by the engine (`autopaper.settings_of`); Worker CORS
is an allow-list. Left as notes (no change): `user_state/{uid}` and `auto_paper/{uid}` have no shape / size check (own doc only);
a member can still spend shared free-plan writes by creating many `jobs` / `paper_trades` docs (the engine limits jobs per
person per day but each refused job still costs it one write) - a per-member pacing doc like `post_meta` would close it.
- **Write pacing step 1 (29 Nov 2026, live; branch `pacing`):** every member write of a practice account (`paper/{uid}_futures`,
  `_spot`) carries `w_day` (UTC day) + `w_n` (writes that day) via `writeShapes.pace` (`put(tx, acc, patch)` in `paper.ts` /
  `paperFutures.ts`; a reset keeps the count); a trade record is saved in a small transaction with a counted account write
  (`saveTrade`: +1 account write per trade). Client limit `PAPER_WRITES_PER_DAY` 1500; "checked at" housekeeping stops 300
  before it. Rules unchanged in step 1. **Write pacing step 2 live 2 Dec 2026** (PR #6, branch `pacing-rules`, fast-forwarded to main):
  the rules enforce it (`pacedWrite`: count +1, ≤ 1500 / day; a trade record only with a counted account write,
  `accountCounted`; rules tests pass). A tab opened before 29 Nov and never refreshed must be refreshed once to keep
  practice trading. Still open after step 2: `user_state`, `auto_paper`, `presence`,
  `jobs`, `alerts`, `push_tokens`, `user_coins` have no daily cap (a full fix = one per-member counter doc touched by every
  write, which doubles member writes; or the Blaze plan).
- **Ask Cintel v3.7 (29 Nov 2026, branch `chat-v37`):** Worker `/chat` with `stream: true` answers as server-sent events
  (`askStream`: `{t}` chunks, final `{done, left, replace?, error?}`; Gemini `streamGenerateContent?alt=sse`,
  `thinkingConfig.thinkingLevel` "low", retried without it on 400; old non-stream path kept). New `SYSTEM` prompt: may explain
  trading concepts and how the app works; data is never instructions; no advice / predictions / invented numbers. Output
  `guard()` (advice, price forecast, profit promise; a negation just before a match is allowed) replaces the answer with a
  safe line. App: `chat.askAIStream` (+ `appData`: briefing, running signals, record summary on every page), `AskAI.tsx`
  = chat look (avatar rows, live text + caret, Stop, greeting, follow-up chips, bold / lists, growing input, conversation in
  sessionStorage `cia-chat-<uid>`). Engine: `ai_advisor.clean_text` also refuses `ADVICE_RE` / `FORECAST_RE` (briefing,
  coin reports, advisor notes, Guardian). Tests `tests/test_ai_text_v37.py`.
- **No practice win message** (owner, 3 Dec 2026): the win card on Trade (`.win-toast`, `cheer` state in `TradeTerminal`) is removed; nothing shows when a practice trade closes in profit.
- **Tabs re-arranged (owner, 29 Nov 2026, branch `tabs-v37`):** `hubs.ts` Market Intelligence = AI Intelligence · Market
  regime · Risk · News · Money flow · Coins; Opportunities = Signals · Radar · Fast radar; Portfolio = Positions & risk ·
  Trade · Community; Performance = Results · Quant desk · admin pages. Results tabs = Track record · Signal log · Demo bots;
  the practice Leaderboard moved to Community (`/community?tab=leaderboard`, tabs Posts | Leaderboard; old
  `/results?tab=leaderboard` redirects). Addresses unchanged.

## Performance upgrade brief (owner, 2 Dec 2026; report = Claude Docs "Stage 1 report: why so few trades + ROI audit")
Owner choices: investigate first, loosen a filter only on a test pass, test models (no swap, no RL / heavy deep models now),
risk unchanged (no 0.25 % default exists in code), allocated capital = the trade's margin, monthly records public and frozen,
Hesper entry on the Trade page, 2-3 card designs to choose from. **Stage 4 winners go live WATCH-ONLY first and are switched on
only after the forward holdout (300 closed, ~mid-March 2027 at ~2.8 closed / day) confirms them.** Never read outcomes of
held-back calls from 26 Nov on to pick rules (holdout).
- Stage 1 findings (ops review 2 Dec, 26 Nov-2 Dec): 26 published (25 shorts), 270 held back - GRADE A ONLY 177, volume wall 32,
  portfolio limit 19, bigger trend 18, costs / fees 17, BTC shock 5, sweep 2. Edge test passes on 0 of 32 coins.
  Stage 4 tests to register: grade-B shorts 15m / 1h, TF quota 3 vs 4 / 5, volume wall alone, pooled trade-outcome model
  (LightGBM vs CatBoost, with / without regime).
- **Stage 2 live 2 Dec 2026 (branch `stage2-records`):** `services/monthly_records.py` (Dubai calendar months, calls CLOSED in
  the month, net; a finished month frozen once in setting `monthly_records` 6 h after it ends (`GRACE_MS`), `METHOD` version,
  never recalculated; running month `in_progress`; `days()` = per-Dubai-day buckets) -> `track_record.monthly`,
  `track_record.live.days`, `public_record.monthly` (no new Firestore docs / rules). UI `components/MonthlyRecords.tsx`
  (Results + `/record`, CSS `.mr-*`), `ResultsBoard` periods All / Today / Yesterday / 7 Days / 30 Days / 90 Days / Custom (owner wording, 2 Dec)
  (whole Dubai days from `live.days`; `onRange` narrows the Track record list, open rows always listed). ROI wording: bot
  trades "Price move" + "ROI on margin" (`info.roe_pct`), bot "Account return", `PositionGrid` "Unrealised PNL / ROI",
  "Allocated (margin)", practice journal realised ROI (`roe_pct`). Tests `tests/test_monthly_records.py`; seed `sampleMonthly` / `sampleDays`.
- **Stage 3 part 1 live 2 Dec 2026 (branch `stage3-cards`; owner picked the mix: design A for one trade, design C for lists;
  mockups were scratch files):** `components/TradeCards.tsx` - one shape `TradeView` for any trade; `TradeCard` (A: P&L +
  ROI on the allocated margin, 8-cell grid, `TradeRail` stop -> entry -> TP1-3, Why / What happens next / At risk now,
  Details fold = TRADE FACTS apart from AI COMMENT + grade note) and `TradeList` (C: rows open the same body). CSS `.tcd-*`,
  `.tcl-*` (observatory.css). Hesper Challenge + Last Stand use them (`Rich.tsx` `openView` / `pendingView` / `closedView`,
  fixed template sentences from engine numbers, `EXIT_WORDS`; closed challenge trades store no stop / targets, so no rail).
  `components/HesperEntry.tsx`: entry card on the Trade page (`.hx-entry`) + member route `/challenge` (`ChallengeGate`:
  admin -> `/rich`, members only while `config/hesper.visibility` is members, else `/paper`; rules unchanged);
  `hubs.ts` Trade tab `also: ["/challenge"]`. STILL TO DO: the same card / list on Signals, Demo bots, practice
  positions and the Results list; then Stage 4 tests and Stage 5 consistency pass.
- **Members' own Last Stand (owner decisions, 2 Dec 2026; NOT built yet):** each member may run a personal Last Stand
  challenge with virtual money (Last Stand rules only - no "steady" mode; label clearly: virtual, most runs end in
  liquidation), build AFTER the Stage 3 cards are finished, on the auto-trade path (own challenge balance beside the practice
  account, one run per member, daily start limit; never one engine copy of `LastStand` per member - round time / free-plan
  writes). Personal runs appear on the Community leaderboard by username only. Uses `TradeCard` / `TradeList`.
  Owner 2 Dec: ONE personal run at a time per member (Claude's default: up to 3 starts a day unless the owner says otherwise).
- **Stage 3 part 2 live 2 Dec 2026 (branch `stage3-part2`):** `lib/tradeViews.ts`
  (`openTradeView`, `closedTradeView`, `copiedWhy`, `EXIT_WORDS`: engine position / closed trade -> `TradeView`; Rich.tsx
  and Bots.tsx both use it). Demo bots: open positions = `TradeCard`, closed trades = `TradeList` (`.bot-trades`; the
  prediction tracker keeps its table). Signal card (`TradeCall`): the 4-cell metric strip became the 8-cell `.tcd-grid`
  (entry, current price, stop, next target, leverage, risk / reward, published, open for); everything else on the card kept.
  Deliberately NOT converted: the Results record list (rows already open `RecordSheet` with the admin controls) and the
  Trade terminal's position rows (they carry the close / TP-SL buttons).
- **Members' own Last Stand live 2 Dec 2026 (branch `member-stand`, PR #7; owner "go live"):**
  `services/mystand.py`. ONE reference book `CallBook(LastStand)` (state `standbook_state`, tables `standbook_runs/_trades`,
  unlimited slots, sized for a fixed $1M balance, `BOOK_CHECK` False, never rests / ends; `adjust._hesper` and
  `worker.coin_busy` include it) takes every fresh grade-A call with Last Stand leverage and exits. A member's run is a
  ledger (`member_stand` state JSON per uid, `member_stand_runs`, `member_stand_trades`): `sync` gives the member a share
  `k` of each position the book opens while their run is live (5 slots, one per coin, 15 % of the balance at the stop,
  margin <= free cash, portfolio `book_check` on their own trades, 4 h rest after 2 losses); every later cash flow of the
  book position x k (`cash_back`). A test proves a member run equals a real Last Stand to 1e-9. Differences on purpose:
  a pullback call is joined when its limit fills; positions opened before the member's start are never joined; an
  expired member's run keeps running but takes nothing new. One run at a time, `STARTS_PER_DAY` 3 (UTC), start 5-100,000.
  Worker step `member_stand` (after `laststand`; `MEMBER_STAND=0` off). Jobs `stand_start` {amount} / `stand_stop` /
  `stand_close` {id} (rules: members, params.uid == themselves; the engine takes the person from the signed email).
  View `views/stand_u_<uid>` (private like alerts_u_; written only when changed; not on the edge), board inside
  `views/leaderboard.stand` (usernames only, best balance multiple). Pushes open / close / run end (url `/laststand`).
  UI: `pages/MyStand.tsx` (route `/laststand`, Trade tab), `HesperEntry.MyStandEntry` card on Trade,
  `Leaderboard.StandBoard`. Tests `tests/test_mystand.py`, rules test "my last stand: ...". Seed `myStand()`.
- **Stage 4 study done 2 Dec 2026 (branch `stage4-tests`; research only, no rule changed):**
  `python -m app.research_stage4` (`research_stage4.py`, workflow `research-stage4.yml`, `research-results/results/stage4-latest.json`,
  tests `tests/test_research_stage4.py`). 1001 unseen calls before guards; baseline = today's pipeline (grade rules, bigger
  trend, volume wall, sweep 6 h, BTC shock 12h z1.5 6h, drift + volatility, quota 3 per timeframe and side COUNTED IN CALLS -
  stricter than live, which counts remaining risk - loss stop 3R / 6R): 389 calls, -13.2R, DD 43.5R (4h -15.7R / 220,
  1h -7.1R / 28, 12h +4.6R / 106, 15m +3.6R / 13). 15 registered verdicts, Holm: **nothing passes**.
  Grade-B shorts 1h: on 1h -7.1R -> +8.9R (28 -> 124 calls, both halves, DD 12.2 -> 8.5, bootstrap 98 %) = raw PASS, FAIL
  after Holm; added calls +0.10R, 57 % won. Grade-B shorts 15m: 13 -> 172 calls, +3.6R -> +13.5R, added +0.08R / 58 % won,
  FAIL (drawdown 2.1 -> 11.2R, bootstrap 74 %). The "all timeframes" verdict cannot pass for either: 15m / 1h test calls
  lie only in the later half. Volume wall removed: FAIL (-13.2 -> -14.6R, DD 49R; the calls it holds back average -0.015R) -
  keep it. Quota 4: +58 calls at +0.18R, -13.2 -> -4.3R, INCONCLUSIVE (62 differ); quota 5: +100 calls at +0.12R, both
  halves better, bootstrap 83 % -> FAIL. Pooled outcome model (walk-forward 30-day blocks, keeps 70 %): LightGBM -13.2 ->
  +3.4R, DD 43.5 -> 27.4R, both halves, bootstrap 94.7 % (just under 95) -> FAIL, AUC 0.516; with regime inputs worse
  (AUC 0.54 but -6.2R); CatBoost FAIL (80 %), CatBoost + regime FAIL. Owner rule (loosen only on a pass) -> no change.
  Already measured forward without any switch: grade-B calls ("GRADE A ONLY") and quota-blocked calls ("PORTFOLIO LIMIT")
  are followed in `rejected_signals`; candidates to register for the forward-holdout confirmation (300 closed, ~mid-March
  2027): grade-B shorts 1h, grade-B shorts 15m, quota 4 / 5, the LightGBM filter (needs a shadow score on live calls first).
- **Grade-B short TEST BOTS (owner, 2 Dec 2026, "go for 3" = demo bot only, after the Stage 4 study; branch
  `stage4-tests`; live 2 Dec 2026, owner "go live"):** the public list and
  the record stay grade A only on 15m / 1h. `analysis.TEST_B_SHORT_TFS` (env, default "15m,1h"; "" = off): a grade-B SELL
  held back by "GRADE A ONLY" (decision, flags and `rejected_signals` logging unchanged) is offered as private analysis
  field `test` {decision, grade B, kind b_short} only when `analysis.test_offer` says every later public check would pass
  (fresh data, no news pause, safety switch readable / not paused, no opposite call running on 15m, entry guards: sweep,
  BTC shock, capital protection; the record's portfolio quota is NOT applied - the bot has its own book limits).
  Bots `bots.TEST_B_SHORT_BOTS` = `futures-test-bshort-1h` / `-15m` ("Test bot 1H / 15M · grade-B shorts", grades "B",
  `test_only` + `demo_only` (own plan, no record mirror), 20x safe leverage, signal-bot exits, 200 / 250 candles), added
  once (flag `test_b_short_v32` in MIGRATION_FLAGS; env `TEST_BOT_B_SHORT=0` skips, tests/conftest does; removing one
  sticks). `bots.demo_view`: a `test_only` bot sees ONLY the test call (never a public or demo call); `_policy_bot` leaves
  its grades. Demo bots page: badge "Test · not in our results". Never in the record, Results, Telegram, auto-trade,
  Hesper / Last Stand. Compare with the 1h / 15m signal bots when the forward holdout unlocks. Tests `tests/test_b_short_bots.py`.
- **Stage 5 first pass (live 2 Dec 2026, branch `stage4-tests`, with the test bots):** scan of 35
  pages x 3 widths (1440 / 390 / 320, member + admin preview; scratch `scan.cjs`): no sideways scroll, no page errors, no
  empty pages, no "undefined / NaN" text. Wording made one: "Realised / Unrealised P&L" (Trade assets said Realized),
  "ROI" (Trade positions said ROE), "P&L" (not P/L), "Stop-loss" / "Take-profit" (Backtest, Auto-trade). Left as is on
  purpose: "Mark price" in the exchange-style position block vs "Current price" on trade cards; the Results record list
  and the Trade terminal's position rows keep their own layout (admin / trading controls).
- **Stage 5 wording, part 2 (owner "2 - confirmed - go live", 2 Dec 2026, branch `price-wording`, live):** one name for the
  live price: "Current price" (position block `PositionInfo`, Trade position drawer, Paper spot assets; "Current" in the
  tight Trade position rows / spot table header) - "Mark price" is no longer shown. Item 1 (owner: "you decide"): the
  Results record list and the Trade terminal's position rows KEEP their own layout (Claude's decision: the Results rows
  open the record sheet with the admin controls and the owner has twice asked to leave Results alone; the Trade rows are
  the working controls - TP / SL, Close 50 %, Close all - and the explaining card would push them down on phones).
- **Live monitor** (owner, 2 Dec 2026): research tools read `frozen_copy` (nothing after the 26 Nov holdout start), so the
  weekly check-up saw no new results. `app/live_monitor.py` (workflow `live-monitor.yml` → `research-results/results/
  live-monitor.json`): read-only snapshot of the LIVE record (as on Results) since the record start and last 7 days - per
  timeframe published calls (open, long / short, closed win rate / avg / total net R), calls each filter held back, each
  bot's closed trades (count, won, P/L, avg R), `filter_off_revoked|15m`. MONITORING ONLY: never used to choose or tune
  a rule (that would spend the holdout). Test `tests/test_live_monitor.py`.
- **Challenges wait for the record's entry** (owner, 3 Dec 2026: a grade-A SOL call showed "waiting for entry" but Hesper /
  Last Stand were already in it and the admin could not close it): `Hesper.candidates` takes only calls with
  `fill_status = 'FILLED'`, fresh from `COALESCE(filled_at, created_at)` (30 min), entered at the live price (no own
  pullback limit any more). Applies to Hesper, Last Stand, the members' book (CallBook) and so every member run. Cause:
  calls with the nightly confirm / pullback entry rule are BUY / SELL but PENDING, and the challenges entered them at
  market. One-time `owner_removals.remove_unfilled_sol_3dec` (flag `remove_sol_3dec_v37`): those SOL/USDT entries from
  3 Dec (call not filled when entered) out of every challenge and member run, balances set back, copies in
  `removed_challenge_trades`; the record call stays. Test `tests/test_remove_sol_v37.py`.
  Members' auto-trade the same (owner "fix that too"): `autopaper.entry_reached` - only rows whose record call is OPEN,
  same side, FILLED; `worker._auto_paper` refreshes each row's `call` from the record every run (analyses are cached).
  4 Dec 2026: the SOL 3d entry was still there next morning (the removal's result was lost with a state copy while its
  done-flag survived via the Firestore mirror). Now worker step `challenge_unfilled` (`owner_removals.heal_unfilled`, every
  round, before `hesper`): any OPEN position in Hesper / Last Stand / CallBook / member runs whose record call is still not
  FILLED is refunded as if never taken (copies in `removed_challenge_trades`); positions on filled calls never touched.
- **Lost engine data on restart (4 Dec 2026; owner: a won SUI call, already on Telegram, vanished from Results and the
  challenges).** Cause: the engine state had grown to 8.4 GB (7.7 GB old model files, 1706 files) against GitHub's 10 GB
  Actions-cache limit; GitHub evicted the NEWEST hourly saves (least recently used - read-only probes restoring a cache
  also refresh its "last used"), so the 13:55 Dubai restart came back on the 10:00 copy and ~4 h of record rows, bot and
  challenge trades were lost (also the 3 Dec SOL removal). Fixes: `trainer.prune_files` keeps inactive versions 1 day
  (`PRUNE_KEEP_DAYS`), ends the scalping-rebuild hold once `scalp_backfill_v1` is set, deletes orphan model files; worker
  step `prune_models` every 6 h; `scripts/tidy_caches.sh` keeps only the 2 newest `engine-state-*` caches after every save
  (engine.yml each hour, train.yml merge), manual `tidy-caches.yml`; `worker.rollback_check` (before the first step: this
  DB's last round > 15 min old and Firestore `admin/engine_heartbeat` newer by > 10 min → setting `state_rollbacks`, engine
  error, admin push "Engine restarted from older data"). Avoid many read-only probes restoring `engine-state-` caches.
  Tests `tests/test_state_rollback_v37.py`.
- **SUI restored (owner, 4 Dec 2026):** `owner_removals.restore_sui_4dec` (worker, once, setting `restore_sui_4dec_done`): the 15M SUI
  short lost in the state rollback is put back from the Telegram post (entry 0.6456, TP2 0.6347; stop / TP1 / TP3 solved from the
  bots' +1.40 % = `sui_levels`, marked estimated). Publication candle = the 15m bar 05:45-07:45Z nearest the entry whose replay on
  stored candles closes TP2/TP3 in profit before the 08:42Z post; else nothing written. Then the 15m signal bot and Hesper / Last
  Stand get the closed trade (own sizing, later balances shifted). Payload / info `restored`. Test `tests/test_restore_sui_v37.py`.
  `fix_sui_4dec` (once after it, setting `fix_sui_4dec_done`): the 2R TP3 estimate was reached on candles, so the row
  closed TP3 - set back to the posted outcome (TP2, rest at TP1, +1.40 % gross, closed +1 h, TP3 = 3R estimate), books scaled.
