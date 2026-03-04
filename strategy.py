"""
MACD + RSI signal generation on 5-minute candles.

Entry logic:
  BUY  — MACD line crosses above signal line AND RSI between RSI_BUY_MIN and RSI_BUY_MAX
  SELL — MACD line crosses below signal line AND RSI above RSI_SELL_MIN

This filters out the single-candle whipsaws that hurt EMA crossover strategies
on 1-minute charts. The MACD signal line acts as a second layer of smoothing.
"""

import pandas as pd
import pandas_ta as ta
from loguru import logger
import config


def compute_indicators(df: pd.DataFrame) -> pd.DataFrame:
    """
    Adds MACD, MACD signal, MACD histogram, RSI, trend EMA, and volume MA.
    Requires at least MACD_SLOW + MACD_SIGNAL + RSI_PERIOD rows.
    """
    min_rows = config.MACD_SLOW + config.MACD_SIGNAL + config.RSI_PERIOD
    if df.empty or len(df) < min_rows:
        logger.warning(f"Not enough candle data ({len(df)} rows, need {min_rows})")
        return df

    df = df.copy()

    # MACD — returns DataFrame with columns MACD_12_26_9, MACDh_12_26_9, MACDs_12_26_9
    macd = ta.macd(df["close"], fast=config.MACD_FAST, slow=config.MACD_SLOW, signal=config.MACD_SIGNAL)
    df["macd"]        = macd.iloc[:, 0]   # MACD line
    df["macd_signal"] = macd.iloc[:, 2]   # Signal line
    df["macd_hist"]   = macd.iloc[:, 1]   # Histogram

    df["rsi"]       = ta.rsi(df["close"], length=config.RSI_PERIOD)
    df["ema_trend"] = ta.ema(df["close"], length=config.TREND_EMA)
    df["volume_ma"] = df["volume"].rolling(config.VOLUME_LOOKBACK).mean()

    return df


def get_signal(df: pd.DataFrame) -> str:
    """
    BUY  — MACD crosses above signal line AND RSI_BUY_MIN < RSI < RSI_BUY_MAX
    SELL — MACD crosses below signal line AND RSI > RSI_SELL_MIN
    HOLD — everything else
    """
    required = {"macd", "macd_signal", "rsi"}
    if df.empty or not required.issubset(df.columns):
        return "HOLD"

    df_valid = df.dropna(subset=list(required))
    if len(df_valid) < 2:
        return "HOLD"

    prev = df_valid.iloc[-2]
    curr = df_valid.iloc[-1]

    # MACD crossovers
    macd_crossed_above = prev["macd"] <= prev["macd_signal"] and curr["macd"] > curr["macd_signal"]
    macd_crossed_below = prev["macd"] >= prev["macd_signal"] and curr["macd"] < curr["macd_signal"]

    rsi = curr["rsi"]
    trend_ok = (not config.REQUIRE_TREND_CONFIRMATION) or (curr["close"] > curr["ema_trend"])
    volume_ok = (not config.REQUIRE_VOLUME_CONFIRMATION) or (curr["volume"] > curr["volume_ma"])

    if macd_crossed_above and config.RSI_BUY_MIN < rsi < config.RSI_BUY_MAX and trend_ok and volume_ok:
        logger.debug(
            f"BUY | MACD={curr['macd']:.4f} signal={curr['macd_signal']:.4f} "
            f"hist={curr['macd_hist']:.4f} RSI={rsi:.1f}"
        )
        return "BUY"

    if macd_crossed_below and rsi > config.RSI_SELL_MIN:
        logger.debug(
            f"SELL | MACD={curr['macd']:.4f} signal={curr['macd_signal']:.4f} "
            f"hist={curr['macd_hist']:.4f} RSI={rsi:.1f}"
        )
        return "SELL"

    return "HOLD"
