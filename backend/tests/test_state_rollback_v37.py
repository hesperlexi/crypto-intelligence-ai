"""v3.7 (owner, 4 Dec 2026): a won SUI call vanished after a restart - GitHub evicted the newest state saves (8.4 GB
state vs the 10 GB cache limit) and the engine came back on an older copy. Model files are now pruned to 1 day, orphans
too, and a restart from older data is detected against the Firestore heartbeat."""
import os
import time
from pathlib import Path

from app import worker
from app.db import Database, now_ms
from app.ml import trainer
from app.services.runtime import Runtime
from app.sinks import LocalSink


def _rt(tmp_path):
    return Runtime(Database(str(tmp_path / "e.db")))


def _tick_row(db, finished):
    db.execute("INSERT INTO engine_runs (id, kind, started_at, finished_at, status, detail) VALUES (?, 'tick', ?, ?, 'ok', '{}')",
               (f"t{finished}", finished - 1000, finished))


def test_rollback_detected_when_heartbeat_is_newer_than_the_database(tmp_path):
    rt = _rt(tmp_path)
    sink = LocalSink(tmp_path / "sink", db=rt.db)
    now = now_ms()
    _tick_row(rt.db, now - 4 * 3_600_000)                       # this copy's last round: 4 h ago
    sink.set("admin/engine_heartbeat", {"at": now - 5 * 60_000})   # but the engine ran 5 min ago
    ev = worker.rollback_check(rt, sink, now)
    assert ev and ev["lost_min"] >= 230
    assert rt.db.get_setting("state_rollbacks")[-1]["lost_min"] == ev["lost_min"]


def test_plain_pause_or_recent_round_is_not_a_rollback(tmp_path):
    rt = _rt(tmp_path)
    sink = LocalSink(tmp_path / "sink", db=rt.db)
    now = now_ms()
    _tick_row(rt.db, now - 4 * 60_000)
    assert worker.rollback_check(rt, sink, now) is None           # normal gap
    _tick_row(rt.db, now - 2 * 3_600_000)
    rt2 = _rt(tmp_path / "b") if False else rt
    sink.set("admin/engine_heartbeat", {"at": now - 2 * 3_600_000 + 60_000})
    rt.db.execute("DELETE FROM engine_runs WHERE finished_at > ?", (now - 3_600_000,))
    assert worker.rollback_check(rt2, sink, now) is None          # engine simply stopped: heartbeat not newer


def test_prune_drops_old_inactive_versions_and_orphans_but_keeps_active(tmp_path, monkeypatch):
    db = Database(str(tmp_path / "e.db"))
    folder = tmp_path / "models"
    folder.mkdir()
    old = int(time.time() * 1000) - 3 * 86_400_000
    def ver(vid, active, created):
        p = folder / f"{vid}.joblib"
        p.write_bytes(b"x")
        db.execute("INSERT INTO model_versions (id, symbol, timeframe, created_at, active, path) VALUES (?, 'BTC/USDT', '1h', ?, ?, ?)",
                   (vid, created, active, str(p)))
        return p
    keep_active = ver("a", 1, old)
    gone = ver("b", 0, old)
    fresh = ver("c", 0, int(time.time() * 1000))
    orphan = folder / "orphan.joblib"
    orphan.write_bytes(b"x")
    os.utime(orphan, (time.time() - 3 * 86400, time.time() - 3 * 86400))
    monkeypatch.setattr("app.research_verdict.anchor_versions", lambda db: set())
    n = trainer.prune_files(db)
    assert n == 2 and keep_active.exists() and fresh.exists() and not gone.exists() and not orphan.exists()
