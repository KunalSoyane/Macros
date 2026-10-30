"""
core/learner/reporter.py — Daily learning and parameter adaptation Discord reporter.
"""

from __future__ import annotations

import logging
from typing import Any

from core.alerts.discord import DiscordAlerter

logger = logging.getLogger(__name__)


class LearnerReporter:
    """Formats and dispatches daily self-tuning and adaptation summaries to Discord."""

    def __init__(self, alerter: DiscordAlerter | None = None) -> None:
        self.alerter = alerter or DiscordAlerter()

    def send_daily_report(
        self,
        strategy_weights: dict[str, float],
        adaptations: list[dict[str, Any]],
        rollbacks: list[dict[str, Any]],
        calibration_brier: float = 0.0,
    ) -> bool:
        """Dispatch daily self-tuning summary embed to Discord."""
        fields = []

        # 1. Strategy Weights
        weight_str = ", ".join(f"`{s}`: {w:.1%}" for s, w in strategy_weights.items())
        fields.append({
            "name": "🎯 Strategy Bandit Weights",
            "value": weight_str or "No weights set",
            "inline": False,
        })

        # 2. Adaptations Applied
        if adaptations:
            adj_lines = [
                f"• `{a.get('param_name')}`: {a.get('old_val', 0):.2f} ➔ "
                f"**{a.get('new_val', 0):.2f}** ({a.get('reason', '')})"
                for a in adaptations[:5]
            ]
            fields.append({
                "name": f"⚙️ Applied Adaptations ({len(adaptations)})",
                "value": "\n".join(adj_lines),
                "inline": False,
            })
        else:
            fields.append({
                "name": "⚙️ Applied Adaptations",
                "value": "No parameter changes applied today",
                "inline": False,
            })

        # 3. Rollbacks
        if rollbacks:
            rb_lines = [
                f"⚠️ Reverted to v{rb.get('version', 1)}: {rb.get('reason', 'Degradation detected')}"
                for rb in rollbacks[:3]
            ]
            fields.append({
                "name": "🚨 Rollbacks Triggered",
                "value": "\n".join(rb_lines),
                "inline": False,
            })
        else:
            fields.append({
                "name": "✅ Stability",
                "value": "Zero rollbacks triggered; parameters stable",
                "inline": False,
            })

        # 4. Calibration
        fields.append({
            "name": "📊 Confidence Calibration",
            "value": f"Brier Score: `{calibration_brier:.4f}` (lower is better)",
            "inline": True,
        })

        color = 0xEF4444 if rollbacks else (0x10B981 if adaptations else 0x3B82F6)

        return self.alerter.send_alert(
            title="🧠 Daily Learner & Parameter Tuning Report",
            description=(
                "Summary of multi-armed bandit allocations, calibrated confidence, "
                "and parameter bounds."
            ),
            color=color,
            fields=fields,
        )

    def send_promotion_report(
        self,
        promotion_results: list[Any],
    ) -> bool:
        """Dispatch strategy promotion/unproven readiness status to Discord."""
        fields = []
        for res in promotion_results:
            is_dict = isinstance(res, dict)
            if is_dict:
                name = res.get("strategy_name", "unknown")
                status = res.get("status", "unproven")
                reason = res.get("reason", "")
                trades = res.get("total_trades", 0)
            else:
                name = getattr(res, "strategy_name", "unknown")
                status = getattr(res, "status", "unproven")
                reason = getattr(res, "reason", "")
                trades = getattr(res, "total_trades", 0)
            badge = "🟢 PROMOTED" if status == "promoted" else "🟡 UNPROVEN"
            fields.append({
                "name": f"{badge}: `{name}` ({trades} trades)",
                "value": f"Status: **{status.upper()}**\nReason: {reason}",
                "inline": False,
            })
        all_promoted = bool(promotion_results) and all(
            getattr(r, "promoted", r.get("promoted", False) if isinstance(r, dict) else False)
            for r in promotion_results
        )
        return self.alerter.send_alert(
            title="🏁 Strategy Promotion Gate Status",
            description="Paper-trade promotion evaluation (>=100 trades, E>0, PF>1.3).",
            color=0x10B981 if all_promoted else 0xF59E0B,
            fields=fields,
        )

