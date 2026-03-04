"""
Streamlit dashboard for the grid trading bot — SOL-USD.
Run with: streamlit run dashboard.py
Auto-refreshes every 15 seconds.
"""

import json
import os
import re
import sys
from datetime import datetime

import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from dotenv import load_dotenv

sys.path.insert(0, os.path.dirname(__file__))
load_dotenv()

# Bridge Streamlit Cloud secrets → os.environ so existing os.getenv() calls work
# (has no effect locally where .env is already loaded by load_dotenv above)
try:
    for _k, _v in st.secrets.items():
        if isinstance(_v, str):
            os.environ.setdefault(_k, _v)
except Exception:
    pass

import config
import exchange

STARTING_BALANCE = float(os.getenv("PAPER_STARTING_BALANCE", "1000.0"))
PAPER_TRADING = os.getenv("PAPER_TRADING", "true").lower() == "true"
GRID_STATE_FILE  = "grid_state.json"
INTEL_STATE_FILE = "intel_state.json"
LOG_FILE = "trades.log"
PAIR = config.TRADING_PAIRS[0]

st.set_page_config(page_title="Grid Bot — SOL", page_icon="⚡", layout="wide")
st.markdown('<meta http-equiv="refresh" content="15">', unsafe_allow_html=True)


# ------------------------------------------------------------------ #
#  Data loaders                                                        #
# ------------------------------------------------------------------ #

@st.cache_data(ttl=15)
def load_grid_state():
    if not os.path.exists(GRID_STATE_FILE):
        return {
            "center": 0, "levels": [], "open_positions": {},
            "total_bought": 0.0, "total_sold": 0.0, "realized_pnl": 0.0,
            "spacing_pct": config.GRID_SPACING_PCT,
        }
    with open(GRID_STATE_FILE) as f:
        return json.load(f)


@st.cache_data(ttl=15)
def load_intel():
    _default = {
        "reason":      "insufficient data — using static defaults",
        "buys_paused": False,
        "spacing_pct": config.GRID_SPACING_PCT,
        "atr_pct":     0.0,
        "ema_slope":   0.0,
        "trend_bias":  "NEUTRAL",
        "shift_delta": 0.0,
        "updated_at":  None,
    }
    # Return cached file if it is still fresh (written by bot within the last interval)
    if os.path.exists(INTEL_STATE_FILE):
        try:
            with open(INTEL_STATE_FILE) as f:
                data = json.load(f)
            updated_at = data.get("updated_at")
            if updated_at:
                age_s = (datetime.now() - datetime.fromisoformat(updated_at)).total_seconds()
                if age_s <= config.INTEL_INTERVAL_SECONDS:
                    return data
        except Exception:
            pass
    # File missing or stale — run analysis directly so the dashboard is self-sufficient
    try:
        import intelligence
        grid_data = load_grid_state()
        state = intelligence.analyse(
            PAIR,
            grid_data.get("center", 0.0),
            grid_data.get("levels", []),
        )
        data = state.to_dict()
        data["updated_at"] = datetime.now().isoformat()
        with open(INTEL_STATE_FILE, "w") as f:
            json.dump(data, f, indent=2)
        return data
    except Exception:
        return _default


@st.cache_data(ttl=15)
def load_price():
    try:
        return exchange.get_current_price(PAIR)
    except Exception:
        return 0.0


@st.cache_data(ttl=30)
def load_candles():
    try:
        return exchange.get_candles(PAIR, "ONE_MINUTE", 120)
    except Exception:
        return pd.DataFrame()


@st.cache_data(ttl=15)
def load_trades():
    trades = []
    if not os.path.exists(LOG_FILE):
        return trades
    with open(LOG_FILE) as f:
        for line in f:
            if "GRID BUY" in line or "GRID SELL" in line:
                m = re.match(r"(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}) \| \w+ +\| (.+)", line.strip())
                if m:
                    detail = m.group(2)
                    kind = "🟢 BUY" if "GRID BUY" in detail else "🔴 SELL"
                    pnl_match = re.search(r"P&L=([+\-]\$?[\d.]+)", detail)
                    pnl = pnl_match.group(1) if pnl_match else ""
                    trades.append({"Time": m.group(1), "Type": kind, "Detail": detail, "P&L": pnl})
    return trades


# ------------------------------------------------------------------ #
#  Load data                                                           #
# ------------------------------------------------------------------ #

with st.spinner("Loading grid data..."):
    grid        = load_grid_state()
    intel       = load_intel()
    price       = load_price()
    df_candles  = load_candles()
    trades      = load_trades()

open_positions = grid.get("open_positions", {})
levels         = grid.get("levels", [])
center         = grid.get("center", 0.0)
realized_pnl   = grid.get("realized_pnl", 0.0)
total_bought   = grid.get("total_bought", 0.0)
total_sold     = grid.get("total_sold", 0.0)

# Use adaptive spacing from live grid state, fall back to intel, then config
active_spacing = grid.get("spacing_pct", intel.get("spacing_pct", config.GRID_SPACING_PCT))

# Cash = starting balance minus net capital deployed to date
cash           = STARTING_BALANCE - total_bought + total_sold
unrealized_pnl = sum(
    (price - pos["buy_price"]) * pos["qty"]
    for pos in open_positions.values()
) if price else 0.0
position_value = sum(pos["qty"] * price for pos in open_positions.values()) if price else 0.0
total_value    = cash + position_value


# ------------------------------------------------------------------ #
#  Header                                                              #
# ------------------------------------------------------------------ #

mode = "🟡 PAPER" if PAPER_TRADING else "🔴 LIVE"
st.title(f"⚡ Grid Bot — SOL-USD  {mode}")
spacing_delta_str = (
    f" ({(active_spacing - config.GRID_SPACING_PCT) * 100:+.2f}% vs static)"
    if abs(active_spacing - config.GRID_SPACING_PCT) > 0.00005
    else ""
)
st.caption(
    f"Grid spacing: {active_spacing * 100:.3f}%{spacing_delta_str}  •  "
    f"Levels: {config.GRID_LEVELS}  •  "
    f"Size: ${config.GRID_SIZE_USD}/level  •  "
    f"Max open: {config.GRID_MAX_OPEN}  •  "
    f"Refreshes every 15s"
)


# ------------------------------------------------------------------ #
#  Metrics row                                                         #
# ------------------------------------------------------------------ #

st.markdown("---")
c1, c2, c3, c4, c5, c6 = st.columns(6)
c1.metric("SOL Price",       f"${price:,.4f}" if price else "—")
c2.metric("Portfolio Value", f"${total_value:,.2f}")
c3.metric("Cash",            f"${cash:,.2f}")
c4.metric("Open Positions",  f"{len(open_positions)} / {config.GRID_MAX_OPEN}")
c5.metric("Realized P&L",    f"${realized_pnl:+,.4f}",
          delta=f"{realized_pnl / STARTING_BALANCE * 100:+.3f}%" if STARTING_BALANCE else None)
c6.metric("Unrealized P&L",  f"${unrealized_pnl:+,.4f}")
st.markdown("---")


# ------------------------------------------------------------------ #
#  Market Intelligence panel                                           #
# ------------------------------------------------------------------ #

st.subheader("🧠 Market Intelligence")

i1, i2, i3, i4, i5 = st.columns(5)
i1.metric("ATR",          f"{intel.get('atr_pct', 0) * 100:.3f}%")
i2.metric("Trend Bias",   intel.get("trend_bias", "—"))
i3.metric(
    "Grid Spacing",
    f"{intel.get('spacing_pct', active_spacing) * 100:.3f}%",
    delta=f"{(intel.get('spacing_pct', active_spacing) - config.GRID_SPACING_PCT) * 100:+.3f}% vs static"
    if abs(intel.get("spacing_pct", active_spacing) - config.GRID_SPACING_PCT) > 0.00005
    else None,
)
i4.metric("Buys Paused",  "YES" if intel.get("buys_paused") else "no")
i5.metric("EMA Slope",    f"{intel.get('ema_slope', 0) * 100:+.3f}%")

reason      = intel.get("reason", "")
buys_paused = intel.get("buys_paused", False)
updated_at  = intel.get("updated_at")

if buys_paused:
    st.markdown(f"<p style='color:#ff5555;font-size:0.85em;'>{reason}</p>", unsafe_allow_html=True)
else:
    st.caption(reason)

if updated_at:
    try:
        st.caption(f"Last intel update: {datetime.fromisoformat(updated_at).strftime('%H:%M:%S')}")
    except Exception:
        pass

st.markdown("---")


# ------------------------------------------------------------------ #
#  Grid chart + open positions                                         #
# ------------------------------------------------------------------ #

left, right = st.columns([3, 2])

with left:
    st.subheader("📈 SOL Price + Grid Levels")

    if df_candles.empty:
        st.warning("Waiting for candle data...")
    else:
        fig = go.Figure()

        # Candlestick / price line
        fig.add_trace(go.Scatter(
            x=df_candles["timestamp"],
            y=df_candles["close"],
            name="SOL/USD",
            line=dict(color="#8be9fd", width=1.5),
        ))

        # Grid levels
        open_keys = set(open_positions.keys())
        for lv in levels:
            key    = str(lv)
            is_open = key in open_keys
            color  = "#50fa7b" if is_open else "#44475a"
            dash   = "solid"   if is_open else "dot"
            label  = f"${lv:.4f} ✓" if is_open else f"${lv:.4f}"
            fig.add_hline(
                y=lv,
                line_color=color, line_dash=dash, line_width=1,
                annotation_text=label,
                annotation_font_size=9, annotation_font_color=color,
            )
            # Sell target for open positions
            if is_open:
                sell_tgt = open_positions[key]["sell_target"]
                fig.add_hline(
                    y=sell_tgt,
                    line_color="#ff79c6", line_dash="dot", line_width=1,
                    annotation_text=f"→sell ${sell_tgt:.4f}",
                    annotation_font_size=9, annotation_font_color="#ff79c6",
                )

        # Centre marker
        if center:
            fig.add_hline(
                y=center,
                line_color="#ffb86c", line_dash="dash", line_width=1.5,
                annotation_text=f"Centre ${center:.4f}",
                annotation_font_size=10, annotation_font_color="#ffb86c",
            )

        fig.update_layout(
            height=420,
            margin=dict(l=0, r=60, t=10, b=0),
            paper_bgcolor="#0e1117",
            plot_bgcolor="#0e1117",
            font=dict(color="#cdd6f4", size=10),
            legend=dict(orientation="h", y=1.06, font=dict(size=9)),
            xaxis=dict(showgrid=False),
            yaxis=dict(showgrid=True, gridcolor="#2a2a3e"),
        )
        st.plotly_chart(fig, use_container_width=True)

with right:
    st.subheader("📂 Open Grid Positions")
    if not open_positions:
        st.info("No open positions — waiting for price to drop to a grid level.")
    else:
        rows = []
        for key, pos in sorted(open_positions.items(), key=lambda x: float(x[0]), reverse=True):
            lv      = float(key)
            unreal  = (price - pos["buy_price"]) * pos["qty"] if price else 0
            unreal_pct = unreal / pos["cost"] * 100 if pos["cost"] else 0
            rows.append({
                "Level":       f"${lv:.4f}",
                "Buy @":       f"${pos['buy_price']:.4f}",
                "Qty":         f"{pos['qty']:.4f} SOL",
                "Cost":        f"${pos['cost']:.2f}",
                "Sell Target": f"${pos['sell_target']:.4f}",
                "Unreal P&L":  f"${unreal:+.3f} ({unreal_pct:+.1f}%)",
            })
        st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True)

    st.markdown("")
    st.subheader("🎯 Grid Summary")
    ga, gb = st.columns(2)
    ga.metric("Centre",      f"${center:.4f}" if center else "—")
    gb.metric("Active Levels", f"{len(levels)}")
    ga.metric("Total Bought", f"${total_bought:.2f}")
    gb.metric("Total Sold",   f"${total_sold:.2f}")


st.markdown("---")


# ------------------------------------------------------------------ #
#  P&L over time (from trade log)                                      #
# ------------------------------------------------------------------ #

if trades:
    sell_trades = [t for t in trades if t["Type"] == "🔴 SELL"]
    if sell_trades:
        st.subheader("💰 Realized P&L per Completed Trade")
        pnl_vals = []
        for t in sell_trades:
            m = re.search(r"P&L=([+\-])([\d.]+)", t["Detail"])
            if m:
                sign = 1 if m.group(1) == "+" else -1
                pnl_vals.append({"Time": t["Time"], "P&L": sign * float(m.group(2))})
        if pnl_vals:
            df_pnl = pd.DataFrame(pnl_vals)
            df_pnl["Cumulative"] = df_pnl["P&L"].cumsum()
            fig2 = go.Figure()
            bar_colors = ["#50fa7b" if v >= 0 else "#ff5555" for v in df_pnl["P&L"]]
            fig2.add_trace(go.Bar(
                x=df_pnl["Time"], y=df_pnl["P&L"],
                name="P&L per trade", marker_color=bar_colors,
            ))
            fig2.add_trace(go.Scatter(
                x=df_pnl["Time"], y=df_pnl["Cumulative"],
                name="Cumulative", line=dict(color="#ffb86c", width=2),
            ))
            fig2.update_layout(
                height=250,
                margin=dict(l=0, r=0, t=10, b=0),
                paper_bgcolor="#0e1117",
                plot_bgcolor="#0e1117",
                font=dict(color="#cdd6f4", size=10),
                legend=dict(orientation="h", y=1.1),
                xaxis=dict(showgrid=False),
                yaxis=dict(showgrid=True, gridcolor="#2a2a3e"),
            )
            st.plotly_chart(fig2, use_container_width=True)
        st.markdown("---")


# ------------------------------------------------------------------ #
#  Trade history table                                                 #
# ------------------------------------------------------------------ #

st.subheader("📋 Trade History")

if not trades:
    st.info("No grid trades yet — waiting for price to hit a grid level.")
else:
    buys  = [t for t in trades if t["Type"] == "🟢 BUY"]
    sells = [t for t in trades if t["Type"] == "🔴 SELL"]

    s1, s2, s3 = st.columns(3)
    s1.metric("Total Events", len(trades))
    s2.metric("Buys  🟢", len(buys))
    s3.metric("Sells 🔴", len(sells))

    df_trades = pd.DataFrame(reversed(trades))[["Time", "Type", "Detail"]]
    st.dataframe(df_trades, use_container_width=True, hide_index=True)


st.markdown("---")
st.caption(
    f"Last refreshed: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}  •  {PAIR}  •  "
    f"Grid centre: ${center:.4f}" if center else f"Last refreshed: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}  •  {PAIR}"
)
