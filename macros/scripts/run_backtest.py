"""
macros/scripts/run_backtest.py — CLI Backtest Runner for Macros Strategies.

Usage:
    docker compose exec macros-core python -m scripts.run_backtest --strategy momentum --symbol RELIANCE --days 30
"""

from __future__ import annotations

import argparse
import logging
import sys

from core.backtest.runner import BacktestRunner, generate_backtest_candles


def main() -> None:
    parser = argparse.ArgumentParser(description="Run Macros Strategy Backtest")
    parser.add_argument("--strategy", type=str, default="momentum", choices=["momentum", "breakout", "mean_reversion"], help="Strategy name")
    parser.add_argument("--symbol", type=str, default="RELIANCE", help="Symbol to test (e.g. RELIANCE, TCS, INFY, ETHUSDT)")
    parser.add_argument("--days", type=int, default=30, help="Number of trading days to simulate")
    parser.add_argument("--capital", type=float, default=100000.0, help="Initial capital in INR")
    parser.add_argument("--slippage", type=float, default=0.0005, help="Slippage percentage (0.0005 = 0.05%)")
    args = parser.parse_args()

    logging.basicConfig(level=logging.WARNING, format="%(asctime)s [%(levelname)s] %(message)s")

    print("\n" + "=" * 65)
    print(f"📊 RUNNING BACKTEST: {args.strategy.upper()} on {args.symbol.upper()}")
    print("=" * 65)
    print(f"• Days Simulated:   {args.days} days (~{args.days * 75} 5-minute candles)")
    print(f"• Initial Capital:  ₹{args.capital:,.2f}")
    print(f"• Slippage Model:   {args.slippage * 100:.2f}% (with full Upstox STT & Brokerage fees)")
    print(f"• Volatility SL/TP: Dynamic ATR-based tiering (Reward:Risk >= 2.0:1)")
    print("-" * 65)

    runner = BacktestRunner(initial_capital=args.capital, slippage_pct=args.slippage)
    candles = generate_backtest_candles(args.symbol, days=args.days)
    
    result = runner.run_strategy(
        strategy=args.strategy,
        symbol=args.symbol,
        candles=candles,
        run_walk_forward=True,
        save_to_db=True,
    )

    pnl = result["net_pnl"]
    pnl_sign = "+" if pnl >= 0 else ""
    pnl_color = "\033[92m" if pnl >= 0 else "\033[91m"
    reset = "\033[0m"

    print(f"• Final Equity:     ₹{result['final_equity']:,.2f}")
    print(f"• Net PnL:          {pnl_color}{pnl_sign}₹{pnl:,.2f} ({pnl / args.capital * 100:+.2f}%){reset}")
    print(f"• Total Trades:     {result['total_trades']}")
    print(f"• Win Rate:         {result['win_rate'] * 100:.1f}%")
    print(f"• Profit Factor:    {result['profit_factor']:.2f}")
    print(f"• Max Drawdown:     {result['max_drawdown_pct']:.2f}%")
    print(f"• Sharpe Ratio:     {result['sharpe_ratio']:.2f}")

    wf = result.get("walk_forward_metrics")
    if wf:
        windows = wf.get("windows", [])
        is_wrs = [w["is_metrics"]["win_rate"] for w in windows if "is_metrics" in w and w["is_metrics"].get("total_trades", 0) > 0]
        oos_wrs = [w["oos_metrics"]["win_rate"] for w in windows if "oos_metrics" in w and w["oos_metrics"].get("total_trades", 0) > 0]
        oos_pfs = [w["oos_metrics"]["profit_factor"] for w in windows if "oos_metrics" in w and w["oos_metrics"].get("total_trades", 0) > 0]

        avg_is_wr = (sum(is_wrs) / len(is_wrs)) if is_wrs else 0.0
        avg_oos_wr = (sum(oos_wrs) / len(oos_wrs)) if oos_wrs else 0.0
        avg_oos_pf = (sum(oos_pfs) / len(oos_pfs)) if oos_pfs else 0.0
        status = wf.get("status", "N/A")
        wfe = wf.get("avg_wfe", 0.0)
        oos_pnl = wf.get("total_oos_net_pnl", 0.0)

        print("\n" + "-" * 65)
        print("🔍 WALK-FORWARD VALIDATION (Out-of-Sample Robustness):")
        print(f"• In-Sample Win Rate:      {avg_is_wr * 100:.1f}%")
        print(f"• Out-of-Sample Win Rate:  {avg_oos_wr * 100:.1f}%")
        print(f"• OOS Profit Factor:       {avg_oos_pf:.2f}")
        print(f"• Walk-Forward Efficiency: {wfe:.2f}")
        print(f"• Total OOS Net PnL:       ₹{oos_pnl:,.2f}")
        print(f"• Robustness Status:       {status}")
    print("=" * 65 + "\n")


if __name__ == "__main__":
    main()
