"""
All tunable parameters for the trading bot.
Edit values here — no changes needed in other modules.
"""

# --- Trading pairs ---
TRADING_PAIRS = ["SOL-USD"]   # Concentrated on SOL only

# --- Grid trading parameters ---
GRID_SPACING_PCT  = 0.003     # 0.3% between each grid level (tight)
GRID_LEVELS       = 10        # Number of buy levels below starting price
GRID_SIZE_USD     = 80        # USD to deploy at each grid level
GRID_MAX_OPEN     = 6         # Max number of simultaneous open grid positions

# --- Price monitoring ---
PRICE_CHECK_SECONDS = 15      # How often to check prices and execute grid orders

# --- Safety limits ---
DAILY_LOSS_LIMIT_PCT = 0.15   # Halt if portfolio drops 15% in a day
GRID_RESET_THRESHOLD = 0.08   # Re-centre grid if price moves 8% from centre

# --- Adaptive intelligence ---
INTEL_CANDLE_GRANULARITY = "ONE_MINUTE"
INTEL_CANDLE_LIMIT       = 60       # 1 hour of 1-min candles
INTEL_INTERVAL_SECONDS   = 300      # run analysis every 5 minutes

# Volatility → spacing (SOL 1-min ATR typically 0.10%–0.35%; ×1.5 → 0.15%–0.52%)
ATR_PERIOD         = 14
ATR_NORM_FACTOR    = 1.5    # multiply normalized ATR to get grid spacing
SPACING_MIN        = 0.002  # 0.2% floor
SPACING_MAX        = 0.008  # 0.8% ceiling

# Trend detection
EMA_FAST_PERIOD      = 10
SLOPE_LOOKBACK       = 8        # candle window for slope calculation
SLOPE_UP_THRESHOLD   = 0.0015  # +0.15% slope over window → uptrend
SLOPE_DOWN_THRESHOLD = 0.0015  # -0.15% slope over window → downtrend

# Soft rebalance (fires at 3% drift; hard reset fires at 8% — 5% buffer between them)
SOFT_REBALANCE_THRESHOLD = 0.030  # center >3% below price triggers a shift
REBALANCE_AGGRESSION     = 0.50   # move 50% of the gap each rebalance cycle
