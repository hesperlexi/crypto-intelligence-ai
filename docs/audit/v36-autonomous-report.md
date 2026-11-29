# v3.6 autonomous development - report (29 Nov 2026)

Branch `fable-autonomous-v36`, based on production commit `7dbadf4` (main, 28 Nov 2026). Nothing merged, nothing deployed,
no production data changed. Research ran read-only on a private copy of the engine state with the forward-holdout
period removed (workflow `research-tpsl-v36.yml`, results on branch `research-results`, `results/tpsl-v36-*.json`).

## A. Executive summary
- The engine is in good structural shape (one exit simulator shared by record, bots and research; net-of-fee results;
  fail-closed guards; holdout discipline). Two real defects were found and fixed; one research finding needs an owner decision.
- **Fixed 1 - research was silently losing its models.** Since the holdout began (26 Nov) the nightly retraining replaced
  every model; the research copy deletes everything created inside the holdout, so a retrained series had no model left.
  On 29 Nov only 13 of 22 15m series and 8 of 22 4h series were still in any study (146 test trades instead of 522), and
  the 7-day file prune would have deleted the last pre-holdout model files from 2 Dec - after that neither research nor
  the 300-call holdout confirmation could run. Now the research copy re-activates the newest pre-holdout model of each
  series, and the engine never prunes those files (`RESEARCH_ANCHOR_KEEP`, default on). Coverage after the fix: 47 of 48.
  **Time-critical: the prune protection only works once this branch is live.**
- **Fixed 2 - result quality figures were computed from the newest 150 rows only** (in the browser). Past 150 closed
  signals they would have drifted from the real record without any warning. They are now computed by the engine on the
  whole record (`track_record.live.quality`), with one outcome class per call, target hit rates and R-based figures.
- **TP/SL: the existing method is retained.** Nine alternatives were tested on 522 unseen calls; none passed.
- **Finding for the owner: long calls lose.** See D.

## B. Architecture changes
None structural. Additive only: `views.record_quality`, `live.quality` / `live.by_side` in `views/track_record`,
`research_verdict.restore_anchor_models` / `anchor_versions`, `trainer.prune_files` keep-list, one config switch.
No schema change, no Firestore rule change, no new documents, no extra reads or writes.

## C. TP/SL study (python -m app.research tpsl-v36)
Baseline = the live pipeline on the same out-of-sample calls (15m / 1h / 4h), net of 0.15 % costs and funding.
Test part: 522 calls, +8.8R total (+0.017R per call), max drawdown 39.2R, TP1 reached by 50 %.
Choosing part (earlier 70 %): 1,977 calls, -75.2R (-0.038R per call).

| Variant | Test total R | Max DD R | Bootstrap better | Choosing part R | Verdict |
|---|---|---|---|---|---|
| live rules (base) | +8.8 | 39.2 | - | -75.2 | - |
| stop 0.75x | -15.5 | 61.1 | 21 % | -97.8 | FAIL |
| stop 1.25x | +10.9 | 32.5 | 54 % | -10.5 | FAIL (not better in both halves) |
| stop 1.5x | +5.2 | 41.2 | 41 % | -2.5 | FAIL |
| single exit at 1R | +4.4 | 48.4 | 39 % | -95.8 | FAIL |
| single exit at 1.5R | +25.4 | 47.5 | 72 % | -94.4 | FAIL (drawdown, worse on the choosing part) |
| single exit at 2R | +30.5 | 50.2 | 78 % | -52.6 | FAIL (drawdown too deep) |
| 50 % at 1R + 50 % at 2R | -16.7 | 46.4 | 8 % | -53.5 | FAIL |
| same-candle: certain order | +10.6 | 39.1 | 87 % | -72.7 | INCONCLUSIVE (6 calls differ) |
| same-candle: worst case | +7.9 | 39.6 | 45 % | -109.3 | INCONCLUSIVE (60 calls differ) |

Reading: a tighter stop is clearly worse; wider stops trade fewer calls for no reliable gain; single far targets earn
more on the test part but with deeper drawdown and without support on the choosing part. The "moved stop counts from the
next candle" assumption of the record costs or gains almost nothing (6 calls of 522). **Decision: keep 50/25/25 at
1R / TP2 / TP3 with the current stop.** These are historical simulations, not live results.

## D. Sessions and sides
- Sessions (Asia / Europe / US / late US, by the call's UTC hour): every 95 % interval contains zero on both parts and
  the worst session on the choosing part (late US) was the best on the test part. No session rule is justified.
- Sides: longs lost on BOTH parts - choosing part 893 calls, -0.106R per call (95 % interval -0.173 to -0.038);
  test part 142 calls, -0.216R (-0.389 to -0.042). Shorts: +0.018R and +0.104R. "Skip longs", fixed on the choosing part
  and judged on the test part: +8.8R -> +39.4R, drawdown 39.2R -> 24.8R, both halves better, bootstrap 98 % - a raw PASS
  that does NOT survive the correction for 39 tests (adjusted p 0.80). It is also the same period (a falling market), so
  it may be a market-direction effect, not a model fault. **Not changed live.** Recommended: watch `live.by_side` (added)
  and decide after the forward holdout; a regime-conditioned long rule is the next study.

## E. Performance engine
`record_quality`: every closed call is exactly one of full win (all targets) / partial win (TP1+, net > 0) / partial
flat (TP1 reached, net <= 0 - never a win) / time win / time loss / stopped; open, waiting, not filled and void are
listed apart and never counted. Win rate, TP1-3 and stop rates, expectancy in % and R with a 95 % interval, profit
factor, payoff ratio, drawdown in % and R, recovery factor, streaks, average hold, average best / worst excursion.
Verdict words only with 30+ calls. Same-candle stop-before-target stays the conservative rule of the simulator.

## F. Security / G. Firebase
No new findings in this pass beyond the items already fixed in Stages 1-7; no change to rules, reads or writes
(the new figures ride in the existing `views/track_record` document).

## H. Tests
New: `test_tpsl_v36.py` (5), `test_record_quality_v36.py` (3), `test_research_anchor_v36.py` (2). Full backend suite and
the frontend type-check pass on the branch. Not tested: the Results line on a live record longer than 150 rows (preview
data is shorter).

## I. GitHub
Commits on `fable-autonomous-v36`; files added: `backend/app/research_tpsl_v36.py`,
`.github/workflows/research-tpsl-v36.yml`, three test files, this report. Owner decision 29 Nov: approved, but the Results page stays as it is (the `ResultsBoard.tsx` change was dropped; the
engine figures stay in the view). Changed: `research_exits.py` (options off by
default, self-check unchanged), `research.py`, `research_verdict.py`, `ml/trainer.py`, `config.py`, `views.py`. Removed: none. Migration: none. Rollback: revert the merge, or
`RESEARCH_ANCHOR_KEEP=0` for the prune behaviour alone.

## J. Not done in this pass (needs data, time or an owner decision)
- Long-side study by market regime (D); entry-timing variants per regime; adaptive thresholds - each needs its own
  registered study.
- Liquidation / order-flow features: the recorder has ~5 weeks of data; re-test planned when the history is longer.
- Firebase major upgrade (sign-in impact), App Check enforcement: owner decisions from Stage 6.
- The same-candle "certain order" rule could be adopted in the live simulator for exactness (6 of 522 calls); left as is.
