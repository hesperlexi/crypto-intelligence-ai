"""Read-only: SUI restore state on a COPY of the engine state (counts / times / results only)."""
import json, os, sys
sys.path.insert(0, os.getcwd())
from app.db import get_db  # noqa: E402
db = get_db()
out = {}
for k in ("restore_sui_4dec_done", "fix_sui_4dec_done", "fix_sui_4dec_ch_done"):
    out[k] = db.get_setting(k, None)
for k in ("restore_sui_4dec_done", "fix_sui_4dec_done"):
    v = out.get(k)
    if isinstance(v, dict):
        out[k] = {kk: v[kk] for kk in v if kk not in ("tried",)}
rows = db.query("SELECT id, status, closed_at, return_pct, return_net_pct FROM signals WHERE app_version = 'restored'")
out["record"] = rows
for t in ("hesper_trades", "laststand_trades"):
    out[t] = db.query(f"SELECT id, signal_id, run, closed_at, pnl, roi_pct, exit_reason FROM {t} WHERE exit_reason LIKE 'restored%' OR id LIKE 'restored%'")
out["bot"] = db.query("SELECT id, bot_id, closed_at, pnl, return_pct FROM bot_trades WHERE id LIKE 'restored%'")
print(json.dumps(out, default=str))
