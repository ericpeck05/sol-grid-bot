"""
Risk management checks.
All functions are pure calculations — no side effects.
"""

import config


def position_size(portfolio_value: float) -> float:
    """
    Returns the USD amount to allocate for a new position.
    Caps at MAX_POSITION_PCT of the total portfolio.
    """
    return portfolio_value * config.MAX_POSITION_PCT


def daily_loss_exceeded(day_start_value: float, current_value: float) -> bool:
    """
    Returns True if the portfolio has lost more than DAILY_LOSS_LIMIT_PCT today.
    """
    if day_start_value <= 0:
        return False
    loss_pct = (day_start_value - current_value) / day_start_value
    return loss_pct >= config.DAILY_LOSS_LIMIT_PCT


def max_positions_reached(open_position_count: int) -> bool:
    """Returns True if the maximum number of concurrent positions is already open."""
    return open_position_count >= config.MAX_OPEN_POSITIONS
