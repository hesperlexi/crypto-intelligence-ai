"""v3.6: research keeps a fixed model base - the last model of each series trained before the forward holdout."""
import time

from app import research_verdict as RV
from app.db import Database
from app.ml import trainer


def _ver(db, vid, sym, tf, created, active, path):
    db.execute("INSERT INTO model_versions (id, symbol, timeframe, created_at, active, path, summary) VALUES (?,?,?,?,?,?,?)",
               (vid, sym, tf, created, active, str(path), "{}"))


def test_frozen_copy_reactivates_the_newest_pre_holdout_model(tmp_path):
    src = tmp_path / "state.db"
    db = Database(f"sqlite:///{src}")
    old, older, gone = tmp_path / "old.joblib", tmp_path / "older.joblib", tmp_path / "gone.joblib"
    old.write_bytes(b"x"); older.write_bytes(b"x")
    H = RV.HOLDOUT_START
    _ver(db, "a-older", "A/USDT", "1h", H - 5 * 86_400_000, 0, older)
    _ver(db, "a-old", "A/USDT", "1h", H - 86_400_000, 0, old)
    _ver(db, "a-new", "A/USDT", "1h", H + 86_400_000, 1, tmp_path / "new.joblib")        # retrained inside the holdout
    _ver(db, "b-old", "B/USDT", "1h", H - 86_400_000, 0, gone)                             # its file was pruned
    _ver(db, "b-new", "B/USDT", "1h", H + 86_400_000, 1, tmp_path / "new2.joblib")
    _ver(db, "c-live", "C/USDT", "1h", H - 2 * 86_400_000, 1, old)                         # still the live model
    url = RV.frozen_copy(f"sqlite:///{src}")
    cp = Database(url)
    act = {r["id"] for r in cp.query("SELECT id FROM model_versions WHERE active = 1", ())}
    assert act == {"a-old", "c-live"}                       # newest pre-holdout with a file; B has none; C untouched
    assert not cp.query("SELECT id FROM model_versions WHERE created_at >= ?", (H,))
    live = {r["id"]: r["active"] for r in db.query("SELECT id, active FROM model_versions", ())}
    assert live["a-new"] == 1 and live["a-old"] == 0        # the source is never changed


def test_prune_keeps_the_anchor_model_files(tmp_path):
    db = Database(f"sqlite:///{tmp_path / 's.db'}")
    H = RV.HOLDOUT_START
    files = {k: tmp_path / f"{k}.joblib" for k in ("anchor", "before", "after", "live")}
    for f in files.values():
        f.write_bytes(b"x")
    _ver(db, "before", "A/USDT", "4h", H - 9 * 86_400_000, 0, files["before"])
    _ver(db, "anchor", "A/USDT", "4h", H - 86_400_000, 0, files["anchor"])
    _ver(db, "after", "A/USDT", "4h", H + 3_600_000, 0, files["after"])
    _ver(db, "live", "A/USDT", "4h", int(time.time() * 1000), 1, files["live"])
    assert RV.anchor_versions(db) == {"anchor"}
    trainer.prune_files(db, keep_days=0)
    assert files["anchor"].exists() and files["live"].exists()
    assert not files["before"].exists() and not files["after"].exists()
