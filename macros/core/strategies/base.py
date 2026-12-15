"""
core/strategies/base.py — BaseStrategy ABC that all strategy plugins must implement.

Security contract:
  - generate() receives only TechnicalSnapshot and RegimeSnapshot — pure data structs.
  - No network, DB, or file access is permitted inside any strategy.
  - The sandbox (sandbox.py) enforces this at import time.

Usage:
    class MyStrategy(BaseStrategy):
        name = "my_strategy"
        version = "1.0.0"

        def generate(self, symbol, snapshot, regime):
            ...
            return Proposal(...)  # or None
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from core.analysis.indicators import TechnicalSnapshot
    from core.analysis.regime import RegimeSnapshot
    from core.strategies.proposal import Proposal


class BaseStrategy(ABC):
    """
    Abstract base for all strategy plugins.

    Class-level attributes ``name`` and ``version`` must be set on every
    concrete subclass.  The runner uses ``name`` as the primary key into
    the ``strategies`` DB table.
    """

    #: Unique strategy identifier — must match ``strategies.name`` in DB.
    name: str
    #: Semantic version string e.g. "1.0.0".
    version: str = "1.0.0"
    #: Last rejection reason set before returning None
    last_reject: str | None = None

    @abstractmethod
    def generate(
        self,
        symbol: str,
        snapshot: TechnicalSnapshot,
        regime: RegimeSnapshot,
    ) -> Proposal | None:
        """
        Evaluate one symbol and optionally emit a trade proposal.

        Args:
            symbol:   Exchange symbol (already screener-validated).
            snapshot: Pre-computed technical indicators for the symbol.
            regime:   Current market regime classification.

        Returns:
            A ``Proposal`` if a signal exists, or ``None`` if no trade is indicated.

        Constraints (enforced by sandbox at import time):
            - Must not perform I/O of any kind (network, file, DB, Redis).
            - Must not import external packages beyond the stdlib allowlist.
            - Must execute in deterministic time (no sleeps, blocking calls).
            - Must return within 1 second (the runner enforces a timeout).
        """

    def __repr__(self) -> str:
        return f"<Strategy name={self.name!r} version={self.version!r}>"
