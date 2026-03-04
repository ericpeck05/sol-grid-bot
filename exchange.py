"""
Coinbase Advanced Trade API wrapper.
Handles both live API calls and paper trading simulation.
"""

import os
import uuid
import pandas as pd
from datetime import datetime, timezone, timedelta
from dotenv import load_dotenv
from loguru import logger

load_dotenv()

PAPER_TRADING = os.getenv("PAPER_TRADING", "true").lower() == "true"
API_KEY = os.getenv("COINBASE_API_KEY", "")
API_SECRET = os.getenv("COINBASE_API_SECRET", "")

# Granularity string → seconds mapping (for candle time range calculation)
GRANULARITY_SECONDS = {
    "ONE_MINUTE": 60,
    "FIVE_MINUTE": 300,
    "FIFTEEN_MINUTE": 900,
    "THIRTY_MINUTE": 1800,
    "ONE_HOUR": 3600,
    "TWO_HOUR": 7200,
    "SIX_HOUR": 21600,
    "ONE_DAY": 86400,
}

_client = None

# In-memory paper order store — lost on restart (intentional; bot.py clears pending_orders on startup)
# {order_id: {side, limit_price, base_size, status, filled_size, avg_fill_price}}
_paper_orders: dict = {}


def _get_client():
    global _client
    if _client is None:
        if not API_KEY or not API_SECRET:
            raise ValueError(
                "COINBASE_API_KEY and COINBASE_API_SECRET must be set in .env"
            )
        from coinbase.rest import RESTClient
        _client = RESTClient(api_key=API_KEY, api_secret=API_SECRET)
    return _client


def get_candles(pair: str, granularity: str = "ONE_HOUR", limit: int = 100) -> pd.DataFrame:
    """
    Fetch OHLCV candles for a trading pair.
    Returns a DataFrame with columns: timestamp, open, high, low, close, volume.
    Sorted oldest → newest.
    """
    seconds = GRANULARITY_SECONDS.get(granularity, 3600)
    end_time = datetime.now(timezone.utc)
    start_time = end_time - timedelta(seconds=seconds * limit)

    client = _get_client()
    response = client.get_candles(
        product_id=pair,
        start=int(start_time.timestamp()),
        end=int(end_time.timestamp()),
        granularity=granularity,
    )

    candles = response.candles
    if not candles:
        logger.warning(f"No candle data returned for {pair}")
        return pd.DataFrame()

    rows = []
    for c in candles:
        rows.append({
            "timestamp": pd.to_datetime(int(c.start), unit="s", utc=True),
            "open": float(c.open),
            "high": float(c.high),
            "low": float(c.low),
            "close": float(c.close),
            "volume": float(c.volume),
        })

    df = pd.DataFrame(rows).sort_values("timestamp").reset_index(drop=True)
    return df


def get_current_price(pair: str) -> float:
    """Fetch the latest trade price for a pair."""
    client = _get_client()
    response = client.get_best_bid_ask(product_ids=[pair])
    for product in response.pricebooks:
        if product.product_id == pair:
            # Use mid-price between best bid and ask
            bid = float(product.bids[0].price) if product.bids else 0
            ask = float(product.asks[0].price) if product.asks else 0
            if bid and ask:
                return (bid + ask) / 2
            return bid or ask
    raise ValueError(f"Could not get price for {pair}")


def place_market_order(pair: str, side: str, quote_size: float) -> dict:
    """
    Place a market order.
    In paper trading mode, logs the simulated order and returns a mock result.
    In live mode, submits a real order via the Coinbase API.

    Args:
        pair: e.g. "BTC-USD"
        side: "BUY" or "SELL"
        quote_size: USD amount to buy/sell

    Returns:
        dict with order details
    """
    if PAPER_TRADING:
        logger.info(f"[PAPER] {side} {pair} — ${quote_size:.2f}")
        return {
            "paper": True,
            "pair": pair,
            "side": side,
            "quote_size": quote_size,
            "status": "FILLED",
        }

    client = _get_client()
    import uuid
    order_id = str(uuid.uuid4())

    if side == "BUY":
        response = client.market_order_buy(
            client_order_id=order_id,
            product_id=pair,
            quote_size=str(round(quote_size, 2)),
        )
    else:
        response = client.market_order_sell(
            client_order_id=order_id,
            product_id=pair,
            quote_size=str(round(quote_size, 2)),
        )

    order = response.success_response
    logger.info(f"[LIVE] {side} {pair} — ${quote_size:.2f} | order_id={order.order_id}")
    return {
        "paper": False,
        "pair": pair,
        "side": side,
        "quote_size": quote_size,
        "order_id": order.order_id,
        "status": "SUBMITTED",
    }


def place_limit_order(pair: str, side: str, base_size: float, limit_price: float) -> dict:
    """
    Place a GTC limit order.

    Args:
        pair:        e.g. "SOL-USD"
        side:        "BUY" or "SELL"
        base_size:   quantity in base currency (SOL)
        limit_price: limit price in USD

    Returns:
        dict with at least {"order_id": str, "status": str}
    """
    if PAPER_TRADING:
        order_id = str(uuid.uuid4())
        _paper_orders[order_id] = {
            "side":           side,
            "limit_price":    limit_price,
            "base_size":      base_size,
            "status":         "OPEN",
            "filled_size":    0.0,
            "avg_fill_price": 0.0,
        }
        logger.info(
            f"[PAPER] LIMIT {side} {pair} | {base_size:.4f} @ ${limit_price:.4f} | order_id={order_id[:8]}"
        )
        return {"order_id": order_id, "status": "OPEN"}

    client = _get_client()
    order_id = str(uuid.uuid4())
    if side == "BUY":
        response = client.limit_order_gtc_buy(
            client_order_id=order_id,
            product_id=pair,
            base_size=str(round(base_size, 8)),
            limit_price=str(round(limit_price, 4)),
        )
    else:
        response = client.limit_order_gtc_sell(
            client_order_id=order_id,
            product_id=pair,
            base_size=str(round(base_size, 8)),
            limit_price=str(round(limit_price, 4)),
        )
    order = response.success_response
    logger.info(
        f"[LIVE] LIMIT {side} {pair} | {base_size:.4f} @ ${limit_price:.4f} | order_id={order.order_id}"
    )
    return {"order_id": order.order_id, "status": "OPEN"}


def update_paper_fills(current_price: float) -> None:
    """
    Simulate fill logic for paper limit orders.
    Call at the top of every tick (paper mode only).
    - BUY fills when current_price <= limit_price
    - SELL fills when current_price >= limit_price
    """
    for order_id, order in _paper_orders.items():
        if order["status"] != "OPEN":
            continue
        filled = False
        if order["side"] == "BUY" and current_price <= order["limit_price"]:
            filled = True
        elif order["side"] == "SELL" and current_price >= order["limit_price"]:
            filled = True
        if filled:
            order["status"]         = "FILLED"
            order["avg_fill_price"] = order["limit_price"]
            order["filled_size"]    = order["base_size"]
            logger.info(
                f"[PAPER] LIMIT {order['side']} FILLED @ ${order['limit_price']:.4f} "
                f"qty={order['base_size']:.4f} | order_id={order_id[:8]}"
            )


def get_order_status(order_id: str) -> dict:
    """
    Returns {"status": str, "filled_size": float, "avg_fill_price": float}.
    Status values: "OPEN", "FILLED", "CANCELLED"
    """
    if PAPER_TRADING:
        order = _paper_orders.get(order_id)
        if not order:
            return {"status": "UNKNOWN", "filled_size": 0.0, "avg_fill_price": 0.0}
        return {
            "status":         order["status"],
            "filled_size":    order["filled_size"],
            "avg_fill_price": order["avg_fill_price"],
        }

    client = _get_client()
    response = client.get_order(order_id=order_id)
    o = response.order
    # Coinbase status values include FILLED, OPEN, CANCELLED, etc.
    return {
        "status":         o.status,
        "filled_size":    float(o.filled_size or 0),
        "avg_fill_price": float(o.average_filled_price or 0),
    }


def cancel_order(order_id: str) -> bool:
    """Cancel an open order. Returns True on success."""
    if PAPER_TRADING:
        order = _paper_orders.get(order_id)
        if order and order["status"] == "OPEN":
            order["status"] = "CANCELLED"
        return True

    try:
        client = _get_client()
        client.cancel_orders(order_ids=[order_id])
        return True
    except Exception as e:
        logger.warning(f"cancel_order failed for {order_id}: {e}")
        return False
