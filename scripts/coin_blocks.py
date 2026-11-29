"""Read-only: which watchlist coins are held back from public signals, and by what (owner, 29 Nov 2026). Runs on a COPY of
the engine state; nothing is published or saved. Per coin: standing rules (watch only, being removed), timeframes with an
active model, record calls since the record start, calls the filters held back since then by reason, and a fresh analysis
now per public timeframe (CALL or the reason it is not one). No side, levels or results. Run from backend/."""
import collections
import json
import os
import sys
import time
import traceback

sys.path.insert(0, os.getcwd())
from app.config import settings  # noqa: E402
from app.db import get_db  # noqa: E402
from app.services import analysis, market  # noqa: E402
from app.services.runtime import Runtime  # noqa: E402

TFS = ("15m", "1h", "4h", "12h", "1d", "3d")
TRADE = ("BUY", "BUY ON PULLBACK", "SELL")


def main():
    settings.ensure_dirs()
    db = get_db()
    rt = Runtime(db, market.make_provider())
    syms = rt.symbols()
    since = int(db.get_setting("record_since", 0) or 0)
    out = {"since": since, "now": int(time.time() * 1000), "coins": len(syms),
           "rules": {"watch_only": list(analysis.WATCH_ONLY_COINS), "retiring": list(analysis.RETIRING_COINS),
                     "demo_only_tfs": sorted(analysis.DEMO_ONLY_TFS), "grade_a_only_tfs": sorted(analysis.A_ONLY_TFS)}}
    models = collections.defaultdict(list)
    for r in db.query("SELECT symbol, timeframe FROM model_versions WHERE active = 1"):
        models[r["symbol"]].append(r["timeframe"])
    calls = collections.Counter()
    for r in db.query("SELECT symbol FROM signals WHERE created_at >= ? AND side != 0", (since,)):
        calls[r["symbol"]] += 1
    held = collections.defaultdict(collections.Counter)
    for r in db.query("SELECT symbol, reject_flag FROM rejected_signals WHERE created_at >= ?", (since,)):
        held[r["symbol"]][r["reject_flag"] or "?"] += 1
    coins = {}
    for s in syms:
        now, errs = {}, 0
        for tf in ("15m", "1h", "4h", "12h", "3d"):
            try:
                a = analysis.analyze(rt, s, tf, detail=True, use_cache=False)
            except Exception:
                errs += 1
                now[tf] = "error"
                if errs == 1:
                    out.setdefault("errors", []).append(f"{s} {tf}: " + traceback.format_exc()[-300:])
                continue
            if a.get("status") != "OK":
                now[tf] = f"no analysis: {str(a.get('reason') or a.get('status'))[:50]}"
            elif a.get("decision") in TRADE:
                now[tf] = "CALL"
            else:
                fl = [str(f)[:40] for f in (a.get("flags") or [])]
                now[tf] = fl[0] if fl else str(a.get("decision_reason") or a.get("decision") or "wait")[:60]
        coins[s] = {"models": sorted(models.get(s, []), key=TFS.index if all(t in TFS for t in models.get(s, [])) else str),
                    "watch_only": s in analysis.WATCH_ONLY_COINS, "retiring": s in analysis.RETIRING_COINS,
                    "record_calls": calls.get(s, 0), "held_back": dict(held[s].most_common(4)),
                    "held_back_total": sum(held[s].values()), "now": now}
    out["by_coin"] = coins
    print(json.dumps(out, default=str))


if __name__ == "__main__":
    main()
