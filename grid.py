"""
Grid trading engine for SOL-USD.

Places buy orders at fixed % intervals below the current price.
Each filled buy has a sell target at the next level up.
Profits from every price oscillation, up or down.

Grid state is persisted to grid_state.json so it survives restarts.
"""

import json
import os
from loguru import logger
import config

STATE_FILE = "grid_state.json"


class GridManager:
    def __init__(self):
        self.center:      float = 0.0          # Price grid was built around
        self.levels:      list  = []           # All buy price levels, high → low
        self.spacing_pct: float = config.GRID_SPACING_PCT  # Active grid spacing
        # open_positions: {str(level_price): {"qty": float, "cost": float, "sell_target": float}}
        self.open_positions: dict = {}
        self.pending_orders: dict = {}  # {level_str: {"order_id": str, "side": "BUY"/"SELL"}}
        self.total_bought:  float = 0.0
        self.total_sold:    float = 0.0
        self.realized_pnl:  float = 0.0
        self._load()

    # ------------------------------------------------------------------ #
    #  Persistence                                                         #
    # ------------------------------------------------------------------ #

    def _save(self):
        state = {
            "center":          self.center,
            "levels":          self.levels,
            "spacing_pct":     self.spacing_pct,
            "open_positions":  self.open_positions,
            "pending_orders":  self.pending_orders,
            "total_bought":    self.total_bought,
            "total_sold":      self.total_sold,
            "realized_pnl":    self.realized_pnl,
        }
        with open(STATE_FILE, "w") as f:
            json.dump(state, f, indent=2)

    def _load(self):
        if not os.path.exists(STATE_FILE):
            return
        try:
            with open(STATE_FILE) as f:
                s = json.load(f)
            self.center          = s.get("center", 0.0)
            self.levels          = s.get("levels", [])
            self.spacing_pct     = s.get("spacing_pct", config.GRID_SPACING_PCT)
            self.open_positions  = s.get("open_positions", {})
            self.pending_orders  = s.get("pending_orders", {})
            self.total_bought    = s.get("total_bought", 0.0)
            self.total_sold      = s.get("total_sold", 0.0)
            self.realized_pnl    = s.get("realized_pnl", 0.0)
            logger.info(
                f"Grid loaded | center=${self.center:.4f} "
                f"spacing={self.spacing_pct*100:.3f}% "
                f"levels={len(self.levels)} open={len(self.open_positions)}"
            )
        except Exception as e:
            logger.warning(f"Could not load grid state: {e}")

    # ------------------------------------------------------------------ #
    #  Grid initialisation / reset                                         #
    # ------------------------------------------------------------------ #

    def initialise(self, current_price: float, spacing_pct: float = None):
        """Build or re-centre the grid around current_price.

        Args:
            current_price: price to centre the grid on
            spacing_pct: override grid spacing; falls back to config default
        """
        spacing = spacing_pct if spacing_pct is not None else config.GRID_SPACING_PCT
        self.center      = current_price
        self.spacing_pct = spacing
        self.levels      = [
            round(current_price * (1 - spacing * i), 6)
            for i in range(1, config.GRID_LEVELS + 1)
        ]
        self.open_positions = {}
        logger.info(
            f"Grid initialised | centre=${current_price:.4f} "
            f"spacing={spacing*100:.3f}% "
            f"levels={config.GRID_LEVELS} "
            f"size=${config.GRID_SIZE_USD}/level"
        )
        for i, lv in enumerate(self.levels, 1):
            logger.info(f"  Level {i:>2}: buy @ ${lv:.4f}  sell @ ${lv * (1 + spacing):.4f}")
        self._save()

    def needs_reset(self, current_price: float) -> bool:
        """Returns True if price has drifted far enough to re-centre the grid."""
        if not self.center:
            return False
        drift = abs(current_price - self.center) / self.center
        return drift >= config.GRID_RESET_THRESHOLD

    def soft_rebalance(self, shift_delta: float, spacing_pct: float = None) -> bool:
        """Shift the grid center toward current price without touching open positions.

        The center and levels are updated; open_positions are left completely intact
        since sell targets are stored per-position at record_buy() time.

        Returns True if rebalance was performed, False if skipped.
        """
        if not self.center or not self.levels:
            return False

        spacing    = spacing_pct if spacing_pct is not None else self.spacing_pct
        old_center = self.center
        new_center = self.center * (1 + shift_delta)
        new_levels = [
            round(new_center * (1 - spacing * i), 6)
            for i in range(1, config.GRID_LEVELS + 1)
        ]

        self.center      = new_center
        self.levels      = new_levels
        self.spacing_pct = spacing
        self._save()

        logger.info(
            f"SOFT REBALANCE | center ${old_center:.4f} → ${new_center:.4f} "
            f"(shift={shift_delta*100:+.2f}%) spacing={spacing*100:.3f}% | "
            f"{len(self.open_positions)} positions preserved"
        )
        return True

    # ------------------------------------------------------------------ #
    #  Order logic                                                         #
    # ------------------------------------------------------------------ #

    def check_buys(self, current_price: float) -> list:
        """
        Returns list of grid levels that should be bought right now:
        - price has dropped to or below the level
        - level not already open or pending
        - under max open positions cap (pending BUYs count toward cap)
        """
        to_buy = []
        pending_buy_count = sum(1 for p in self.pending_orders.values() if p["side"] == "BUY")
        open_count = len(self.open_positions) + pending_buy_count

        for level in self.levels:
            if open_count >= config.GRID_MAX_OPEN:
                break
            key = str(level)
            if key in self.open_positions or key in self.pending_orders:
                continue
            if current_price <= level:
                to_buy.append(level)
                open_count += 1

        return to_buy

    def check_sells(self, current_price: float) -> list:
        """
        Returns list of levels whose sell target has been reached.
        """
        to_sell = []
        for key, pos in self.open_positions.items():
            if current_price >= pos["sell_target"]:
                to_sell.append((float(key), pos))
        return to_sell

    def record_buy(self, level: float, price: float, qty: float, cost: float):
        sell_target = round(level * (1 + self.spacing_pct), 6)
        self.open_positions[str(level)] = {
            "qty":         qty,
            "cost":        cost,
            "buy_price":   price,
            "sell_target": sell_target,
        }
        self.total_bought += cost
        logger.info(
            f"GRID BUY  | level=${level:.4f} price=${price:.4f} "
            f"qty={qty:.4f} cost=${cost:.2f} → sell@${sell_target:.4f}"
        )
        self._save()

    def record_sell(self, level: float, price: float, qty: float, proceeds: float):
        key = str(level)
        pos = self.open_positions.pop(key, {})
        cost = pos.get("cost", 0)
        pnl  = proceeds - cost
        self.realized_pnl += pnl
        self.total_sold   += proceeds
        logger.info(
            f"GRID SELL | level=${level:.4f} price=${price:.4f} "
            f"qty={qty:.4f} proceeds=${proceeds:.2f} P&L=${pnl:+.4f}"
        )
        self._save()
        return pnl

    # ------------------------------------------------------------------ #
    #  Status                                                              #
    # ------------------------------------------------------------------ #

    def status(self, current_price: float) -> dict:
        unrealized = sum(
            (current_price - pos["buy_price"]) * pos["qty"]
            for pos in self.open_positions.values()
        )
        return {
            "center":         self.center,
            "spacing_pct":    self.spacing_pct,
            "levels":         len(self.levels),
            "open":           len(self.open_positions),
            "realized_pnl":   self.realized_pnl,
            "unrealized_pnl": unrealized,
            "total_pnl":      self.realized_pnl + unrealized,
        }
