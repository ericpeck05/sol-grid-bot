"""
Quick terminal status for the grid bot.
Usage: python3 status.py
"""

import json
import os
import re
from datetime import datetime
from dotenv import load_dotenv

load_dotenv()

STARTING_BALANCE = float(os.getenv("PAPER_STARTING_BALANCE", "1000.0"))
GRID_STATE_FILE  = "grid_state.json"
INTEL_STATE_FILE = "intel_state.json"
LOG_FILE         = "trades.log"


def load_json(path):
    if not os.path.exists(path):
        return None
    with open(path) as f:
        return json.load(f)


def parse_grid_trades(log_file, n=15):
    trades = []
    if not os.path.exists(log_file):
        return trades
    with open(log_file) as f:
        for line in f:
            if "GRID BUY" in line or "GRID SELL" in line:
                trades.append(line.strip())
    return trades[-n:]


def main():
    grid  = load_json(GRID_STATE_FILE)
    intel = load_json(INTEL_STATE_FILE)

    print("=" * 62)
    print("  GRID BOT — STATUS")
    print("=" * 62)

    if not grid:
        print("  grid_state.json not found — bot hasn't run yet.")
    else:
        total_bought  = grid.get("total_bought", 0.0)
        total_sold    = grid.get("total_sold", 0.0)
        realized_pnl  = grid.get("realized_pnl", 0.0)
        center        = grid.get("center", 0.0)
        spacing_pct   = grid.get("spacing_pct", 0.003)
        open_pos      = grid.get("open_positions", {})
        levels        = grid.get("levels", [])

        cash = STARTING_BALANCE - total_bought + total_sold
        position_cost = sum(p.get("cost", 0) for p in open_pos.values())

        print(f"\n  Starting balance : ${STARTING_BALANCE:>10.2f}")
        print(f"  Cash on hand     : ${cash:>10.2f}")
        print(f"  Realized P&L     : ${realized_pnl:>+10.4f}  ({realized_pnl / STARTING_BALANCE * 100:+.2f}%)")
        print(f"\n  Grid centre      : ${center:.4f}")
        print(f"  Grid spacing     : {spacing_pct * 100:.3f}%")
        print(f"  Levels           : {len(levels)}")
        print(f"  Open positions   : {len(open_pos)}")

        if open_pos:
            print(f"\n  {'OPEN POSITIONS':}")
            print(f"  {'Level':>10}  {'Buy @':>10}  {'Qty':>10}  {'Cost':>8}  {'Sell @':>10}")
            print(f"  {'-'*58}")
            for key, pos in sorted(open_pos.items(), key=lambda x: float(x[0]), reverse=True):
                print(
                    f"  ${float(key):>9.4f}  ${pos['buy_price']:>9.4f}  "
                    f"{pos['qty']:>10.4f}  ${pos['cost']:>7.2f}  ${pos['sell_target']:>9.4f}"
                )

    print()

    if not intel:
        print("  intel_state.json not found — intelligence hasn't run yet.")
    else:
        updated_at = intel.get("updated_at")
        age_str = ""
        if updated_at:
            try:
                age_s = (datetime.now() - datetime.fromisoformat(updated_at)).total_seconds()
                age_str = f"  (updated {int(age_s)}s ago)"
            except Exception:
                pass

        print(f"  MARKET INTELLIGENCE{age_str}")
        print(f"  {'-'*58}")
        print(f"  ATR            : {intel.get('atr_pct', 0) * 100:.3f}%")
        print(f"  EMA slope      : {intel.get('ema_slope', 0) * 100:+.3f}%")
        print(f"  Trend bias     : {intel.get('trend_bias', '—')}")
        print(f"  Adaptive space : {intel.get('spacing_pct', 0) * 100:.3f}%")
        print(f"  Buys paused    : {'YES' if intel.get('buys_paused') else 'no'}")
        print(f"  Reason         : {intel.get('reason', '—')}")

    trades = parse_grid_trades(LOG_FILE)
    if trades:
        print(f"\n  RECENT GRID TRADES (last {len(trades)})")
        print(f"  {'-'*58}")
        for t in trades:
            clean = re.sub(r"^\S+ \| \S+ +\| ", "", t)
            print(f"  {clean}")
    else:
        print("\n  No grid trades yet.")

    print("\n" + "=" * 62)


if __name__ == "__main__":
    main()
