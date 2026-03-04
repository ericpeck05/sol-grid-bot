"""
Market intelligence engine for adaptive grid trading.

Runs every 5 minutes (via intel_tick in bot.py) and produces a MarketState
that the grid bot uses to:
  - Widen/narrow grid spacing based on volatility (ATR)
  - Pause buys during strong downtrends
  - Soft-rebalance the grid center when price trends persistently upward
"""

from dataclasses import dataclass, asdict

from loguru import logger

import config
import exchange


@dataclass
class MarketState:
    spacing_pct: float   # recommended grid spacing (e.g. 0.004)
    buys_paused: bool    # True → skip all new buy orders this cycle
    shift_delta: float   # fractional shift for grid center (0.0 = no shift)
    reason:      str     # human-readable summary, shown on dashboard
    atr_pct:     float   # raw ATR / current price
    ema_slope:   float   # EMA(10) fractional slope over SLOPE_LOOKBACK candles
    trend_bias:  str     # "UP", "DOWN", or "NEUTRAL"

    def to_dict(self):
        return asdict(self)


def _safe_default() -> MarketState:
    return MarketState(
        spacing_pct=config.GRID_SPACING_PCT,
        buys_paused=False,
        shift_delta=0.0,
        reason="insufficient data — using static defaults",
        atr_pct=0.0,
        ema_slope=0.0,
        trend_bias="NEUTRAL",
    )


def analyse(pair: str, grid_center: float, grid_levels: list) -> MarketState:
    """
    Fetch recent candles, compute ATR + EMA slope, return a MarketState.
    Falls back to safe defaults if data is unavailable or insufficient.
    """
    try:
        df = exchange.get_candles(pair, config.INTEL_CANDLE_GRANULARITY, config.INTEL_CANDLE_LIMIT)
    except Exception as e:
        logger.warning(f"INTEL | candle fetch failed: {e}")
        return _safe_default()

    if df.empty or len(df) < 20:
        logger.warning(f"INTEL | only {len(df)} candles returned — using safe defaults")
        return _safe_default()

    try:
        import pandas_ta as ta

        current_price = float(df["close"].iloc[-1])

        # ---- ATR → normalized spacing ----
        atr_series = ta.atr(df["high"], df["low"], df["close"], length=config.ATR_PERIOD)
        if atr_series is None or atr_series.dropna().empty:
            logger.warning("INTEL | ATR returned no data — using safe defaults")
            return _safe_default()

        atr_val     = float(atr_series.dropna().iloc[-1])
        atr_pct     = atr_val / current_price
        raw_spacing = config.ATR_NORM_FACTOR * atr_pct
        spacing_pct = max(config.SPACING_MIN, min(config.SPACING_MAX, raw_spacing))

        # ---- EMA slope → trend bias ----
        ema_series = ta.ema(df["close"], length=config.EMA_FAST_PERIOD)
        if ema_series is None or len(ema_series.dropna()) < config.SLOPE_LOOKBACK + 1:
            logger.warning("INTEL | EMA insufficient data — using safe defaults")
            return _safe_default()

        ema_vals  = ema_series.dropna().values
        ema_now   = float(ema_vals[-1])
        ema_prev  = float(ema_vals[-(config.SLOPE_LOOKBACK + 1)])
        ema_slope = (ema_now - ema_prev) / ema_prev   # fractional slope over window

        if ema_slope > config.SLOPE_UP_THRESHOLD:
            trend_bias = "UP"
        elif ema_slope < -config.SLOPE_DOWN_THRESHOLD:
            trend_bias = "DOWN"
        else:
            trend_bias = "NEUTRAL"

        # ---- Buy pause logic ----
        # Only pause when trending DOWN *and* price is below grid center
        # (avoids pausing during normal pullbacks from above the grid)
        buys_paused = (trend_bias == "DOWN") and (grid_center > 0) and (current_price < grid_center)

        # ---- Soft rebalance shift ----
        shift_delta = 0.0
        if grid_center and grid_levels and trend_bias == "UP":
            center_bias = (current_price - grid_center) / grid_center
            if center_bias > config.SOFT_REBALANCE_THRESHOLD:
                shift_delta = center_bias * config.REBALANCE_AGGRESSION

        # ---- Human-readable reason ----
        parts = [
            f"ATR={atr_pct * 100:.3f}%",
            f"spacing={spacing_pct * 100:.3f}%",
            f"trend={trend_bias}",
            f"slope={ema_slope * 100:+.3f}%",
        ]
        if buys_paused:
            parts.append("BUYS PAUSED")
        if shift_delta:
            parts.append(f"shift={shift_delta * 100:+.2f}%")
        reason = "  ".join(parts)

        logger.info(f"INTEL | {reason}")

        return MarketState(
            spacing_pct=spacing_pct,
            buys_paused=buys_paused,
            shift_delta=shift_delta,
            reason=reason,
            atr_pct=atr_pct,
            ema_slope=ema_slope,
            trend_bias=trend_bias,
        )

    except Exception as e:
        logger.error(f"INTEL | analysis error: {e}")
        return _safe_default()
