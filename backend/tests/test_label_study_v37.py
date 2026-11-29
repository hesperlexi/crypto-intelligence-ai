"""v3.7 label study switch: production labels are unchanged at the default; a longer horizon only changes y."""
import numpy as np
import pandas as pd

from app.config import settings
from app.features.dataset import build_frame, make_dataset


def _frame(n=600):
    rng = np.random.default_rng(3)
    c = 100 * np.exp(np.cumsum(rng.normal(0, 0.01, n)))
    df = pd.DataFrame({"ts": np.arange(n) * 3_600_000, "open": c, "high": c * 1.004, "low": c * 0.996, "close": c,
                       "volume": rng.uniform(1, 2, n)})
    return build_frame(df, "1h")


def test_default_is_the_next_bar_and_horizon_changes_only_the_label():
    assert settings.label_horizon_bars == 1
    fr = _frame()
    a = make_dataset(fr)
    object.__setattr__(settings, "label_horizon_bars", 3)
    try:
        b = make_dataset(fr)
    finally:
        object.__setattr__(settings, "label_horizon_bars", 1)
    assert make_dataset(fr).meta["y"].equals(a.meta["y"])                     # back to the live label
    assert a.meta["fwd_ret"].equals(b.meta["fwd_ret"]) and list(a.feature_names) == list(b.feature_names)
    assert not a.meta["y"].equals(b.meta["y"])
    assert b.meta["y"].iloc[-3:].isna().all() and a.meta["y"].iloc[-3:-1].notna().all()   # last h rows have no label
    c = fr.ind["close"]
    ok = b.meta["y"].notna()
    f3 = (c.shift(-3) / c - 1)[ok]
    assert ((b.meta["y"][ok] == 2.0) <= (f3 > 0)).all() and ((b.meta["y"][ok] == 0.0) <= (f3 < 0)).all()
