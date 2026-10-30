"""
macros/scripts/run_paper_evaluation.py — CLI Runner for 1–2 Week Paper Evaluation.

Usage:
    python -m scripts.run_paper_evaluation --days 10 --capital 1000.0
"""

from __future__ import annotations

import argparse
import logging
from pathlib import Path
import sys

from eval.audit_verifier import AuditVerifier
from eval.orchestrator import PaperEvaluationOrchestrator
from eval.reporter import PaperEvaluationReporter


def main() -> None:
    parser = argparse.ArgumentParser(description="Run Macros multi-day paper evaluation.")
    parser.add_argument("--days", type=int, default=10, help="Number of trading days to simulate (default: 10).")
    parser.add_argument("--capital", type=float, default=1000.0, help="Initial evaluation capital in INR (default: 1000).")
    parser.add_argument("--output-dir", type=str, default="reports", help="Directory for generated markdown reports.")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    logger = logging.getLogger("paper_eval")

    logger.info("Starting Phase 12 Paper Evaluation: %d days, Initial Capital: ₹%.2f", args.days, args.capital)

    orchestrator = PaperEvaluationOrchestrator(initial_capital=args.capital)
    result = orchestrator.run_evaluation(trading_days=args.days)

    reporter = PaperEvaluationReporter(output_dir=Path(args.output_dir))

    # Generate daily reports
    for day_stat in result.daily_stats:
        reporter.generate_daily_report(day_stat)

    # Generate weekly summary report
    summary_md = reporter.generate_weekly_summary(result)

    # Verify audit invariants
    AuditVerifier.verify_no_hard_cap_breaches(result.audit_events)
    AuditVerifier.verify_freeze_mechanics(result.audit_events)

    print("\n" + "=" * 60)
    print("PHASE 12 PAPER EVALUATION COMPLETE")
    print("=" * 60)
    print(f"Final Equity:        ₹{result.final_equity:,.2f} ({result.net_pnl:+,.2f})")
    print(f"Total Trades:        {result.total_trades}")
    print(f"Win Rate:            {result.win_rate * 100:.1f}%")
    print(f"Profit Factor:       {result.profit_factor:.2f}")
    print(f"Max Drawdown:        {result.max_drawdown_pct:.2f}%")
    print(f"Sharpe Ratio:        {result.sharpe_ratio:.2f}")
    print(f"Hard-Cap Breaches:   {result.hard_cap_breaches} (Zero Required)")
    print(f"Reports Written To:  {args.output_dir}/")
    print("=" * 60 + "\n")


if __name__ == "__main__":
    main()
