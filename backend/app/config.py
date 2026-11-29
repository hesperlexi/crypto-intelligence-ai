"""Central configuration. Everything is overridable through environment variables / .env."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

try:  # optional: load backend/.env or project .env if python-dotenv is installed
    from dotenv import load_dotenv

    for _p in (Path(__file__).resolve().parents[1] / ".env", Path(__file__).resolve().parents[2] / ".env"):
        if _p.exists():
            load_dotenv(_p, override=False)
except Exception:  # pragma: no cover
    pass

DEFAULT_SYMBOLS = [
    "BTC/USDT", "ETH/USDT", "BNB/USDT", "SOL/USDT", "XRP/USDT",
    "ADA/USDT", "DOGE/USDT", "AVAX/USDT", "LINK/USDT", "SUI/USDT",
]

TIMEFRAMES = ["1m", "5m", "15m", "30m", "1h", "4h", "12h", "1d", "3d", "1w"]
TF_SECONDS = {
    "1m": 60, "5m": 300, "15m": 900, "30m": 1800, "1h": 3600, "4h": 14400,
    "12h": 43200, "1d": 86400, "3d": 259200, "1w": 604800,
}
# Forecast horizon -> the timeframe whose own model produces it (one bar ahead).
# A 1h model is never extrapolated into a daily forecast.
# v2.2: quick timeframes (15m, 1h, 4h) plus the swing timeframes (12h, 1d, 3d); the weekly is chart context only
HORIZONS = {"15M": "15m", "1H": "1h", "4H": "4h", "12H": "12h", "24H": "1d", "3D": "3d"}
MODEL_TIMEFRAMES = ["15m", "1h", "4h", "12h", "1d", "3d"]
MTF_TIMEFRAMES = ["15m", "1h", "4h", "12h", "1d", "3d", "1w"]
MTF_WEIGHTS = {"15m": 0.08, "1h": 0.14, "4h": 0.22, "12h": 0.16, "1d": 0.24, "3d": 0.10, "1w": 0.16}

# How many closed candles to keep per timeframe (history depth for training / charts).
HISTORY_BARS = {
    "1m": 1500, "5m": 1500, "15m": 30000, "30m": 2000, "1h": 20000, "4h": 12000,
    "12h": 5000, "1d": 3000, "3d": 1200, "1w": 600,
}

# Walk-forward window sizes in bars: (train, validation, test).
# 1h = 12m/1.5m/1.5m, 4h..1d = 24m/3m/3m, 3d ~ 2.5y/4m/4m, 1w = 3y/6m/6m.
WALK_FORWARD = {
    "15m": (17280, 2160, 2160),     # 6 months / 22.5 days / 22.5 days
    "1h": (8760, 1080, 1080),
    "4h": (4380, 540, 540),
    "12h": (1460, 180, 180),
    "1d": (730, 90, 90),
    "3d": (300, 40, 40),
    "1w": (156, 26, 26),
}

CLASSES = ["DOWN", "NEUTRAL", "UP"]  # class index 0, 1, 2

DEFAULT_SIGNAL_WEIGHTS = {
    "trend": 0.20, "momentum": 0.15, "volume": 0.10, "structure": 0.15,
    "ml": 0.20, "volatility": 0.05, "liquidity": 0.05, "htf": 0.10,
}


def _env(name: str, default: str) -> str:
    return os.environ.get(name, default)


def _f(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except ValueError:
        return default


def _clamp(v: float, lo: float, hi: float) -> float:
    return float(min(hi, max(lo, v)))


ENGINE_VERSION = "2.65.0"
# hard limits for the trade-management parameters (env values and AI suggestions are clamped into these)
LIMITS = {
    "giveback_arm_r": (0.3, 1.0), "giveback_frac": (0.3, 0.7), "trail_atr_k": (1.0, 4.0),
    "time_stop_bars": (4, 48), "time_stop_min_r": (0.0, 0.5), "fill_window_bars": (1, 12),
    "reentry_cooldown_bars": (0, 24), "reentry_max": (0, 10), "reentry_window_bars": (1, 200),
}


def _model_exclude(raw: str) -> dict[str, set[str]]:
    """"12h:arima,1d:lstm" -> {"12h": {"arima"}, "1d": {"lstm"}} (blank / malformed parts ignored)."""
    out: dict[str, set[str]] = {}
    for part in (raw or "").split(","):
        tf, _, name = part.strip().partition(":")
        if tf.strip() and name.strip():
            out.setdefault(tf.strip(), set()).add(name.strip())
    return out


def _b(name: str, default: bool) -> bool:
    return os.environ.get(name, str(default)).strip().lower() in ("1", "true", "yes", "on")


@dataclass
class Settings:
    exchange: str = field(default_factory=lambda: _env("EXCHANGE", "binance"))
    derivatives_exchange: str = field(default_factory=lambda: _env("DERIVATIVES_EXCHANGE", "binanceusdm"))
    symbols: list[str] = field(
        default_factory=lambda: [s.strip() for s in _env("SYMBOLS", ",".join(DEFAULT_SYMBOLS)).split(",") if s.strip()])
    database_url: str = field(default_factory=lambda: _env("DATABASE_URL", "sqlite:///./data/crypto_ai.db"))
    model_dir: str = field(default_factory=lambda: _env("MODEL_DIR", "./data/models"))
    csv_dir: str = field(default_factory=lambda: _env("CSV_DIR", "./data/csv"))
    cors_origins: list[str] = field(
        default_factory=lambda: [o.strip() for o in _env("CORS_ORIGINS", "http://localhost:5173").split(",")])

    # refresh cadences (seconds). Prediction refresh is independent from retraining.
    forecast_refresh_s: int = field(default_factory=lambda: int(_f("FORECAST_REFRESH_S", 300)))
    candle_refresh_s: int = field(default_factory=lambda: int(_f("CANDLE_REFRESH_S", 60)))
    retrain_interval_h: float = field(default_factory=lambda: _f("RETRAIN_INTERVAL_H", 168))
    enable_background_jobs: bool = field(default_factory=lambda: _b("ENABLE_BACKGROUND_JOBS", True))
    enable_websocket_feed: bool = field(default_factory=lambda: _b("ENABLE_WEBSOCKET_FEED", True))
    enable_deep_models: bool = field(default_factory=lambda: _b("ENABLE_DEEP_MODELS", False))
    enable_external_context: bool = field(default_factory=lambda: _b("ENABLE_EXTERNAL_CONTEXT", True))

    # modelling
    neutral_band_sigma: float = field(default_factory=lambda: _f("NEUTRAL_BAND_SIGMA", 0.25))
    # v3.7 research switch: the training label looks this many bars ahead (1 = next bar = live). Changed only inside the
    # read-only label study (research_ablation group "label"); production stays 1 until a study proves otherwise.
    label_horizon_bars: int = field(default_factory=lambda: int(_f("LABEL_HORIZON_BARS", 1)))
    # add context from the next higher timeframe (e.g. the 4h trend for the 1h model) to the model features
    use_htf_features: bool = field(default_factory=lambda: _b("USE_HTF_FEATURES", False))
    # ---- v2.17 AI add-on switches (owner, 4 Nov 2026). The strict holdout test (Holm-corrected block bootstrap,
    # research-results/results/aiv3-final-20261103T204940Z.json) passed none of them except the higher-timeframe context
    # of SOL/USDT 15m, but they stay ON (current live behaviour) pending a crash / volatility-regime study. Setting an
    # env var to 0 switches that add-on off: it is then neither trained nor scored.
    # futures funding / premium features, tested per coin and timeframe (ml.deriv_gate)
    use_deriv_features: bool = field(default_factory=lambda: _b("USE_DERIV_FEATURES", True))
    # higher-timeframe context tested per series (ml.htf_gate); with HTF_GATES=0 only the HTF_GATE_KEEP series still run
    # it ("SYMBOL|TF", comma separated; SOL/USDT 15m survived the test)
    htf_gates: bool = field(default_factory=lambda: _b("HTF_GATES", True))
    # v2.57 (owner, 18 Nov 2026, model-set study results/modelset-12h-*.json): models left out per timeframe.
    # "12h:arima" - without ARIMA, 12h signals scored +0.090R vs +0.009R a trade on unseen data (better in 99% of
    # series resamples, smaller drawdown); on 15m removing it was clearly worse, elsewhere no clear difference.
    # "1d:random_forest" (v3.1, 25 Nov 2026, ablation group rf): 1d without RF -0.087R -> +0.026R on the last 30 %
    # (better in 97 % of resamples) and +0.049R -> +0.107R on the earlier 70 % (94 %); Brier slightly worse (0.664 -> 0.670).
    # Format "tf:model,tf:model"; MODEL_EXCLUDE="" restores every model everywhere.
    model_exclude: dict[str, set[str]] = field(default_factory=lambda: _model_exclude(os.getenv("MODEL_EXCLUDE", "12h:arima,1d:random_forest")))
    htf_gate_keep: list[str] = field(default_factory=lambda: [
        s.strip() for s in _env("HTF_GATE_KEEP", "SOL/USDT|15m").split(",") if s.strip()])
    # per-model trade filter v1 (ml.trade_filter), AI target lifts (ml.target_model; off = plain historical base rates
    # in setup.pick) and the "let winners run" runner model (ml.runner_model)
    trade_filter_v1: bool = field(default_factory=lambda: _b("TRADE_FILTER", True))
    target_model: bool = field(default_factory=lambda: _b("TARGET_MODEL", True))
    runner_model: bool = field(default_factory=lambda: _b("RUNNER_MODEL", True))
    min_train_samples: int = field(default_factory=lambda: int(_f("MIN_TRAIN_SAMPLES", 150)))
    min_oos_for_edge: int = field(default_factory=lambda: int(_f("MIN_OOS_FOR_EDGE", 300)))
    edge_alpha: float = field(default_factory=lambda: _f("EDGE_ALPHA", 0.01))
    require_edge_for_ml: bool = field(default_factory=lambda: _b("REQUIRE_EDGE_FOR_ML", True))
    # v2.13 switch: grades A and B need a proven edge (edge_confirmed and the direction policy's edge). Owner decision
    # 3 Nov 2026 (v2.14): OFF by default ("no edge rule"); REQUIRE_EDGE_FOR_TRADE=1 turns it on
    require_edge_for_trade: bool = field(default_factory=lambda: _b("REQUIRE_EDGE_FOR_TRADE", False))
    # which proof counts (v2.13): "both" = edge_confirmed AND direction policy edge (owner-approved default);
    # "policy" = the direction policy edge alone (the walk-forward edge test passes on very few models)
    edge_rule: str = field(default_factory=lambda: os.environ.get("EDGE_RULE", "both").strip().lower() or "both")

    # signal policy
    min_confidence: float = field(default_factory=lambda: _f("MIN_CONFIDENCE", 0.45))
    min_model_agreement: float = field(default_factory=lambda: _f("MIN_MODEL_AGREEMENT", 0.60))
    # engine v2: directional confidence (hit rate of comparable out-of-sample UP-vs-DOWN calls)
    min_dir_confidence_a: float = field(default_factory=lambda: _f("MIN_DIR_CONFIDENCE_A", 0.53))
    min_dir_confidence_b: float = field(default_factory=lambda: _f("MIN_DIR_CONFIDENCE_B", 0.505))
    min_agreement_b: float = field(default_factory=lambda: _f("MIN_AGREEMENT_B", 0.50))
    min_risk_reward: float = field(default_factory=lambda: _f("MIN_RISK_REWARD", 1.25))

    # costs (defaults for backtests / paper trading)
    fee_rate: float = field(default_factory=lambda: _f("FEE_RATE", 0.001))
    slippage_bps: float = field(default_factory=lambda: _f("SLIPPAGE_BPS", 2.0))
    spread_bps: float = field(default_factory=lambda: _f("SPREAD_BPS", 1.0))

    # ---- v2.5 trade management (audit v1). Hard limits below; every value is env-overridable and clamped. ----
    managed_exits: bool = field(default_factory=lambda: _b("MANAGED_EXITS", False))
    # v2.65 champion / challenger; V3.0 (24 Nov 2026) ON after the shadow log (284 decisions 21-23 Nov, 7 refusals, each a
    # lower walk-forward hit rate than the live model): a clearly worse retrain stays inactive. CHALLENGER_ENFORCE=0 = shadow
    challenger_enforce: bool = field(default_factory=lambda: _b("CHALLENGER_ENFORCE", True))
    giveback_arm_r: float = field(default_factory=lambda: _clamp(_f("GIVEBACK_ARM_R", 0.6), *LIMITS["giveback_arm_r"]))
    giveback_frac: float = field(default_factory=lambda: _clamp(_f("GIVEBACK_FRAC", 0.5), *LIMITS["giveback_frac"]))
    trail_atr_k: float = field(default_factory=lambda: _clamp(_f("TRAIL_ATR_K", 2.0), *LIMITS["trail_atr_k"]))
    time_stop_bars: int = field(default_factory=lambda: int(_clamp(_f("TIME_STOP_BARS", 12), *LIMITS["time_stop_bars"])))
    time_stop_min_r: float = field(default_factory=lambda: _clamp(_f("TIME_STOP_MIN_R", 0.25), *LIMITS["time_stop_min_r"]))
    fill_window_bars: int = field(default_factory=lambda: int(_clamp(_f("FILL_WINDOW_BARS", 3), *LIMITS["fill_window_bars"])))
    reentry_cooldown_bars: int = field(default_factory=lambda: int(_clamp(_f("REENTRY_COOLDOWN_BARS", 2), *LIMITS["reentry_cooldown_bars"])))
    reentry_max: int = field(default_factory=lambda: int(_clamp(_f("REENTRY_MAX", 2), *LIMITS["reentry_max"])))
    reentry_window_bars: int = field(default_factory=lambda: int(_clamp(_f("REENTRY_WINDOW_BARS", 24), *LIMITS["reentry_window_bars"])))
    ai_params: bool = field(default_factory=lambda: _b("AI_PARAMS", False))
    # website job limits (admins exempt)
    jobs_per_user_per_day: int = field(default_factory=lambda: int(_f("JOBS_PER_USER_PER_DAY", 20)))
    jobs_per_tick: int = field(default_factory=lambda: int(_f("JOBS_PER_TICK", 10)))
    # research: futures round trip incl. fees + slippage, % of price
    research_cost_pct: float = field(default_factory=lambda: _f("RESEARCH_COST_PCT", 0.15))
    # v3.6: keep the last pre-holdout model file of each series (research + holdout confirmation need it); 0 = prune as before
    research_anchor_keep: bool = field(default_factory=lambda: os.environ.get("RESEARCH_ANCHOR_KEEP", "1") != "0")

    # ---- v2.6 accuracy upgrades (each proven on an untouched test split by `python -m app.research engine`) ----
    # 1. proven-only series gate: a coin/timeframe trades only when the lower bound (one-sided bootstrap, SERIES_GATE_Q)
    #    of its out-of-sample + live expectancy is above zero; fewer than SERIES_GATE_MIN_N trades -> no verdict
    series_gate: bool = field(default_factory=lambda: _b("SERIES_GATE", False))
    series_gate_min_n: int = field(default_factory=lambda: int(_f("SERIES_GATE_MIN_N", 30)))
    series_gate_q: float = field(default_factory=lambda: _clamp(_f("SERIES_GATE_Q", 0.8), 0.5, 0.99))
    # 2. per-series grade-B confidence threshold (instead of the flat MIN_DIR_CONFIDENCE_B); stricter default without data
    series_conf: bool = field(default_factory=lambda: _b("SERIES_CONF", False))
    series_conf_default: float = field(default_factory=lambda: _clamp(_f("SERIES_CONF_DEFAULT", 0.54), 0.5, 0.7))
    # 3. entry confirmation / pullback limit, chosen per timeframe nightly (entry_policy1|TF)
    entry_rules: bool = field(default_factory=lambda: _b("ENTRY_RULES", True))      # proven 30 Oct (see CLAUDE.md)
    # 4. structure-based stop (nearest swing / S-R level + buffer, bounded to [0.8, 3.5] ATR)
    struct_stops: bool = field(default_factory=lambda: _b("STRUCT_STOPS", False))
    struct_stop_buffer_atr: float = field(default_factory=lambda: _clamp(_f("STRUCT_STOP_BUFFER_ATR", 0.25), 0.0, 1.0))
    # 5. pooled trade filter per timeframe (ml/trade_filter2.py), trained nightly on simulated + live + shadow trades
    trade_filter2: bool = field(default_factory=lambda: _b("TRADE_FILTER2", True))  # proven 30 Oct; per timeframe exam
    # 7. Gemini news sentiment: collection only; never used for decisions until a gate proves it (>= 60 days)
    news_sentiment: bool = field(default_factory=lambda: _b("NEWS_SENTIMENT", True))

    def htf_gate_on(self, symbol: str, timeframe: str) -> bool:
        """v2.17: whether the per-series higher-timeframe gate runs for this series."""
        return bool(self.htf_gates) or f"{symbol}|{timeframe}" in self.htf_gate_keep

    def manage_params(self) -> dict:
        return {"managed": bool(self.managed_exits), "giveback_arm_r": self.giveback_arm_r,
                "giveback_frac": self.giveback_frac, "trail_atr_k": self.trail_atr_k,
                "time_stop_bars": self.time_stop_bars, "time_stop_min_r": self.time_stop_min_r}

    def ensure_dirs(self) -> None:
        Path(self.model_dir).mkdir(parents=True, exist_ok=True)
        Path(self.csv_dir).mkdir(parents=True, exist_ok=True)
        if self.database_url.startswith("sqlite:///"):
            Path(self.database_url.replace("sqlite:///", "")).parent.mkdir(parents=True, exist_ok=True)


settings = Settings()
