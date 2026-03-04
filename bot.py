"""
Grid trading bot — SOL-USD only.

Architecture:
  Fast loop every 15 seconds:
  1. Fetch current SOL price
  2. Check sell targets on open grid positions → close profitable ones
  3. Check buy levels → open new positions where price has dropped to
  4. Safety: daily loss limit, grid re-centre if price drifts far

  Slow loop every 5 minutes (intel_tick):
  5. Fetch 60 × 1-min candles → compute ATR + EMA slope
  6. Update adaptive spacing, buy-pause flag, and soft-rebalance delta
"""

import json
import os
import sys
from datetime import datetime, timedelta, date, timezone
from dotenv import load_dotenv
from loguru import logger
from apscheduler.schedulers.blocking import BlockingScheduler

load_dotenv()

import config
import exchange
import intelligence
from grid import GridManager

# ------------------------------------------------------------------ #
#  Logging                                                             #
# ------------------------------------------------------------------ #

logger.remove()
logger.add(sys.stderr, level="INFO", colorize=True,
           format="<green>{time:HH:mm:ss}</green> | <level>{level: <8}</level> | {message}")
logger.add("trades.log", level="DEBUG", rotation="10 MB",
           format="{time:YYYY-MM-DD HH:mm:ss} | {level: <8} | {message}")

PAPER_TRADING = os.getenv("PAPER_TRADING", "true").lower() == "true"
PAIR          = config.TRADING_PAIRS[0]   # SOL-USD

# ------------------------------------------------------------------ #
#  State                                                               #
# ------------------------------------------------------------------ #

grid = GridManager()
# Derive cash from grid totals so it's correct after a restart
cash = float(os.getenv("PAPER_STARTING_BALANCE", "1000.0")) - grid.total_bought + grid.total_sold
day_start_val  = cash
trade_date     = str(date.today())
trading_halted = False

# Paper mode: _paper_orders is in-memory and lost on restart; clear stale references
if PAPER_TRADING and grid.pending_orders:
    grid.pending_orders.clear()
    grid._save()
    logger.info("Cleared stale pending orders from previous paper session")

# Adaptive intelligence state — updated every INTEL_INTERVAL_SECONDS
_intel = {
    "spacing_pct": config.GRID_SPACING_PCT,
    "buys_paused": False,
    "shift_delta": 0.0,
    "reason":      "initializing",
    "atr_pct":     0.0,
    "ema_slope":   0.0,
    "trend_bias":  "NEUTRAL",
}


def _portfolio_value(current_price: float) -> float:
    position_val = sum(
        pos["qty"] * current_price
        for pos in grid.open_positions.values()
    )
    return cash + position_val


# ------------------------------------------------------------------ #
#  Limit order helpers                                                 #
# ------------------------------------------------------------------ #

def _cancel_all_pending():
    """Cancel every pending order and refund reserved cash for pending BUYs."""
    global cash
    for level_str, pending in list(grid.pending_orders.items()):
        exchange.cancel_order(pending["order_id"])
        if pending["side"] == "BUY":
            cash += config.GRID_SIZE_USD  # refund reservation
    grid.pending_orders.clear()


def _process_fills(price: float):
    """
    Check every pending order for fills and act on them:
    - Filled BUY  → place a limit sell at sell_target; record the buy in the grid
    - Filled SELL → add proceeds to cash; record the sell in the grid
    Call at the top of every tick, before any other logic.
    """
    global cash
    if PAPER_TRADING:
        exchange.update_paper_fills(price)

    newly_settled = []
    for level_str, pending in list(grid.pending_orders.items()):
        try:
            status = exchange.get_order_status(pending["order_id"])
        except Exception as e:
            logger.warning(f"get_order_status failed for {pending['order_id'][:8]}: {e}")
            continue

        if status["status"] != "FILLED":
            continue

        level       = float(level_str)
        fill_price  = float(status["avg_fill_price"])
        fill_size   = float(status["filled_size"])

        if pending["side"] == "BUY":
            sell_target = round(level * (1 + grid.spacing_pct), 6)
            try:
                sell_order = exchange.place_limit_order(PAIR, "SELL", fill_size, sell_target)
            except Exception as e:
                logger.error(f"Could not place limit sell for level {level}: {e}")
                # Keep the BUY entry in pending_orders so we retry next tick
                continue
            grid.record_buy(level, fill_price, fill_size, fill_size * fill_price)
            grid.pending_orders[level_str] = {"order_id": sell_order["order_id"], "side": "SELL"}
            logger.info(
                f"LIMIT BUY FILLED  | level=${level:.4f} fill=${fill_price:.4f} "
                f"qty={fill_size:.4f} → sell limit @ ${sell_target:.4f}"
            )

        elif pending["side"] == "SELL":
            proceeds = fill_size * fill_price
            cash += proceeds
            grid.record_sell(level, fill_price, fill_size, proceeds)
            newly_settled.append(level_str)
            logger.info(
                f"LIMIT SELL FILLED | level=${level:.4f} fill=${fill_price:.4f} "
                f"qty={fill_size:.4f} proceeds=${proceeds:.2f}"
            )

    for k in newly_settled:
        grid.pending_orders.pop(k, None)
    if newly_settled:
        grid._save()


# ------------------------------------------------------------------ #
#  Intel loop (every 5 minutes)                                        #
# ------------------------------------------------------------------ #

def intel_tick():
    """Analyse market conditions and update adaptive grid parameters."""
    global _intel
    try:
        state  = intelligence.analyse(PAIR, grid.center, grid.levels)
        _intel = state.to_dict()

        # Persist for the dashboard (include timestamp so dashboard can detect stale data)
        _intel["updated_at"] = datetime.now().isoformat()
        with open("intel_state.json", "w") as f:
            json.dump(_intel, f, indent=2)

        # Trigger soft rebalance if the intelligence engine recommends it
        if state.shift_delta != 0.0 and grid.levels:
            grid.soft_rebalance(state.shift_delta, spacing_pct=state.spacing_pct)

    except Exception as e:
        logger.error(f"intel_tick failed: {e}")
        # Still stamp updated_at so the dashboard doesn't flag a running bot as stale
        _intel["updated_at"] = datetime.now().isoformat()
        try:
            with open("intel_state.json", "w") as f:
                json.dump(_intel, f, indent=2)
        except Exception:
            pass


# ------------------------------------------------------------------ #
#  Main loop (every 15 seconds)                                        #
# ------------------------------------------------------------------ #

def tick():
    global cash, day_start_val, trade_date, trading_halted

    # --- Fetch price ---
    try:
        price = exchange.get_current_price(PAIR)
    except Exception as e:
        logger.error(f"Price fetch failed: {e}")
        return

    # --- Process fills from pending limit orders (must be first) ---
    _process_fills(price)

    total_val = _portfolio_value(price)

    # --- Day reset ---
    today = str(date.today())
    if trade_date != today:
        trade_date    = today
        day_start_val = total_val
        logger.info(f"New trading day | portfolio=${total_val:.2f}")

    # --- Daily loss limit ---
    if day_start_val > 0:
        loss_pct = (day_start_val - total_val) / day_start_val
        if loss_pct >= config.DAILY_LOSS_LIMIT_PCT:
            if not trading_halted:
                logger.warning(
                    f"DAILY LOSS LIMIT HIT ({loss_pct*100:.1f}%) — halting | "
                    f"start=${day_start_val:.2f} now=${total_val:.2f}"
                )
                trading_halted = True
            return
        elif trading_halted:
            logger.info("Daily loss limit cleared — resuming")
            trading_halted = False

    # --- Initialise or hard-reset grid ---
    if not grid.levels:
        _cancel_all_pending()
        grid.initialise(price, spacing_pct=_intel["spacing_pct"])
        return

    if grid.needs_reset(price):
        logger.info(f"Price drifted to ${price:.4f} (centre=${grid.center:.4f}) — re-centring grid")
        _cancel_all_pending()
        grid.initialise(price, spacing_pct=_intel["spacing_pct"])
        return

    # --- Place limit buy orders for triggered levels ---
    # Sells are driven entirely by pending_orders fills in _process_fills()
    if _intel.get("buys_paused"):
        logger.debug(f"Buys paused — {_intel['reason']}")
    else:
        for level in grid.check_buys(price):
            if cash < config.GRID_SIZE_USD:
                logger.warning(f"Insufficient cash (${cash:.2f}) for grid buy at ${level:.4f}")
                break
            base_size = round(config.GRID_SIZE_USD / level, 8)
            try:
                order = exchange.place_limit_order(PAIR, "BUY", base_size, level)
            except Exception as e:
                logger.error(f"Failed to place limit buy at ${level:.4f}: {e}")
                continue  # do NOT deduct cash
            cash -= config.GRID_SIZE_USD
            grid.pending_orders[str(level)] = {"order_id": order["order_id"], "side": "BUY"}
            grid._save()

    # --- Status log (every ~5 minutes = every 20 ticks) ---
    if not hasattr(tick, "_count"):
        tick._count = 0
    tick._count += 1
    if tick._count % 20 == 0:
        s = grid.status(price)
        logger.info(
            f"GRID STATUS | SOL=${price:.4f} | "
            f"open={s['open']}/{config.GRID_MAX_OPEN} | "
            f"pending={len(grid.pending_orders)} | "
            f"cash=${cash:.2f} | "
            f"realised P&L=${s['realized_pnl']:+.4f} | "
            f"unrealised=${s['unrealized_pnl']:+.4f} | "
            f"total=${total_val:.2f} | "
            f"intel={_intel.get('reason', 'n/a')}"
        )


# ------------------------------------------------------------------ #
#  Entry point                                                         #
# ------------------------------------------------------------------ #

if __name__ == "__main__":
    mode = "PAPER TRADING" if PAPER_TRADING else "LIVE TRADING"
    logger.info(f"Starting GRID BOT — {mode} | {PAIR}")
    logger.info(f"Grid spacing: {config.GRID_SPACING_PCT*100:.2f}% (adaptive) | "
                f"Levels: {config.GRID_LEVELS} | "
                f"Size: ${config.GRID_SIZE_USD}/level | "
                f"Max open: {config.GRID_MAX_OPEN}")

    tick()       # Run immediately on startup
    intel_tick() # Prime intel data before scheduler starts (prevents stale-data warning)

    scheduler = BlockingScheduler(timezone="UTC")
    scheduler.add_job(
        tick,
        "interval",
        seconds=config.PRICE_CHECK_SECONDS,
        id="grid_tick",
        next_run_time=datetime.now(tz=timezone.utc) + timedelta(seconds=config.PRICE_CHECK_SECONDS),
    )
    scheduler.add_job(
        intel_tick,
        "interval",
        seconds=config.INTEL_INTERVAL_SECONDS,
        id="intel_tick",
        next_run_time=datetime.now(tz=timezone.utc) + timedelta(seconds=10),  # first run 10s after startup
    )

    try:
        scheduler.start()
    except (KeyboardInterrupt, SystemExit):
        logger.info("Grid bot stopped")
