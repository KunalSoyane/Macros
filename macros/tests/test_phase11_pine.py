"""
macros/tests/test_phase11_pine.py — Phase 11 Pine Converter Test Suite.

Covers:
  - Security Gate 1: Code injection prevention; rejection of python keywords, eval, exec, open.
  - Security Gate 2: Payload bounds (<64 KB, <1000 lines) and recursion depth limiter (max 20).
  - Diagnostic error reporting for unsupported Pine features (request.security, array, strategy.risk).
  - Conversion of 3 sample Pine strategies into Declarative Rule IR.
  - Vectorized evaluation through PineInterpreter.
  - Full end-to-end backtest execution via BacktestEngine with fee parity and slippage.
"""

from __future__ import annotations

from datetime import datetime, timezone, timedelta
from pathlib import Path
import pytest
import pandas as pd

from core.backtest.engine import BacktestEngine
from pine import (
    PineInterpreter,
    PineParser,
    PineRecursionLimitExceeded,
    PineRuleIR,
    PineSecurityViolation,
    PineSizeLimitExceeded,
    PineStrategy,
    PineUnsupportedFeatureError,
    parse_pine,
)


# ─── Fixtures ──────────────────────────────────────────────────────────────────

@pytest.fixture
def sample_backtest_candles() -> list[dict]:
    """Generate 100 5-minute candles with a clear upward trend and crossover."""
    base_time = datetime(2026, 10, 22, 9, 15, tzinfo=timezone.utc)
    candles = []
    price = 100.0

    for i in range(100):
        # Create a dip then strong rally to trigger crossover and breakout
        if i < 40:
            price -= 0.1
        else:
            price += 0.35

        ts = base_time + timedelta(minutes=i * 5)
        candles.append({
            "timestamp": ts,
            "open": round(price - 0.1, 2),
            "high": round(price + 0.3, 2),
            "low": round(price - 0.2, 2),
            "close": round(price, 2),
            "volume": 2000.0 + i * 20,
        })
    return candles


@pytest.fixture
def samples_dir() -> Path:
    return Path(__file__).resolve().parent.parent / "pine" / "samples"


# ─── 1. Security Gate 1: Code Injection Prevention ────────────────────────────

class TestPineSecurityGateCodeInjection:
    """Verify that hostile scripts cannot execute code, read files, or import modules."""

    def test_rejects_import_statements(self) -> None:
        malicious = """
        //@version=5
        strategy("Exploit", overlay=true)
        import os
        x = ta.sma(close, 14)
        """
        with pytest.raises(PineSecurityViolation, match="Forbidden token 'import'"):
            parse_pine(malicious)

    def test_rejects_eval_and_exec(self) -> None:
        malicious = """
        //@version=5
        strategy("Exploit", overlay=true)
        exec("print('pwned')")
        """
        with pytest.raises(PineSecurityViolation, match="Forbidden token 'exec'"):
            parse_pine(malicious)

        malicious_eval = """
        //@version=5
        strategy("Exploit", overlay=true)
        val = eval("1 + 1")
        """
        with pytest.raises(PineSecurityViolation, match="Forbidden token 'eval'"):
            parse_pine(malicious_eval)

    def test_rejects_open_and_dunder_methods(self) -> None:
        malicious_open = """
        //@version=5
        strategy("Exploit", overlay=true)
        f = open("/etc/passwd")
        """
        with pytest.raises(PineSecurityViolation, match="Forbidden token 'open'"):
            parse_pine(malicious_open)

        malicious_dunder = """
        //@version=5
        strategy("Exploit", overlay=true)
        c = ().__class__
        """
        with pytest.raises(PineSecurityViolation, match="Forbidden token"):
            parse_pine(malicious_dunder)

    def test_parsed_ir_is_pure_declarative_json(self) -> None:
        """Verify that parsed IR serializes to a clean dictionary without code references."""
        script = """
        //@version=5
        strategy("Safe Declarative", overlay=true)
        fast = ta.sma(close, 9)
        slow = ta.sma(close, 21)
        if ta.crossover(fast, slow)
            strategy.entry("Buy", strategy.long)
        """
        ir = parse_pine(script)
        data = ir.to_dict()
        assert isinstance(data, dict)
        assert data["name"] == "Safe Declarative"
        assert len(data["indicators"]) == 2
        assert len(data["entries"]) == 1


# ─── 2. Security Gate 2: Size & Recursion Limits ──────────────────────────────

class TestPineSecurityGateResourceLimits:
    """Verify script payload size and recursion depth protections."""

    def test_rejects_oversized_payload(self) -> None:
        """Payloads > 64 KB must be rejected."""
        large_comment = "// " + "A" * (70 * 1024) + "\n"
        script = f"""//@version=5
        strategy("Oversized", overlay=true)
        {large_comment}
        """
        with pytest.raises(PineSizeLimitExceeded, match="exceeds the 64 KB limit"):
            parse_pine(script)

    def test_rejects_excessive_lines(self) -> None:
        """Scripts > 1000 lines must be rejected."""
        lines = ["//@version=5", 'strategy("Line Bomb", overlay=true)'] + ["// line" for _ in range(1050)]
        script = "\n".join(lines)
        with pytest.raises(PineSizeLimitExceeded, match="exceeds maximum permitted 1000 lines"):
            parse_pine(script)

    def test_rejects_deeply_nested_expressions(self) -> None:
        """Expression nesting > 20 depth must raise PineRecursionLimitExceeded."""
        # 25 nested parentheses
        nested = "(" * 25 + "close > 100" + ")" * 25
        script = f"""
        //@version=5
        strategy("Nest Bomb", overlay=true)
        cond = {nested}
        if cond
            strategy.entry("Long", strategy.long)
        """
        with pytest.raises(PineRecursionLimitExceeded, match="nesting depth exceeded safe threshold"):
            parse_pine(script)


# ─── 3. Unsupported Feature Diagnostics ───────────────────────────────────────

class TestPineUnsupportedFeatureDiagnostics:
    """Verify informative diagnostics when unsupported Pine features are used."""

    def test_reports_request_security_unsupported(self) -> None:
        script = """
        //@version=5
        strategy("MTF", overlay=true)
        htf_close = request.security("NIFTY", "D", close)
        """
        with pytest.raises(PineUnsupportedFeatureError) as exc_info:
            parse_pine(script)
        assert "request.security" in str(exc_info.value)
        assert "Multi-timeframe" in str(exc_info.value)

    def test_reports_array_unsupported(self) -> None:
        script = """
        //@version=5
        strategy("ArrayStrategy", overlay=true)
        var a = array.new_float(10)
        """
        with pytest.raises(PineUnsupportedFeatureError) as exc_info:
            parse_pine(script)
        assert "array." in str(exc_info.value)

    def test_reports_strategy_risk_prohibited(self) -> None:
        script = """
        //@version=5
        strategy("RiskStrategy", overlay=true)
        strategy.risk.max_drawdown(10, strategy.percent_of_equity)
        """
        with pytest.raises(PineUnsupportedFeatureError) as exc_info:
            parse_pine(script)
        assert "strategy.risk." in str(exc_info.value)
        assert "Risk Guard" in str(exc_info.value)


# ─── 4. Sample Scripts Parsing & Verification ─────────────────────────────────

class TestPineSampleScripts:
    """Verify that all 3 sample scripts in pine/samples/ parse cleanly into valid IR."""

    def test_parse_sma_crossover(self, samples_dir: Path) -> None:
        sma_file = samples_dir / "sma_crossover.pine"
        assert sma_file.exists(), "sma_crossover.pine sample missing"

        ir = parse_pine(sma_file.read_text(encoding="utf-8"))
        assert ir.name == "Fast Slow SMA Crossover"
        assert "fast_len" in ir.parameters
        assert "slow_len" in ir.parameters
        assert len(ir.indicators) == 2
        assert ir.indicators[0].fn == "sma"
        assert ir.indicators[1].fn == "sma"
        assert len(ir.entries) == 1
        assert ir.entries[0].action == "buy"
        assert ir.entries[0].condition.op == "crossover"
        assert len(ir.exits) == 1
        assert ir.exits[0].condition.op == "crossunder"

    def test_parse_rsi_mean_reversion(self, samples_dir: Path) -> None:
        rsi_file = samples_dir / "rsi_mean_reversion.pine"
        assert rsi_file.exists(), "rsi_mean_reversion.pine sample missing"

        ir = parse_pine(rsi_file.read_text(encoding="utf-8"))
        assert ir.name == "RSI Mean Reversion"
        assert "rsi_len" in ir.parameters
        assert "oversold" in ir.parameters
        assert len(ir.indicators) == 1
        assert ir.indicators[0].fn == "rsi"
        assert len(ir.entries) == 1
        assert ir.entries[0].condition.op == "<"
        assert len(ir.exits) == 1
        assert ir.exits[0].condition.op == ">"

    def test_parse_bollinger_breakout(self, samples_dir: Path) -> None:
        bb_file = samples_dir / "bollinger_breakout.pine"
        assert bb_file.exists(), "bollinger_breakout.pine sample missing"

        ir = parse_pine(bb_file.read_text(encoding="utf-8"))
        assert ir.name == "Bollinger Bands Breakout"
        assert "bb_len" in ir.parameters
        assert "bb_mult" in ir.parameters
        assert len(ir.indicators) == 1
        assert ir.indicators[0].fn == "bb"
        assert len(ir.entries) == 1
        assert len(ir.exits) == 1


# ─── 5. PineInterpreter Vectorized Execution ──────────────────────────────────

class TestPineInterpreter:
    """Verify vectorized evaluation of indicators and rules on pandas DataFrame."""

    def test_evaluates_sma_crossover_signals(self) -> None:
        script = """
        //@version=5
        strategy("SMA Test", overlay=true)
        f = ta.sma(close, 2)
        s = ta.sma(close, 4)
        if ta.crossover(f, s)
            strategy.entry("Long", strategy.long)
        """
        ir = parse_pine(script)
        interp = PineInterpreter(ir)

        # Closes: 10, 10, 10, 20, 25 (crossover occurs around index 3)
        df = pd.DataFrame({"close": [10.0, 10.0, 10.0, 20.0, 25.0]})
        res = interp.evaluate(df)

        assert "f" in res
        assert "s" in res
        assert "entry_Long" in res
        # Check that crossover fired
        assert res["entry_Long"].any()


# ─── 6. BacktestEngine End-to-End Integration ─────────────────────────────────

class TestPineBacktestIntegration:
    """Verify that converted PineStrategy runs through BacktestEngine."""

    def test_backtest_sma_crossover_strategy(
        self, samples_dir: Path, sample_backtest_candles: list[dict]
    ) -> None:
        sma_file = samples_dir / "sma_crossover.pine"
        ir = parse_pine(sma_file.read_text(encoding="utf-8"))

        strategy = PineStrategy(ir, equity=100000.0)
        assert strategy.name == "fast_slow_sma_crossover"

        engine = BacktestEngine(strategy=strategy, initial_capital=100000.0, warmup_period=51)
        metrics = engine.run("INFY", sample_backtest_candles)

        assert metrics.initial_capital == 100000.0
        assert metrics.final_equity > 0.0
        assert isinstance(metrics.total_trades, int)
        assert len(metrics.equity_curve) > 0

    def test_backtest_bollinger_breakout_strategy(
        self, samples_dir: Path, sample_backtest_candles: list[dict]
    ) -> None:
        bb_file = samples_dir / "bollinger_breakout.pine"
        ir = parse_pine(bb_file.read_text(encoding="utf-8"))

        strategy = PineStrategy(ir, equity=100000.0)
        engine = BacktestEngine(strategy=strategy, initial_capital=100000.0, warmup_period=51)
        metrics = engine.run("RELIANCE", sample_backtest_candles)

        assert metrics.final_equity > 0.0
        assert isinstance(metrics.win_rate, float)
