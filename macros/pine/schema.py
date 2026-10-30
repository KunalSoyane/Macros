"""
macros/pine/schema.py — Declarative JSON Rule Intermediate Representation (IR) Schema.

Purely declarative data models representing parsed Pine Script trading strategies.
Guaranteed to contain zero executable code, shell calls, imports, or I/O primitives.
"""

from __future__ import annotations

from typing import Any, Literal
from pydantic import BaseModel, Field


class PineParameter(BaseModel):
    """Declarative user-configurable strategy parameter."""

    name: str
    param_type: Literal["int", "float", "bool", "string"] = "int"
    default_value: Any
    min_value: float | None = None
    max_value: float | None = None
    title: str = ""


class PineIndicator(BaseModel):
    """Declarative technical indicator declaration."""

    id: str  # Identifier assigned in script (e.g. 'fast_ma', 'rsi_val')
    fn: Literal["sma", "ema", "rsi", "macd", "bb", "atr", "stoch"]
    source: str = "close"
    length: int | str = 14  # Literal int or parameter reference name
    params: dict[str, Any] = Field(default_factory=dict)  # e.g. {'mult': 2.0}


class PineCondition(BaseModel):
    """Declarative conditional expression node."""

    op: Literal[
        "crossover",
        "crossunder",
        ">",
        "<",
        ">=",
        "<=",
        "==",
        "!=",
        "and",
        "or",
        "not",
    ]
    left: Any = None   # str (identifier/price) | float | int | PineCondition | None
    right: Any = None  # str (identifier/price) | float | int | PineCondition | None
    sub_conditions: list[PineCondition] = Field(default_factory=list)


class PineOrderRule(BaseModel):
    """Declarative order entry or exit rule."""

    id: str
    action: Literal["buy", "sell", "close"]
    condition: PineCondition
    stop_loss_pct: float | None = None
    take_profit_pct: float | None = None
    stop_loss_pts: float | None = None
    take_profit_pts: float | None = None
    qty: float | None = None


class PineRuleIR(BaseModel):
    """Root Declarative Rule Intermediate Representation for converted Pine Strategies."""

    version: str = "1.0"
    name: str
    overlay: bool = True
    default_qty_type: str = "percent_of_equity"
    default_qty_value: float = 10.0
    parameters: dict[str, PineParameter] = Field(default_factory=dict)
    indicators: list[PineIndicator] = Field(default_factory=list)
    entries: list[PineOrderRule] = Field(default_factory=list)
    exits: list[PineOrderRule] = Field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Convert IR to JSON-serializable dictionary."""
        return self.model_dump()
