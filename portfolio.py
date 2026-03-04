"""
Virtual and real position tracking.
Maintains cash balance, open positions, and P&L calculations.
State is optionally persisted to portfolio_state.json for restart resilience.
"""

import json
import os
from datetime import date
from loguru import logger
import config


STATE_FILE = "portfolio_state.json"

PAPER_TRADING = os.getenv("PAPER_TRADING", "true").lower() == "true"
PAPER_STARTING_BALANCE = float(os.getenv("PAPER_STARTING_BALANCE", "1000.0"))


class Portfolio:
    def __init__(self):
        self.cash: float = 0.0
        # positions: {pair: {"entry_price": float, "size_usd": float, "qty": float}}
        self.positions: dict = {}
        self.day_start_value: float = 0.0
        self.trade_date: str = str(date.today())
        self._load_state()

    # ------------------------------------------------------------------ #
    #  State persistence                                                    #
    # ------------------------------------------------------------------ #

    def _load_state(self):
        if os.path.exists(STATE_FILE):
            try:
                with open(STATE_FILE) as f:
                    state = json.load(f)
                self.cash = state.get("cash", PAPER_STARTING_BALANCE)
                self.positions = state.get("positions", {})
                self.trade_date = state.get("trade_date", str(date.today()))
                self.day_start_value = state.get("day_start_value", self.cash)
                logger.info(f"Portfolio state loaded — cash=${self.cash:.2f}, positions={list(self.positions.keys())}")
                return
            except Exception as e:
                logger.warning(f"Could not load portfolio state: {e}")

        # Fresh start
        self.cash = PAPER_STARTING_BALANCE
        self.positions = {}
        self.day_start_value = PAPER_STARTING_BALANCE
        logger.info(f"New portfolio — starting balance=${self.cash:.2f}")
        self._save_state()

    def _save_state(self):
        state = {
            "cash": self.cash,
            "positions": self.positions,
            "trade_date": self.trade_date,
            "day_start_value": self.day_start_value,
        }
        with open(STATE_FILE, "w") as f:
            json.dump(state, f, indent=2)

    # ------------------------------------------------------------------ #
    #  Day reset                                                           #
    # ------------------------------------------------------------------ #

    def maybe_reset_day(self, current_portfolio_value: float):
        """Reset daily tracking if the calendar day has changed."""
        today = str(date.today())
        if self.trade_date != today:
            self.trade_date = today
            self.day_start_value = current_portfolio_value
            logger.info(f"New trading day — day start value=${current_portfolio_value:.2f}")
            self._save_state()

    # ------------------------------------------------------------------ #
    #  Position management                                                 #
    # ------------------------------------------------------------------ #

    def open_position(self, pair: str, price: float, size_usd: float):
        """Record a new position purchase."""
        if pair in self.positions:
            logger.warning(f"Already have a position in {pair}, skipping open")
            return

        qty = size_usd / price
        self.positions[pair] = {
            "entry_price": price,
            "size_usd": size_usd,
            "qty": qty,
            "highest_price": price,   # for trailing stop
        }
        self.cash -= size_usd
        logger.info(f"OPENED {pair} | price=${price:.4f} qty={qty:.6f} cost=${size_usd:.2f} | cash=${self.cash:.2f}")
        self._save_state()

    def close_position(self, pair: str, price: float) -> float:
        """
        Record closing a position. Returns realized P&L in USD.
        """
        if pair not in self.positions:
            logger.warning(f"No position in {pair} to close")
            return 0.0

        pos = self.positions[pair]
        proceeds = pos["qty"] * price
        pnl = proceeds - pos["size_usd"]
        self.cash += proceeds
        del self.positions[pair]
        logger.info(
            f"CLOSED {pair} | entry=${pos['entry_price']:.4f} exit=${price:.4f} "
            f"P&L=${pnl:+.2f} ({pnl / pos['size_usd'] * 100:+.1f}%) | cash=${self.cash:.2f}"
        )
        self._save_state()
        return pnl

    # ------------------------------------------------------------------ #
    #  Valuations & checks                                                 #
    # ------------------------------------------------------------------ #

    def get_position_value(self, pair: str, current_price: float) -> float:
        """Current market value of a position in USD."""
        if pair not in self.positions:
            return 0.0
        return self.positions[pair]["qty"] * current_price

    def get_total_value(self, prices: dict) -> float:
        """
        Total portfolio value: cash + all open positions marked to market.
        prices: {pair: current_price}
        """
        position_value = sum(
            self.get_position_value(pair, prices.get(pair, 0))
            for pair in self.positions
        )
        return self.cash + position_value

    def get_pnl(self, prices: dict) -> dict:
        """
        Returns daily and total P&L.
        prices: {pair: current_price}
        """
        total_value = self.get_total_value(prices)
        daily_pnl = total_value - self.day_start_value
        total_pnl = total_value - PAPER_STARTING_BALANCE
        return {
            "total_value": total_value,
            "daily_pnl": daily_pnl,
            "daily_pnl_pct": daily_pnl / self.day_start_value * 100 if self.day_start_value else 0,
            "total_pnl": total_pnl,
            "total_pnl_pct": total_pnl / PAPER_STARTING_BALANCE * 100 if PAPER_STARTING_BALANCE else 0,
        }

    def update_trailing_stop(self, pair: str, current_price: float):
        """Track the highest price seen since entry for the trailing stop."""
        if pair not in self.positions:
            return
        if current_price > self.positions[pair].get("highest_price", current_price):
            self.positions[pair]["highest_price"] = current_price
            self._save_state()

    def check_stop_loss(self, pair: str, current_price: float) -> bool:
        """
        Trailing stop: triggers if price drops TRAILING_STOP_PCT from its peak since entry.
        """
        if pair not in self.positions:
            return False
        pos = self.positions[pair]
        peak = pos.get("highest_price", pos["entry_price"])
        drop = (peak - current_price) / peak
        if drop >= config.TRAILING_STOP_PCT:
            logger.warning(
                f"TRAILING STOP triggered for {pair} | peak=${peak:.4f} "
                f"current=${current_price:.4f} drop={drop * 100:.1f}%"
            )
            return True
        return False

    def check_take_profit(self, pair: str, current_price: float) -> bool:
        """
        Returns True if the position has gained TAKE_PROFIT_PCT from entry.
        """
        if pair not in self.positions:
            return False
        entry = self.positions[pair]["entry_price"]
        gain = (current_price - entry) / entry
        if gain >= config.TAKE_PROFIT_PCT:
            logger.info(
                f"TAKE-PROFIT triggered for {pair} | entry=${entry:.4f} "
                f"current=${current_price:.4f} gain={gain * 100:.1f}%"
            )
            return True
        return False

    def is_holding(self, pair: str) -> bool:
        return pair in self.positions

    def open_position_count(self) -> int:
        return len(self.positions)
