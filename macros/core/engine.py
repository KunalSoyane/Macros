"""
core/engine.py — Continuous Trading & Research Cycle Engine for Macros.

Coordinates autonomous decision cycles:
1. Ingests/seeds market instruments and candles.
2. Runs Screener and Regime Classifier.
3. Generates strategy Proposals (Momentum, Breakout, MeanReversion).
4. Fetches live financial RSS news from allow-listed sources (Economic Times, Google News RSS, Moneycontrol).
5. Invokes Devil's Advocate Agent + LLM Router (FreeLLM / Gemini / Groq) for qualitative counter-theses.
6. Enforces the ±0.20 bounded confidence influence cap.
7. Persists proposals and AI research enrichments to PostgreSQL (proposals & proposal_enrichments tables).
8. Routes approved orders through Risk Guard (HMAC signing) and updates paper portfolio.
"""

from __future__ import annotations

import json
import logging
import random
import time
import zoneinfo
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import UTC, date, datetime, time as dt_time, timedelta, timezone
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import insert

from config import (
    DATA_FEED_FREEZE_KEY,
    GLOBAL_FREEZE_KEY,
    LOSS_LIMIT_FREEZE_KEY,
    settings,
)
from core.analysis.indicators import compute_snapshot
from core.analysis.regime import RegimeClassifier
from core.data.db import get_db_session
from core.data.models import Candle, EquitySnapshot, Instrument, Position, Trade, ViabilityObservation
from core.data.router import resolve_data_client
from core.research.calendar import MacroCalendar
from core.research.devils_advocate import DevilsAdvocateAgent
from core.research.enricher import EnrichedProposal, ProposalEnricher
from core.research.fetcher import NewsItem, SafeFetcher
from core.research.llm_router import LLMRouter
from core.strategies.allocator import AllocatorConfig, ProposalAllocator
from core.strategies.breakout import BreakoutStrategy
from core.strategies.donchian_breakout import DonchianBreakoutStrategy
from core.strategies.gap_and_go import GapAndGoStrategy
from core.strategies.mean_reversion import MeanReversionStrategy
from core.strategies.momentum import MomentumStrategy
from core.strategies.orb import ORBStrategy
from core.strategies.proposal import Proposal
from core.strategies.sector_rs import SectorRSStrategy
from core.strategies.sizing import derive_dynamic_sl_tp
from core.strategies.squeeze_breakout import SqueezeBreakoutStrategy
from core.strategies.vwap_pullback import VWAPPullbackStrategy
from exec.fees import evaluate_cost_gate
from exec.paper_broker import PaperBroker
from risk_guard.client import RemoteRiskGuardClient
from core.alerts.discord import DiscordAlerter
from core.analysis.sanity import PriceSanityGuard
from core.data.client_coindcx import CoinDCXDataClient
from core.data.client_upstox import UpstoxDataClient
from core.data.resampler import resample_1m_to_timeframe
from core.data.universe import build_universe
from login.upstox_login import get_redis_client

IST = timezone(timedelta(hours=5, minutes=30))

logger = logging.getLogger(__name__)

# Curated allow-listed financial RSS feeds
ALLOWLISTED_NEWS_FEEDS = [
    "https://economictimes.indiatimes.com/markets/rssfeeds/1977021501.cms",
    "https://news.google.com/rss/search?q=NSE+stocks+India&hl=en-IN&gl=IN&ceid=IN:en",
]

# NOTE: prices are seed placeholders only (from your comments where given; others are rough
# estimates I cannot confirm). Overwrite from live Upstox/CoinDCX data before use.
DEFAULT_ACTIVE_INSTRUMENTS = [
    # --- Original ---
    {"symbol": "RELIANCE",   "exchange": "NSE", "segment": "EQUITY", "sector": "ENERGY",     "price": 2850.0},
    {"symbol": "TCS",        "exchange": "NSE", "segment": "EQUITY", "sector": "TECHNOLOGY", "price": 4120.0},
    {"symbol": "INFY",       "exchange": "NSE", "segment": "EQUITY", "sector": "TECHNOLOGY", "price": 1880.0},
    {"symbol": "HDFCBANK",   "exchange": "NSE", "segment": "EQUITY", "sector": "FINANCE",    "price": 1680.0},
    {"symbol": "TATAMOTORS", "exchange": "NSE", "segment": "EQUITY", "sector": "AUTO",       "price": 965.0},
    {"symbol": "ICICIBANK",  "exchange": "NSE", "segment": "EQUITY", "sector": "FINANCE",    "price": 1240.0},
    {"symbol": "BTCUSDT",    "exchange": "COINDCX", "segment": "CRYPTO", "sector": "CRYPTO", "price": 67500.0},

    # --- Energy / Utilities ---
    {"symbol": "IOCL",       "exchange": "NSE", "segment": "EQUITY", "sector": "ENERGY",     "price": 142.22},
    {"symbol": "ONGC",       "exchange": "NSE", "segment": "EQUITY", "sector": "ENERGY",     "price": 235.0},
    {"symbol": "BPCL",       "exchange": "NSE", "segment": "EQUITY", "sector": "ENERGY",     "price": 309.0},
    {"symbol": "GAIL",       "exchange": "NSE", "segment": "EQUITY", "sector": "ENERGY",     "price": 173.0},
    {"symbol": "NTPC",       "exchange": "NSE", "segment": "EQUITY", "sector": "ENERGY",     "price": 360.0},
    {"symbol": "POWERGRID",  "exchange": "NSE", "segment": "EQUITY", "sector": "ENERGY",     "price": 285.0},
    {"symbol": "TATAPOWER",  "exchange": "NSE", "segment": "EQUITY", "sector": "ENERGY",     "price": 375.0},
    {"symbol": "COALINDIA",  "exchange": "NSE", "segment": "EQUITY", "sector": "ENERGY",     "price": 439.0},
    {"symbol": "NHPC",       "exchange": "NSE", "segment": "EQUITY", "sector": "ENERGY",     "price": 79.84},
    {"symbol": "SUZLON",     "exchange": "NSE", "segment": "EQUITY", "sector": "ENERGY",     "price": 58.14},
    {"symbol": "JPPOWER",    "exchange": "NSE", "segment": "EQUITY", "sector": "ENERGY",     "price": 17.95},
    {"symbol": "RPOWER",     "exchange": "NSE", "segment": "EQUITY", "sector": "ENERGY",     "price": 34.20},

    # --- Metals & Mining ---
    {"symbol": "TATASTEEL",  "exchange": "NSE", "segment": "EQUITY", "sector": "METALS",     "price": 186.24},
    {"symbol": "SAIL",       "exchange": "NSE", "segment": "EQUITY", "sector": "METALS",     "price": 167.13},
    {"symbol": "NATIONALUM", "exchange": "NSE", "segment": "EQUITY", "sector": "METALS",     "price": 185.50},
    {"symbol": "HINDALCO",   "exchange": "NSE", "segment": "EQUITY", "sector": "METALS",     "price": 650.0},
    {"symbol": "JSWSTEEL",   "exchange": "NSE", "segment": "EQUITY", "sector": "METALS",     "price": 950.0},
    {"symbol": "VEDL",       "exchange": "NSE", "segment": "EQUITY", "sector": "METALS",     "price": 450.0},

    # --- Banking & Finance ---
    {"symbol": "SBIN",       "exchange": "NSE", "segment": "EQUITY", "sector": "FINANCE",    "price": 800.0},
    {"symbol": "AXISBANK",   "exchange": "NSE", "segment": "EQUITY", "sector": "FINANCE",    "price": 1150.0},
    {"symbol": "KOTAKBANK",  "exchange": "NSE", "segment": "EQUITY", "sector": "FINANCE",    "price": 1900.0},
    {"symbol": "BAJFINANCE", "exchange": "NSE", "segment": "EQUITY", "sector": "FINANCE",    "price": 7000.0},
    {"symbol": "PNB",        "exchange": "NSE", "segment": "EQUITY", "sector": "FINANCE",    "price": 107.42},
    {"symbol": "BANKBARODA", "exchange": "NSE", "segment": "EQUITY", "sector": "FINANCE",    "price": 250.0},
    {"symbol": "CANBK",      "exchange": "NSE", "segment": "EQUITY", "sector": "FINANCE",    "price": 110.0},
    {"symbol": "IOB",        "exchange": "NSE", "segment": "EQUITY", "sector": "FINANCE",    "price": 62.10},
    {"symbol": "YESBANK",    "exchange": "NSE", "segment": "EQUITY", "sector": "FINANCE",    "price": 24.30},
    {"symbol": "IREDA",      "exchange": "NSE", "segment": "EQUITY", "sector": "FINANCE",    "price": 128.65},
    {"symbol": "IRFC",       "exchange": "NSE", "segment": "EQUITY", "sector": "FINANCE",    "price": 178.20},

    # --- Technology ---
    {"symbol": "WIPRO",      "exchange": "NSE", "segment": "EQUITY", "sector": "TECHNOLOGY", "price": 480.0},
    {"symbol": "HCLTECH",    "exchange": "NSE", "segment": "EQUITY", "sector": "TECHNOLOGY", "price": 1600.0},
    {"symbol": "TECHM",      "exchange": "NSE", "segment": "EQUITY", "sector": "TECHNOLOGY", "price": 1500.0},

    # --- Auto ---
    {"symbol": "MARUTI",     "exchange": "NSE", "segment": "EQUITY", "sector": "AUTO",       "price": 12000.0},
    {"symbol": "M&M",        "exchange": "NSE", "segment": "EQUITY", "sector": "AUTO",       "price": 3000.0},
    {"symbol": "OLAELEC",    "exchange": "NSE", "segment": "EQUITY", "sector": "AUTO",       "price": 44.44},

    # --- FMCG / Consumer ---
    {"symbol": "ITC",        "exchange": "NSE", "segment": "EQUITY", "sector": "FMCG",       "price": 290.0},
    {"symbol": "HINDUNILVR", "exchange": "NSE", "segment": "EQUITY", "sector": "FMCG",       "price": 2400.0},
    {"symbol": "TRIDENT",    "exchange": "NSE", "segment": "EQUITY", "sector": "TEXTILES",   "price": 38.60},

    # --- Pharma ---
    {"symbol": "SUNPHARMA",  "exchange": "NSE", "segment": "EQUITY", "sector": "PHARMA",     "price": 1700.0},

    # --- Telecom ---
    {"symbol": "BHARTIARTL", "exchange": "NSE", "segment": "EQUITY", "sector": "TELECOM",    "price": 1700.0},
    {"symbol": "IDEA",       "exchange": "NSE", "segment": "EQUITY", "sector": "TELECOM",    "price": 14.64},

    # --- Infra / Capital Goods / Defence ---
    {"symbol": "LT",         "exchange": "NSE", "segment": "EQUITY", "sector": "INFRA",      "price": 3600.0},
    {"symbol": "ADANIPORTS", "exchange": "NSE", "segment": "EQUITY", "sector": "INFRA",      "price": 1400.0},
    {"symbol": "GMRINFRA",   "exchange": "NSE", "segment": "EQUITY", "sector": "INFRA",      "price": 92.45},
    {"symbol": "IRB",        "exchange": "NSE", "segment": "EQUITY", "sector": "INFRA",      "price": 58.75},
    {"symbol": "BEL",        "exchange": "NSE", "segment": "EQUITY", "sector": "DEFENCE",    "price": 330.0},
    {"symbol": "HAL",        "exchange": "NSE", "segment": "EQUITY", "sector": "DEFENCE",    "price": 4500.0},

    # --- Realty ---
    {"symbol": "DLF",        "exchange": "NSE", "segment": "EQUITY", "sector": "REALTY",     "price": 800.0},

    # --- Crypto (CoinDCX) ---
    {"symbol": "ETHUSDT",    "exchange": "COINDCX", "segment": "CRYPTO", "sector": "CRYPTO", "price": 3500.0},
    {"symbol": "SOLUSDT",    "exchange": "COINDCX", "segment": "CRYPTO", "sector": "CRYPTO", "price": 170.0},
    {"symbol": "XRPUSDT",    "exchange": "COINDCX", "segment": "CRYPTO", "sector": "CRYPTO", "price": 0.55},
    {"symbol": "BNBUSDT",    "exchange": "COINDCX", "segment": "CRYPTO", "sector": "CRYPTO", "price": 600.0},
    {"symbol": "DOGEUSDT",   "exchange": "COINDCX", "segment": "CRYPTO", "sector": "CRYPTO", "price": 0.15},
]


class TradingEngine:
    """Core autonomous trading, screening, and research coordinator."""

    def __init__(self) -> None:
        self.fetcher = SafeFetcher()
        self.llm_router = LLMRouter()
        self.devils_advocate = DevilsAdvocateAgent(router=self.llm_router)
        self.calendar = MacroCalendar()
        self.enricher = ProposalEnricher(
            agent=self.devils_advocate,
            calendar=self.calendar,
            fetcher=self.fetcher,
        )
        self.allocator = ProposalAllocator(
            config=AllocatorConfig(
                selected_per_cycle=settings.SELECTED_PER_CYCLE,
                equity=settings.START_CAPITAL_INR,
            )
        )
        self.regime_classifier = RegimeClassifier()
        self.strategies = [
            MomentumStrategy(equity=settings.START_CAPITAL_INR),
            BreakoutStrategy(equity=settings.START_CAPITAL_INR),
            MeanReversionStrategy(equity=settings.START_CAPITAL_INR),
            ORBStrategy(),
            VWAPPullbackStrategy(equity=settings.START_CAPITAL_INR),
            GapAndGoStrategy(),
            DonchianBreakoutStrategy(equity=settings.START_CAPITAL_INR),
            SectorRSStrategy(),
            SqueezeBreakoutStrategy(equity=settings.START_CAPITAL_INR),
        ]
        self.risk_guard = RemoteRiskGuardClient()
        self.r = get_redis_client()
        self.redis_failure_count: int = 0
        self.alerter = DiscordAlerter()
        from exec.broker_factory import get_broker
        self.broker = get_broker(redis_client=self.r, alerter=self.alerter)
        self.upstox_client = UpstoxDataClient(redis_client=self.r)
        self.coindcx_client = CoinDCXDataClient()
        self.clients_map = {
            "upstox": self.upstox_client,
            "coindcx": self.coindcx_client,
        }
        self.sanity_guard = PriceSanityGuard(redis_client=self.r)
        self.alerter = DiscordAlerter()
        # Kronos ML signal client (non-fatal; returns None when disabled or on failure)
        from core.research.kronos_client import KronosClient
        self.kronos_client: KronosClient = KronosClient()
        _k_breaker = "OPEN" if self.kronos_client.is_circuit_open() else "CLOSED"
        _k_infl = getattr(settings, "KRONOS_SCORE_INFLUENCE_CAP", 0.15) if (self.kronos_client.is_enabled and not self.kronos_client.is_circuit_open()) else 0.0
        logger.info(
            "Kronos ML signal: %s (service_url=%s, breaker_state=%s, influence=%.2f)",
            "ENABLED" if self.kronos_client.is_enabled else "DISABLED",
            self.kronos_client.service_url,
            _k_breaker,
            _k_infl,
        )
        # Step 0c: purge any contaminated crypto candle keys from Redis (once per process start).
        self._purge_contaminated_crypto_candles()
        # Cache for lazy instrument creation and 1m candle high-water mark
        self._instrument_cache: dict[str, int] = {}
        self._instrument_cache_date: date | None = None
        self._candle_hwm: dict[str, datetime] = {}
        self._init_instrument_cache()
        self._init_candle_hwm()

    def _init_instrument_cache(self) -> None:
        """Seed / load active instruments into in-memory cache."""
        try:
            today_ist = datetime.now(timezone(timedelta(hours=5, minutes=30))).date()
            with get_db_session() as session:
                rows = session.scalars(select(Instrument)).all()
                self._instrument_cache = {inst.symbol: inst.id for inst in rows}
                self._instrument_cache_date = today_ist
        except Exception as exc:
            logger.debug("Could not initialize instrument cache: %s", exc)

    def _get_instrument_id(self, symbol: str, exchange: str = "NSE", segment: str = "EQUITY") -> int | None:
        """Get instrument id from cache or lazily create/fetch from DB; refreshed daily."""
        today_ist = datetime.now(timezone(timedelta(hours=5, minutes=30))).date()
        if self._instrument_cache_date != today_ist:
            self._init_instrument_cache()

        if symbol in self._instrument_cache:
            return self._instrument_cache[symbol]

        try:
            with get_db_session() as session:
                inst = session.scalars(
                    select(Instrument).where(Instrument.symbol == symbol)
                ).first()
                if not inst:
                    inst = Instrument(
                        symbol=symbol,
                        exchange=exchange,
                        segment=segment,
                        lot_size=1,
                        tick_size=0.05,
                        is_active=True,
                    )
                    session.add(inst)
                    session.flush()
                self._instrument_cache[symbol] = inst.id
                return inst.id
        except Exception as exc:
            logger.warning("Could not resolve or create instrument for %s: %s", symbol, exc)
            return None

    def _init_candle_hwm(self) -> None:
        """Initialize in-memory high-water mark for 1-minute candle persistence."""
        try:
            with get_db_session() as session:
                rows = session.execute(
                    select(Instrument.symbol, func.max(Candle.ts))
                    .join(Candle, Instrument.id == Candle.instrument_id)
                    .where(Candle.interval == "1m")
                    .group_by(Instrument.symbol)
                ).all()
                for sym, max_ts in rows:
                    if max_ts:
                        self._candle_hwm[sym] = max_ts
        except Exception as exc:
            logger.debug("Could not initialize candle high-water mark: %s", exc)

    def _persist_completed_1m_candles(self, sym: str, raw_1m_candles: list[Any]) -> int:
        """
        Persist raw 1-minute completed bars to Postgres (new rows only above high-water mark).
        interval='1m', source='upstox_live'. Never synthetic.
        Failures are non-fatal to cycle: logged, Discord alerted at most once per day, retried next cycle.
        """
        if not raw_1m_candles:
            return 0

        # Completed bars only: exclude in-progress current minute bar
        now_utc = datetime.now(timezone.utc)
        current_minute_start = now_utc.replace(second=0, microsecond=0)
        completed = [c for c in raw_1m_candles if getattr(c, "ts", None) and c.ts < current_minute_start]
        if not completed:
            return 0

        hwm = self._candle_hwm.get(sym)
        new_bars = [c for c in completed if hwm is None or c.ts > hwm]
        if not new_bars:
            return 0

        inst_id = self._get_instrument_id(sym)
        if not inst_id:
            return 0

        values = [
            {
                "instrument_id": inst_id,
                "ts": c.ts,
                "open": float(c.open),
                "high": float(c.high),
                "low": float(c.low),
                "close": float(c.close),
                "volume": float(c.volume),
                "interval": "1m",
                "source": "upstox_live",
            }
            for c in new_bars
        ]

        try:
            with get_db_session() as session:
                stmt = insert(Candle).values(values)
                stmt = stmt.on_conflict_do_nothing(
                    constraint="uq_candle_instrument_ts_interval"
                )
                session.execute(stmt)

            self._candle_hwm[sym] = max(c.ts for c in new_bars)
            return len(new_bars)
        except Exception as exc:
            logger.error("DB candle persistence failed for %s: %s", sym, exc)
            # Discord alert once per calendar day
            today_str = datetime.now(timezone(timedelta(hours=5, minutes=30))).date().isoformat()
            flag_key = f"macros:alert:db_candle_failure:{today_str}"
            try:
                if not self.r.get(flag_key):
                    self.r.set(flag_key, "1", ex=86400)
                    if hasattr(self, "alerter") and self.alerter:
                        self.alerter.send_alert(
                            title="Database Candle Persistence Error",
                            description=f"Non-fatal DB failure persisting 1m candles for {sym}: {exc}",
                            color=0xE74C3C,
                        )
            except Exception as r_err:
                logger.debug("Could not dispatch Discord alert flag for candle failure: %s", r_err)
            return 0

    def _record_equity_snapshot(self) -> EquitySnapshot | None:
        """Record an EquitySnapshot row each cycle with current realized and unrealized PnL."""
        try:
            with get_db_session() as session:
                open_pos_list = session.scalars(select(Position).where(Position.is_open)).all()
                unrealized_pnl = sum(float(p.unrealized_pnl) for p in open_pos_list)
                pos_realized_pnl = sum(float(p.realized_pnl) for p in open_pos_list)
                now_ist = datetime.now(zoneinfo.ZoneInfo("Asia/Kolkata"))
                today_start = now_ist.replace(hour=0, minute=0, second=0, microsecond=0)
                today_trades = session.scalars(select(Trade).where(Trade.exit_ts >= today_start)).all()
                trades_pnl = sum(float(t.net_pnl) for t in today_trades)
                total_realized = pos_realized_pnl + trades_pnl
                daily_pnl = total_realized + unrealized_pnl

                base_equity = float(settings.START_CAPITAL_INR)
                current_equity = max(0.0, base_equity + daily_pnl)

                open_margin = sum(
                    float(p.margin_used) if (p.margin_used and p.margin_used > 0)
                    else (float(p.qty) * float(p.avg_entry_price) / max(1.0, float(p.leverage)))
                    for p in open_pos_list
                )
                cash = max(0.0, current_equity - open_margin)

                snap = EquitySnapshot(
                    equity=round(current_equity, 2),
                    cash=round(cash, 2),
                    unrealized_pnl=round(unrealized_pnl, 2),
                    realized_pnl=round(total_realized, 2),
                    daily_pnl=round(daily_pnl, 2),
                    is_frozen=False,
                )
                session.add(snap)
                session.commit()
                return snap
        except Exception as exc:
            logger.debug("Could not record EquitySnapshot: %s", exc)
            return None

    def _get_current_equity(self) -> float:
        """Fetch latest equity snapshot from DB or fall back to START_CAPITAL_INR."""
        try:
            with get_db_session() as session:
                snap = session.scalars(
                    select(EquitySnapshot).order_by(EquitySnapshot.ts.desc()).limit(1)
                ).first()
                if snap and snap.equity and snap.equity > 0:
                    return float(snap.equity)
        except Exception as exc:
            logger.debug("Could not read EquitySnapshot from DB: %s", exc)
        return float(settings.START_CAPITAL_INR)

    def _record_viability_observation(
        self,
        obs_date: date,
        symbol: str,
        exchange: str,
        timeframe: str,
        atr_pct: float,
        branch: str,
        stop_pct: float,
        qty: int,
        notional: float,
        fees: float,
        fee_R: float,
        reject_reason: str,
    ) -> None:
        """Upsert a gate-rejected observation into viability_observations table."""
        try:
            with get_db_session() as session:
                session.execute(
                    text("""
                        INSERT INTO viability_observations
                            (date, symbol, exchange, timeframe, atr_pct, branch,
                             stop_pct, qty, notional, fees, "fee_R", reject_reason,
                             last_seen, eval_count, created_at)
                        VALUES
                            (:obs_date, :symbol, :exchange, :timeframe, :atr_pct, :branch,
                             :stop_pct, :qty, :notional, :fees, :fee_R, :reject_reason,
                             now(), 1, now())
                        ON CONFLICT (date, symbol, timeframe)
                        DO UPDATE SET
                            "fee_R" = LEAST(EXCLUDED."fee_R", viability_observations."fee_R"),
                            last_seen = EXCLUDED.last_seen,
                            eval_count = viability_observations.eval_count + 1
                    """),
                    {
                        "obs_date": obs_date,
                        "symbol": symbol,
                        "exchange": exchange,
                        "timeframe": timeframe,
                        "atr_pct": float(atr_pct),
                        "branch": str(branch),
                        "stop_pct": float(stop_pct),
                        "qty": int(qty),
                        "notional": float(notional),
                        "fees": float(fees),
                        "fee_R": float(fee_R),
                        "reject_reason": str(reject_reason),
                    },
                )
        except Exception as db_err:
            logger.warning("Could not persist viability observation for %s: %s", symbol, db_err)

    def _purge_contaminated_crypto_candles(self) -> None:
        """Step 0c: One-time purge of contaminated crypto candle Redis keys at startup.

        Crypto candles written by the old client_coindcx.py (which used np.random.seed(42)
        and a single non-BTC baseline price of 3400.0) caused identical candles for every
        non-BTC pair. This method deletes those keys so the first real fetch gets clean data.
        A startup log line records the purge count so it is auditable in the container logs.
        """
        crypto_syms = [
            inst["symbol"]
            for inst in DEFAULT_ACTIVE_INSTRUMENTS
            if inst.get("segment") == "CRYPTO"
        ]
        purged = 0
        try:
            for sym in crypto_syms:
                for tf in ("5m", "15m", "1m"):
                    res = self.r.delete(f"candles:{tf}:{sym}")
                    if isinstance(res, int):
                        purged += res
            if purged > 0:
                logger.info(
                    "Step0c: purged %d contaminated crypto candle keys from Redis "
                    "(cause: np.random.seed(42) + fixed non-BTC baseline in old client_coindcx.py).",
                    purged,
                )
            else:
                logger.debug("Step0c: no crypto candle keys found to purge (already clean or first run).")
        except Exception as exc:
            logger.warning("Step0c: could not purge crypto candle keys: %s", exc)

    def seed_instruments(self) -> None:
        """Ensure default trading universe exists in database."""
        try:
            with get_db_session() as session:
                for item in DEFAULT_ACTIVE_INSTRUMENTS:
                    stmt = select(Instrument).where(Instrument.symbol == item["symbol"])
                    existing = session.scalars(stmt).first()
                    if not existing:
                        session.add(
                            Instrument(
                                symbol=item["symbol"],
                                exchange=item["exchange"],
                                segment=item["segment"],
                                sector=item["sector"],
                                lot_size=1,
                                tick_size=0.05,
                                is_active=True,
                            )
                        )
        except Exception as exc:
            logger.warning("Could not seed instruments: %s", exc)

    def fetch_live_news(self) -> list[NewsItem]:
        """Fetch real-time news headlines from allow-listed financial sources."""
        all_news: list[NewsItem] = []
        for feed_url in ALLOWLISTED_NEWS_FEEDS:
            try:
                logger.info("Fetching financial news from allow-listed source: %s", feed_url)
                items = self.fetcher.fetch_rss_headlines(feed_url, max_items=5)
                all_news.extend(items)
                logger.info("Successfully fetched %d articles from %s", len(items), feed_url)
            except Exception as exc:
                logger.warning("Could not fetch RSS from %s: %s", feed_url, exc)

        if not all_news:
            logger.info("External news sources unreachable or offline; using baseline market context.")
            all_news.append(
                NewsItem(
                    title="Indian Markets: Tech and Banking sectors consolidate near key resistance levels",
                    url="https://economictimes.indiatimes.com/markets",
                    source="economictimes.indiatimes.com",
                    summary="Nifty 50 and Bank Nifty trade sideways as quarterly earnings season approaches.",
                )
            )
        return all_news

    def generate_candles_if_needed(self, symbol: str, base_price: float, count: int = 55) -> list[dict[str, float]]:
        """Ensure minimum required candles exist for technical indicator calculations with realistic volatility (DEV ONLY)."""
        if settings.MACROS_ENV != "dev":
            raise RuntimeError(
                f"Synthetic market data is strictly forbidden when MACROS_ENV != 'dev' (current: {settings.MACROS_ENV})"
            )
        candles: list[dict[str, float]] = []
        curr_price = base_price
        now = datetime.now(UTC)

        sym = symbol.upper()
        if "USDT" in sym or "BTC" in sym or "ETH" in sym or "SOL" in sym:
            vol_factor = 0.024  # High volatility crypto
        elif any(k in sym for k in ("HDFCBANK", "TCS", "INFY", "HINDUNILVR", "ITC", "LT", "SUNPHARMA")):
            vol_factor = 0.005  # Low volatility defensive bluechips (~0.5% per day)
        elif any(k in sym for k in ("OLAELEC", "IDEA", "IREDA", "IRFC", "ZOMATO")):
            vol_factor = 0.018  # High beta / momentum movers
        else:
            vol_factor = 0.011  # Standard equity volatility (~1.1%)

        drift = (random.random() - 0.48) * 0.001

        for i in range(count):
            t = now - timedelta(minutes=(count - i) * 5)
            # Volatility scaled to asset class
            variation = (random.random() - 0.49 + drift) * vol_factor * curr_price
            open_p = round(curr_price, 2)
            close_p = round(curr_price + variation, 2)
            high_p = round(max(open_p, close_p) + abs(variation) * random.uniform(0.2, 0.6), 2)
            low_p = round(min(open_p, close_p) - abs(variation) * random.uniform(0.2, 0.6), 2)

            # Realistic volume with occasional volume surge for breakout testing
            base_vol = random.uniform(8000, 25000)
            vol_mult = 2.4 if (i >= count - 3 and random.random() < 0.35) else 1.0
            volume = round(base_vol * vol_mult, 0)

            candles.append({
                "ts": t.timestamp(),
                "open": open_p,
                "high": high_p,
                "low": low_p,
                "close": close_p,
                "volume": volume,
                "source": "synthetic",
            })
            curr_price = close_p

        return candles

    def refresh_strategies_from_db(self) -> None:
        """B3: Ingest latest learned parameters from DB each cycle, honouring strategy enable flags."""
        try:
            from core.strategies.runner import (
                _BUILTIN_STRATEGIES,
                _STRATEGY_ENABLE_FLAGS,
                _instantiate_strategy,
            )
            updated = []
            for name, cls in _BUILTIN_STRATEGIES.items():
                flag_name = _STRATEGY_ENABLE_FLAGS.get(name)
                if flag_name and not getattr(settings, flag_name, True):
                    continue
                updated.append(_instantiate_strategy(name, cls, equity=settings.START_CAPITAL_INR))
            self.strategies = updated
            logger.info("Refreshed %d strategies with live learned parameters from DB", len(self.strategies))
        except Exception as exc:
            logger.warning("Could not refresh strategy parameters from DB: %s (keeping current instances)", exc)

    @staticmethod
    def _filter_valid_warmup_candles(
        candles: list[CandleData],
        today_ist_date: Any,
        session_checker: Any = None,
    ) -> list[CandleData]:
        """
        Exclude prior sessions from warmup that are holidays or special/short sessions
        (e.g., Muhurat trading). Prefers Upstox market/timings API via session_checker(date);
        falls back to bar-count heuristic (09:15 IST open and >= 375 1m bars) when offline.
        Today's candles are always preserved.
        """
        if not candles:
            return []
        from collections import defaultdict
        by_date: dict[Any, list[CandleData]] = defaultdict(list)
        for c in candles:
            c_dt = c.ts.astimezone(IST) if c.ts.tzinfo else c.ts.replace(tzinfo=timezone.utc).astimezone(IST)
            by_date[c_dt.date()].append(c)

        valid: list[CandleData] = []
        for d, day_bars in sorted(by_date.items()):
            if d == today_ist_date:
                valid.extend(day_bars)
            else:
                verdict = session_checker(d) if callable(session_checker) else None
                if verdict is True:
                    valid.extend(day_bars)
                    continue
                if verdict is False:
                    logger.debug("Warmup: excluded holiday/special session %s via Upstox market timings API", d)
                    continue
                first_bar_ist = day_bars[0].ts.astimezone(IST) if day_bars[0].ts.tzinfo else day_bars[0].ts.replace(tzinfo=timezone.utc).astimezone(IST)
                # Fallback heuristic: must open at 09:15 IST and have >= 375 1m bars
                if first_bar_ist.hour == 9 and first_bar_ist.minute == 15 and len(day_bars) >= 375:
                    valid.extend(day_bars)
                else:
                    logger.debug(
                        "Warmup: excluded special/short session %s (%d bars, opens %02d:%02d IST)",
                        d, len(day_bars), first_bar_ist.hour, first_bar_ist.minute,
                    )
        return sorted(valid, key=lambda c: c.ts)

    @staticmethod
    def _get_trading_days_lookback(
        n_sessions: int = 5,
        ref_dt: datetime | None = None,
        session_checker: Any = None,
    ) -> datetime:
        """Return UTC datetime for 09:15 IST n_sessions regular trading sessions ago (skipping weekends/holidays)."""
        ref = (ref_dt or datetime.now(timezone.utc)).astimezone(IST)
        curr = ref.date()
        sessions = 0
        guard = 0
        while sessions < n_sessions and guard < 60:
            guard += 1
            curr -= timedelta(days=1)
            verdict = session_checker(curr) if callable(session_checker) else None
            if verdict is True:
                sessions += 1
            elif verdict is False:
                continue
            elif curr.weekday() < 5:  # Fallback: Monday to Friday
                sessions += 1
        return datetime(curr.year, curr.month, curr.day, 9, 15, 0, tzinfo=IST).astimezone(timezone.utc)

    def _get_daily_bars(self, symbol: str) -> tuple[list[float], list[float], list[float]]:
        """Fetch or return cached daily OHLC bars for daily ATR calculation."""
        today_ist = datetime.now(timezone.utc).astimezone(IST).date()
        if not hasattr(self, "_daily_bars_cache"):
            self._daily_bars_cache = {}
        if (today_ist, symbol) in self._daily_bars_cache:
            return self._daily_bars_cache[(today_ist, symbol)]

        try:
            now_utc = datetime.now(timezone.utc)
            from_utc = now_utc - timedelta(days=45)  # ~30 trading sessions
            daily_candles = self.upstox_client.fetch_historical_candles(
                instrument_key=None,
                symbol=symbol,
                from_date=from_utc,
                to_date=now_utc,
                interval="day",
            )
            if daily_candles and len(daily_candles) >= 15:
                d_h = [c.high for c in daily_candles]
                d_l = [c.low for c in daily_candles]
                d_c = [c.close for c in daily_candles]
                self._daily_bars_cache[(today_ist, symbol)] = (d_h, d_l, d_c)
                return d_h, d_l, d_c
        except Exception as d_err:
            logger.debug("Failed fetching daily bars for %s: %s", symbol, d_err)
        return [], [], []

    @staticmethod
    def _is_market_open() -> bool:
        """
        Returns True only during NSE intraday trading hours on weekdays.
        NSE sessions: Mon–Fri, 09:15–15:30 IST.
        We add a 2-minute buffer at open (09:13) to allow pre-open data to settle,
        and a 5-minute buffer after close (15:35) to catch the last completed bars.
        """
        now_ist = datetime.now(IST)
        # weekday(): 0=Mon … 4=Fri, 5=Sat, 6=Sun
        if now_ist.weekday() >= 5:
            return False
        market_open  = now_ist.replace(hour=9,  minute=13, second=0, microsecond=0)
        market_close = now_ist.replace(hour=15, minute=35, second=0, microsecond=0)
        return market_open <= now_ist <= market_close

    def run_cycle(self) -> dict[str, Any]:
        """Execute one complete 5-minute decision, screening, and research cycle."""
        cycle_id = f"cycle_{int(time.time())}"
        cycle_start = time.time()

        # ── Market-hours guard ────────────────────────────────────────────────
        # Skip the full 40-symbol Upstox scan outside NSE hours (weekends,
        # public holidays, pre-open, post-close) to avoid burning API quota.
        if settings.MACROS_ENV != "dev" and not self._is_market_open():
            now_ist = datetime.now(IST)
            logger.info(
                "⏸ Market closed — skipping scan cycle %s [%s IST, weekday=%d]",
                cycle_id, now_ist.strftime("%H:%M"), now_ist.weekday(),
            )
            return {
                "cycle_id": cycle_id,
                "status": "MARKET_CLOSED",
                "reason": "Outside NSE trading hours (Mon–Fri 09:13–15:35 IST)",
                "proposals_generated": 0,
                "proposals_enriched": 0,
                "proposals_selected": 0,
                "orders_approved": 0,
                "duration_sec": round(time.time() - cycle_start, 3),
            }
        # ── Entry cutoff guard (Step 0.h) ────────────────────────────────────
        # Skip scanning candidates if past intraday entry cutoff (15:00 IST)
        now_ist = datetime.now(IST)
        cutoff_str = getattr(settings, "ENTRY_CUTOFF_IST", "15:00")
        try:
            ch, cm = [int(x) for x in cutoff_str.split(":")]
            cutoff_time = dt_time(ch, cm)
        except Exception:
            cutoff_time = dt_time(15, 0)
        if now_ist.time() >= cutoff_time:
            logger.info(
                "⏸ Past intraday entry cutoff %s IST [%s IST] — skipping symbol scan loop for cycle %s",
                cutoff_str,
                now_ist.strftime("%H:%M"),
                cycle_id,
            )
            return {
                "cycle_id": cycle_id,
                "status": "PAST_ENTRY_CUTOFF",
                "reason": f"Past intraday entry cutoff {cutoff_str} IST",
                "proposals_generated": 0,
                "proposals_enriched": 0,
                "proposals_selected": 0,
                "orders_approved": 0,
                "duration_sec": round(time.time() - cycle_start, 3),
            }
        # ─────────────────────────────────────────────────────────────────────

        logger.info("══════════════════════════════════════════════════════════════════════")
        logger.info("▶ STARTING AUTONOMOUS DECISION CYCLE: %s", cycle_id)
        logger.info("══════════════════════════════════════════════════════════════════════")

        # ── Redis pre-flight check (ping + freeze/kill-switch read before scanning) ──
        try:
            if self.r is None:
                raise ConnectionError("Redis client is None")
            self.r.ping()
            _ = self.r.get(DATA_FEED_FREEZE_KEY)
            _ = self.r.get(LOSS_LIMIT_FREEZE_KEY)
            _ = self.r.get(GLOBAL_FREEZE_KEY)
            _ = self.r.get("macros:kill_switch")
            _ = self.r.get("macros:freeze:ip_mismatch")
            self.redis_failure_count = 0
        except Exception as redis_exc:
            self.redis_failure_count = getattr(self, "redis_failure_count", 0) + 1
            logger.error(
                "🚨 Redis pre-flight failed at start of cycle %s (redis_failure_count=%d): %s — aborting cycle fast",
                cycle_id,
                self.redis_failure_count,
                redis_exc,
            )
            try:
                self.alerter.send_alert(
                    title="🚨 Core Cycle Aborted — Redis Pre-flight Failed",
                    description=(
                        f"Cycle {cycle_id} aborted before symbol scan due to Redis error "
                        f"(consecutive failures={self.redis_failure_count}): {redis_exc}"
                    ),
                    color=0xE74C3C,
                )
            except Exception as alert_exc:
                logger.debug("Failed sending Redis pre-flight alert: %s", alert_exc)
            return {
                "cycle_id": cycle_id,
                "status": "FAILED",
                "reason": f"Redis pre-flight failed: {redis_exc}",
                "proposals_generated": 0,
                "proposals_enriched": 0,
                "proposals_selected": 0,
                "orders_approved": 0,
                "duration_sec": round(time.time() - cycle_start, 3),
            }

        # B3: Ingest latest learned parameters
        self.refresh_strategies_from_db()

        self.seed_instruments()

        # Step 1: Fetch live news from allowlisted financial sites
        live_news = self.fetch_live_news()
        logger.info("Active research corpus: %d live headlines available for LLM analysis.", len(live_news))

        # Step 2: Screen universe and generate technical indicator snapshots
        snap = self._record_equity_snapshot()
        if snap and snap.equity:
            current_equity = float(snap.equity)
        else:
            current_equity = self._get_current_equity()
        if hasattr(self, "allocator") and self.allocator:
            self.allocator.config.equity = current_equity
        for strat in self.strategies:
            if hasattr(strat, "equity"):
                strat.equity = current_equity
        raw_proposals: list[Proposal] = []
        scanned_count = 0
        feed_failures = 0
        snapshot_failures = 0
        first_failed_sym: str | None = None
        # Kronos per-symbol signals accumulated during this cycle; applied after LLM enrichment
        kronos_signals: dict[str, dict | None] = {}

        # Item 7: Kronos per-cycle status log
        kron_breaker = "OPEN" if self.kronos_client.is_circuit_open() else "CLOSED"
        kron_infl = getattr(settings, "KRONOS_SCORE_INFLUENCE_CAP", 0.15) if (self.kronos_client.is_enabled and not self.kronos_client.is_circuit_open()) else 0.0
        logger.info(
            "🧠 Kronos Cycle Status: status=%s, service_url=%s, breaker=%s, influence=%.2f",
            "ENABLED" if self.kronos_client.is_enabled else "DISABLED",
            self.kronos_client.service_url,
            kron_breaker,
            kron_infl,
        )

        # Item 3: Fee-gate cycle stats tracked separately from strategy stats
        fee_gate_stats: dict[str, Any] = {
            "evaluated": 0,
            "passed": 0,
            "rejected": 0,
            "rejections": {},
        }

        # Step 0.g: Full 54-symbol universe scanned without arbitrary truncation
        universe_candidates = build_universe(DEFAULT_ACTIVE_INSTRUMENTS)

        # Phase 3 Item 1: Per-cycle per-strategy counters
        strategy_stats: dict[str, dict[str, Any]] = {
            strat.name: {
                "evaluated": 0,
                "proposals": 0,
                "errors": 0,
                "rejections": {},
            }
            for strat in self.strategies
        }

        for inst in universe_candidates:
            # Skip disabled segments according to configuration flags
            if inst.get("segment") == "CRYPTO" and not getattr(settings, "CRYPTO_ENABLED", False):
                continue
            if inst.get("segment") == "EQUITY" and not getattr(settings, "INTRADAY_ENABLED", True):
                continue

            sym = inst["symbol"]
            sector = inst["sector"]
            base_p = inst["price"]
            is_crypto = inst.get("segment") == "CRYPTO" or inst.get("exchange") == "COINDCX" or "USDT" in sym

            # USD/INR conversion guard: refuse crypto symbols until a conversion rate is configured.
            # CRYPTO_ENABLED is forced False in the effective config until this is resolved (Step 0e).
            if is_crypto and not getattr(settings, "USDINR_RATE", None):
                logger.warning(
                    "Crypto symbol %s skipped: no USDINR_RATE configured. "
                    "Set CRYPTO_ENABLED=false and USDINR_RATE in .env to enable crypto screening.",
                    sym,
                )
                continue

            scanned_count += 1

            # Initialise per-symbol intraday feature variables to safe defaults.
            # These are set properly in the equity branch; crypto and dev branches
            # may not reach that code, so guard against UnboundLocalError.
            today_highs = today_lows = today_closes = today_volumes = today_opens = None
            prior_close: float | None = None
            session_opens_at_0915: bool = False
            daily_h: list | None = None
            daily_l: list | None = None
            daily_c: list | None = None
            tf: str = getattr(settings, "TIMEFRAME_DEFAULT", "5m")
            candle_series: list = []
            prop_source: str = "unknown"

            if settings.MACROS_ENV == "dev":
                candle_series = self.generate_candles_if_needed(sym, base_p)
                prop_source = "coindcx_dev_sim" if is_crypto else "synthetic"
            elif is_crypto:
                # Crypto market data fetching via CoinDCX
                from core.data.client_coindcx import CoinDCXFeedError
                tf = "5m"
                base_coin = sym[:-4] if sym.endswith("USDT") else sym
                pair = f"B-{base_coin}_USDT"
                try:
                    resampled = self.coindcx_client.fetch_candles(pair=pair, symbol=sym, limit=100)
                except CoinDCXFeedError as cdf_err:
                    feed_failures += 1
                    if first_failed_sym is None:
                        first_failed_sym = sym
                    _today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
                    _feed_err_key = f"macros:logged:feed_err:{sym}:{_today}"
                    try:
                        if self.r.set(_feed_err_key, "1", ex=86400, nx=True):
                            logger.error(
                                "coindcx_feed_error sym=%s reason=%s", sym, cdf_err.reason
                            )
                    except Exception:
                        logger.error("coindcx_feed_error sym=%s reason=%s", sym, cdf_err.reason)
                    continue
                prop_source = "coindcx"
                if not resampled or len(resampled) < 51:
                    feed_failures += 1
                    if first_failed_sym is None:
                        first_failed_sym = sym
                    logger.warning(
                        "CoinDCX candle feed insufficient for %s (%d bars) — skipping symbol",
                        sym, len(resampled) if resampled else 0,
                    )
                    continue

                # Publish completed candles to Redis candles:{tf}:{sym} and candles:5m:{sym}
                try:
                    c_dicts = [
                        {
                            "ts": c.ts.timestamp(),
                            "open": c.open,
                            "high": c.high,
                            "low": c.low,
                            "close": c.close,
                            "volume": c.volume,
                            "interval": tf,
                            "source": prop_source,
                        }
                        for c in resampled
                    ]
                    self.r.set(f"candles:{tf}:{sym}", json.dumps(c_dicts[-100:]), ex=7200)
                    self.r.set(f"candles:5m:{sym}", json.dumps(c_dicts[-100:]), ex=7200)
                    self.r.set(f"market:price:{sym}", str(resampled[-1].close), ex=7200)
                except Exception as r_pub_err:
                    logger.debug("Failed publishing crypto candles to Redis: %s", r_pub_err)

                candle_series = [
                    {
                        "ts": c.ts.timestamp(),
                        "open": c.open,
                        "high": c.high,
                        "low": c.low,
                        "close": c.close,
                        "volume": c.volume,
                    }
                    for c in resampled
                ]
            else:
                # Real equity market data fetching via Upstox
                prop_source = "upstox_live"
                raw_candles = self.upstox_client.fetch_intraday_candles(symbol=sym)

                # C2: Determine target timeframe
                tf = getattr(settings, "TIMEFRAME_DEFAULT", "5m")
                if getattr(settings, "TIMEFRAME_MODE", "fixed_5m") == "fixed_15m":
                    tf = "15m"

                # Early-session guard: if intraday alone gives <51 resampled bars,
                # supplement with up to 5 trading sessions of historical 1m candles so that
                # compute_snapshot() has enough data for EMA-50 warm-up.
                resampled_check = resample_1m_to_timeframe(
                    raw_candles, timeframe=tf, exclude_in_progress=True
                )
                if len(resampled_check) < 51:
                    now_hist = datetime.now(timezone.utc)
                    session_checker = getattr(self.upstox_client, "is_regular_nse_session", None)
                    from_date_hist = self._get_trading_days_lookback(
                        n_sessions=5, ref_dt=now_hist, session_checker=session_checker
                    )
                    hist_candles = self.upstox_client.fetch_historical_candles(
                        instrument_key=None,
                        symbol=sym,
                        from_date=from_date_hist,
                        to_date=now_hist,
                        interval="1minute",
                    )
                    # Merge by timestamp dedup; intraday candles take priority (more recent)
                    by_ts: dict = {c.ts: c for c in hist_candles}
                    for c in raw_candles:
                        by_ts[c.ts] = c
                    raw_candles = sorted(by_ts.values(), key=lambda c: c.ts)

                    # Exclude holiday/special/short prior sessions via Upstox market timings API (fallback: bar count)
                    today_ist = datetime.now(timezone.utc).astimezone(IST).date()
                    raw_candles = self._filter_valid_warmup_candles(
                        raw_candles, today_ist, session_checker=session_checker
                    )
                    logger.debug(
                        "run_cycle: supplemented intraday with historical for %s — valid 1m bars after warmup filter: %d",
                        sym,
                        len(raw_candles),
                    )

                if not raw_candles:
                    feed_failures += 1
                    if first_failed_sym is None:
                        first_failed_sym = sym
                    meta = getattr(self.upstox_client, "get_last_fetch_meta", lambda _s: {})(sym)
                    logger.warning(
                        "Market data feed failed / empty for %s in %s mode (status=%s, attempt=%s, endpoint=%s, body=%r) — skipping symbol",
                        sym,
                        settings.MACROS_ENV,
                        meta.get("http_status"),
                        meta.get("attempt"),
                        meta.get("endpoint"),
                        meta.get("body_prefix", ""),
                    )
                    continue

                # Resample 1m → target timeframe (completed bars only)
                resampled = resample_1m_to_timeframe(raw_candles, timeframe=tf, exclude_in_progress=True)
                if not resampled:
                    feed_failures += 1
                    if first_failed_sym is None:
                        first_failed_sym = sym
                    continue

                # Guard: skip symbol if still insufficient bars after merge (don't crash cycle)
                if len(resampled) < 51:
                    feed_failures += 1
                    if first_failed_sym is None:
                        first_failed_sym = sym
                    logger.warning(
                        "run_cycle: insufficient bars for %s after merge (%d < 51) — skipping symbol",
                        sym,
                        len(resampled),
                    )
                    continue

                # Step 1: Persist raw 1-minute completed bars to Postgres (HWM-filtered, non-fatal)
                self._persist_completed_1m_candles(sym, raw_candles)

                # Publish real completed candles to Redis candles:{tf}:{sym} and candles:5m:{sym}
                try:
                    c_dicts = [
                        {
                            "ts": c.ts.timestamp(),
                            "open": c.open,
                            "high": c.high,
                            "low": c.low,
                            "close": c.close,
                            "volume": c.volume,
                            "interval": tf,
                            "source": "upstox_live",
                        }
                        for c in resampled
                    ]
                    self.r.set(f"candles:{tf}:{sym}", json.dumps(c_dicts[-100:]), ex=7200)
                    self.r.set(f"candles:5m:{sym}", json.dumps(c_dicts[-100:]), ex=7200)
                    self.r.set(f"market:price:{sym}", str(resampled[-1].close), ex=7200)
                except Exception as r_pub_err:
                    logger.debug("Failed publishing real candles to Redis: %s", r_pub_err)

                # Partition completed bars into today session vs prior warmup sessions
                today_ist_date = datetime.now(timezone.utc).astimezone(IST).date()
                today_bars = []
                prior_bars = []
                for c in resampled:
                    c_date = c.ts.astimezone(IST).date() if c.ts.tzinfo else c.ts.replace(tzinfo=timezone.utc).astimezone(IST).date()
                    if c_date == today_ist_date:
                        today_bars.append(c)
                    elif c_date < today_ist_date:
                        prior_bars.append(c)

                logger.debug(
                    "candle_bars: sym=%s today_bars=%d prior_bars=%d last_bar_ts=%s cycle_time=%s",
                    sym,
                    len(today_bars),
                    len(prior_bars),
                    resampled[-1].ts if resampled else None,
                    datetime.now(timezone.utc),
                )

                # Prior regular session close for accurate gap%
                prior_close = prior_bars[-1].close if prior_bars else None

                # Today session features (session-only VWAP, OR, day high/low, gap)
                today_highs = [c.high for c in today_bars] if today_bars else None
                today_lows = [c.low for c in today_bars] if today_bars else None
                today_closes = [c.close for c in today_bars] if today_bars else None
                today_volumes = [c.volume for c in today_bars] if today_bars else None
                today_opens = [c.open for c in today_bars] if today_bars else None

                # Opening range gate: verify session opens at 09:15 IST
                session_opens_at_0915 = False
                if today_bars:
                    first_ist = today_bars[0].ts.astimezone(IST) if today_bars[0].ts.tzinfo else today_bars[0].ts.replace(tzinfo=timezone.utc).astimezone(IST)
                    session_opens_at_0915 = (first_ist.hour == 9 and first_ist.minute == 15)

                # Daily bars for daily ATR% calculation
                daily_h, daily_l, daily_c = self._get_daily_bars(sym)

                candle_series = [
                    {
                        "ts": c.ts.timestamp(),
                        "open": c.open,
                        "high": c.high,
                        "low": c.low,
                        "close": c.close,
                        "volume": c.volume,
                    }
                    for c in resampled
                ]

            highs = [c["high"] for c in candle_series]
            lows = [c["low"] for c in candle_series]
            closes = [c["close"] for c in candle_series]
            volumes = [c["volume"] for c in candle_series]
            opens = [c["open"] for c in candle_series]

            # Kronos ML signal — fetched once per symbol, non-fatal
            # Result stored in kronos_signals[sym] and applied to EnrichedProposals after LLM enrichment.
            try:
                _kron = self.kronos_client.get_prediction(
                    symbol=sym,
                    cycle_id=cycle_id,
                    candles=candle_series,
                )
                kronos_signals[sym] = _kron
                if _kron:
                    logger.debug(
                        "kronos_signal sym=%s direction=%s confidence=%.3f fallback=%s",
                        sym,
                        _kron.get("direction"),
                        float(_kron.get("confidence", 0.0)),
                        _kron.get("is_fallback", False),
                    )
            except Exception as _k_err:
                logger.debug("Kronos signal fetch failed for %s: %s", sym, _k_err)
                kronos_signals[sym] = None

            # Wrap compute_snapshot in try/except so one symbol cannot crash a cycle
            try:
                snapshot = compute_snapshot(
                    sym,
                    highs,
                    lows,
                    closes,
                    volumes,
                    opens=opens,
                    today_highs=today_highs if not is_crypto else None,
                    today_lows=today_lows if not is_crypto else None,
                    today_closes=today_closes if not is_crypto else None,
                    today_volumes=today_volumes if not is_crypto else None,
                    today_opens=today_opens if not is_crypto else None,
                    prior_close=prior_close if not is_crypto else None,
                    daily_highs=daily_h if not is_crypto else None,
                    daily_lows=daily_l if not is_crypto else None,
                    daily_closes=daily_c if not is_crypto else None,
                    session_opens_at_0915=session_opens_at_0915 if not is_crypto else True,
                )
            except Exception as snap_err:
                snapshot_failures += 1
                if first_failed_sym is None:
                    first_failed_sym = sym
                logger.warning(
                    "compute_snapshot failed for %s: %s — skipping symbol",
                    sym,
                    snap_err,
                    exc_info=True,
                )
                continue

            regime = self.regime_classifier.classify([snapshot], symbol=sym)

            # C3: Fee-viability pre-screen gate (Remodeled risk-capped model)
            from core.analysis.screener import check_fee_viability
            product_type = "crypto" if is_crypto else "equity_intraday"
            viab_res = check_fee_viability(
                price=snapshot.last_close,
                atr=snapshot.atr_14,
                equity=current_equity,
                max_cost_r=getattr(settings, "MAX_COST_R", 0.25),
                fee_viability_k=getattr(settings, "FEE_VIABILITY_K", 1.0),
                product=product_type,
            )
            fee_gate_stats["evaluated"] += 1
            if not viab_res.viable:
                fee_gate_stats["rejected"] += 1
                rej_branch = viab_res.size_result.branch or "unviable"
                fee_gate_stats["rejections"][rej_branch] = fee_gate_stats["rejections"].get(rej_branch, 0) + 1

                _today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
                _rej_key = f"macros:logged:rejection:{sym}:{_today_str}"
                try:
                    if self.r.set(_rej_key, "1", ex=86400, nx=True):
                        logger.info(
                            "Fee-viability gate rejected %s: req SL %.3f%% > max %.3f%%, fee_R=%.3f, branch=%s",
                            sym, viab_res.required_sl_pct * 100, viab_res.max_allowed_sl_pct * 100,
                            viab_res.size_result.fee_R, viab_res.size_result.branch,
                        )
                except Exception:
                    logger.info("Fee-viability gate rejected %s: fee_R=%.3f", sym, viab_res.size_result.fee_R)

                # Persist gate rejection to viability_observations table (NOT predictions)
                self._record_viability_observation(
                    obs_date=datetime.now(timezone.utc).date(),
                    symbol=sym,
                    exchange=inst.get("exchange", "NSE"),
                    timeframe=tf,
                    atr_pct=round(snapshot.atr_14 / snapshot.last_close, 6),
                    branch=viab_res.size_result.branch,
                    stop_pct=round(viab_res.size_result.stop_pct, 6),
                    qty=viab_res.size_result.qty,
                    notional=viab_res.size_result.notional,
                    fees=viab_res.size_result.fees,
                    fee_R=viab_res.size_result.fee_R,
                    reject_reason="fee_viability_gate",
                )
                continue

            fee_gate_stats["passed"] += 1

            # Run strategies
            for strat in self.strategies:
                stats = strategy_stats.setdefault(
                    strat.name,
                    {"evaluated": 0, "proposals": 0, "errors": 0, "rejections": {}},
                )
                stats["evaluated"] += 1
                try:
                    if hasattr(strat, "set_volume_context") and len(volumes) >= 20:
                        recent_vol = volumes[-1]
                        avg_vol = sum(volumes[-20:]) / 20.0
                        strat.set_volume_context(recent_vol, avg_vol)
                    prop = strat.generate(sym, snapshot, regime)
                    if prop is not None:
                        stats["proposals"] += 1
                        prop.cycle_id = cycle_id
                        prop.sector = sector
                        prop.source = prop_source

                        # Apply price sanity guard
                        if closes:
                            try:
                                self.sanity_guard.check_sanity(sym, prop.entry_price, last_close=closes[-1])
                            except Exception as sanity_exc:
                                logger.warning("Price sanity guard rejected %s: %s", sym, sanity_exc)
                                continue

                        raw_proposals.append(prop)
                        logger.info("💡 Strategy '%s' generated %s proposal for %s (entry=₹%.2f, confidence=%.2f, source=%s)",
                                    strat.name, prop.side, sym, prop.entry_price, prop.confidence, prop.source)
                    else:
                        rej_reason = getattr(strat, "last_reject", None) or "no_signal"
                        stats["rejections"][rej_reason] = stats["rejections"].get(rej_reason, 0) + 1
                except Exception as strat_err:
                    stats["errors"] += 1
                    logger.warning("Strategy %s error on %s: %s", strat.name, sym, strat_err, exc_info=True)

        # Item 3: Log fee-gate cycle stats separately from strategy stats
        fee_rej_details = ", ".join(f"{k}:{v}" for k, v in fee_gate_stats["rejections"].items()) if fee_gate_stats["rejections"] else "none"
        logger.info(
            "📊 Fee-Gate Cycle Stats: evaluated=%d, passed=%d, rejected=%d, details={%s}",
            fee_gate_stats["evaluated"],
            fee_gate_stats["passed"],
            fee_gate_stats["rejected"],
            fee_rej_details,
        )

        # Phase 3 Item 1: Log one line per strategy per cycle
        for strat_name, s_data in strategy_stats.items():
            top_rejections = sorted(s_data["rejections"].items(), key=lambda x: x[1], reverse=True)[:3]
            rej_summary = ", ".join(f"{k}:{v}" for k, v in top_rejections) if top_rejections else "none"
            logger.info(
                "📊 Strategy Cycle Stats [%s]: evaluated=%d, proposals=%d, errors=%d, top_rejections={%s}",
                strat_name,
                s_data["evaluated"],
                s_data["proposals"],
                s_data["errors"],
                rej_summary,
            )

        # Step 5/6: Symbol health evaluation across scanned universe (data fetch or compute_snapshot)
        failed_symbol_count = feed_failures + snapshot_failures
        fail_ratio = (failed_symbol_count / scanned_count) if scanned_count > 0 else 0.0
        if scanned_count > 0 and fail_ratio > 0.50:
            first_fail = first_failed_sym or "UNIVERSE"
            freeze_reason = (
                f"Over 50% of symbols failed data fetch or compute_snapshot "
                f"({failed_symbol_count}/{scanned_count} = {fail_ratio*100:.1f}%) [first_fail={first_fail}]"
            )
            logger.error(
                "🚨 %s — marking cycle FAILED",
                freeze_reason,
            )
            try:
                if self.r:
                    self.r.incr("macros:health:core:consecutive_failures")
                    self.r.set("macros:freeze:data_feed", freeze_reason, ex=1800)
                    self.r.set("macros:data_feed:healthy_streak", "0")
            except Exception as r_err:
                logger.debug("Failed updating Redis failure counters: %s", r_err)
            try:
                self.alerter.send_alert(
                    title="🚨 Data Feed / Snapshot Failure — Trading Frozen",
                    description=(
                        f"Autonomous decision cycle FAILED: {failed_symbol_count}/{scanned_count} symbols "
                        f"failed data fetch or indicator snapshot in **{settings.MACROS_ENV}** mode.\n"
                        f"Trading entries are frozen."
                    ),
                    color=0xE74C3C,
                )
            except Exception as a_err:
                logger.debug("Failed dispatching failure alert: %s", a_err)

            return {
                "cycle_id": cycle_id,
                "status": "FAILED",
                "reason": freeze_reason,
                "proposals_generated": 0,
                "proposals_enriched": 0,
                "proposals_selected": 0,
                "orders_approved": 0,
                "duration_sec": round(time.time() - cycle_start, 3),
            }
        elif failed_symbol_count == 0 and scanned_count > 0:
            try:
                if self.r:
                    self.r.set("macros:health:core:consecutive_failures", "0")
                streak = int(self.r.incr("macros:data_feed:healthy_streak"))
                if streak >= getattr(settings, "DATA_FEED_HEALTHY_CYCLES_TO_CLEAR", 2):
                    if self.r.exists("macros:freeze:data_feed"):
                        self.r.delete("macros:freeze:data_feed")
                        self.r.set("macros:data_feed:healthy_streak", "0")
                        logger.info("✅ Market data feed auto-cleared after %d consecutive healthy cycles", streak)
                        try:
                            self.alerter.send_alert(
                                title="✅ Market Data Feed Recovered",
                                description=f"Market data feed resumed normal operations after {streak} healthy cycles. Freeze cleared.",
                                color=0x2ECC71,
                            )
                        except Exception:
                            pass
            except Exception as r_err:
                logger.debug("Failed updating healthy streak: %s", r_err)
        else:
            try:
                self.r.set("macros:data_feed:healthy_streak", "0")
            except Exception:
                pass

        # Check if entries are frozen (macros:freeze:data_feed, kill switches, ip mismatch)
        feed_freeze = self.r.get(DATA_FEED_FREEZE_KEY)
        kill_switch = (
            self.r.get(LOSS_LIMIT_FREEZE_KEY)
            or self.r.get("macros:kill_switch")
            or self.r.get("kill_switch")
            or self.r.get("macros:kill_switch:active")
            or self.r.get("kill_switch:active")
            or self.r.get("macros:paused")
            or self.r.get("paused")
            or self.r.get("freeze:kill_switch")
        )
        global_freeze = (
            self.r.get(GLOBAL_FREEZE_KEY)
            or self.r.get("freeze:global")
        )
        ip_freeze = self.r.get("macros:freeze:ip_mismatch")
        if ip_freeze:
            if getattr(settings, "MACROS_ENV", "paper") == "paper":
                freeze_str = ip_freeze.decode("utf-8") if isinstance(ip_freeze, bytes) else str(ip_freeze)
                logger.warning(
                    "WARNING: IP mismatch freeze present (%s), but running in paper mode — proceeding without blocking paper cycle.",
                    freeze_str,
                )
                ip_freeze = None

        if feed_freeze or kill_switch or global_freeze or ip_freeze:
            freeze_cause = feed_freeze or kill_switch or global_freeze or ip_freeze
            if isinstance(freeze_cause, bytes):
                freeze_cause = freeze_cause.decode("utf-8")
            logger.info("⏸ Trading entries frozen (%s); skipping order routing while maintaining feed health.", freeze_cause)
            return {
                "cycle_id": cycle_id,
                "status": "FROZEN",
                "reason": str(freeze_cause),
                "proposals_generated": len(raw_proposals),
                "proposals_enriched": 0,
                "proposals_selected": 0,
                "orders_approved": 0,
                "duration_sec": round(time.time() - cycle_start, 3),
            }

        logger.info("Raw proposals generated: %d candidates.", len(raw_proposals))

        # Persist raw proposals into proposals table
        try:
            with get_db_session() as session:
                for p in raw_proposals:
                    session.execute(
                        text("""
                            INSERT INTO proposals
                                (proposal_id, cycle_id, strategy, symbol, side,
                                 entry_price, sl, tp, requested_qty, risk_pct,
                                 confidence, reasoning, regime_label, sector, ts)
                            VALUES
                                (:pid, :cid, :strat, :sym, :side,
                                 :entry, :sl, :tp, :qty, :risk,
                                 :conf, :reason, :regime, :sector, now())
                            ON CONFLICT (proposal_id) DO NOTHING
                        """),
                        {
                            "pid": p.proposal_id,
                            "cid": cycle_id,
                            "strat": p.strategy,
                            "sym": p.symbol,
                            "side": p.side,
                            "entry": float(p.entry_price),
                            "sl": float(p.sl),
                            "tp": float(p.tp),
                            "qty": int(p.requested_qty),
                            "risk": float(p.risk_pct),
                            "conf": float(p.confidence),
                            "reason": json.dumps(p.reasoning),
                            "regime": p.regime_label,
                            "sector": p.sector,
                        },
                    )
        except Exception as p_err:
            logger.warning("Could not persist raw proposals: %s", p_err)

        # Pre-filter proposals through cost gate BEFORE LLM enrichment (P4)
        cost_passed_proposals = []
        for prop in raw_proposals:
            profile = "crypto" if (getattr(prop, "sector", "") == "CRYPTO" or "USDT" in prop.symbol) else "equity_intraday"
            try:
                gate_res = evaluate_cost_gate(
                    entry_price=float(prop.entry_price),
                    sl_price=float(prop.sl),
                    tp_price=float(prop.tp),
                    qty=int(prop.requested_qty),
                    product_profile=profile,
                )
                if not gate_res.passed:
                    logger.info(
                        "🛑 Pre-LLM cost gate vetoed %s: %s (cost_R=%.2f, max_cost_r=%.2f)",
                        prop.symbol,
                        gate_res.reject_reason,
                        gate_res.cost_R,
                        getattr(settings, "MAX_COST_R", 0.25),
                    )
                    continue
                cost_passed_proposals.append(prop)
            except Exception as cg_err:
                logger.warning("Cost gate check error for %s: %s", prop.symbol, cg_err)
                cost_passed_proposals.append(prop)

        # Step 3: Qualitative Research & Devil's Advocate via LLM Router (P6: shortlist <= 10, concurrent)
        # Sort post-gate candidates by baseline confidence descending and take top 10
        shortlisted_proposals = sorted(
            cost_passed_proposals, key=lambda p: float(p.confidence), reverse=True
        )[:10]

        enriched_list: list[EnrichedProposal] = []
        if shortlisted_proposals:
            logger.info(
                "Enriching %d shortlisted proposals concurrently (capped at 10)...",
                len(shortlisted_proposals),
            )

            def _enrich_single(p: Proposal) -> EnrichedProposal | None:
                try:
                    return self.enricher.enrich(p, news_items=live_news)
                except Exception as e_err:
                    logger.warning("Error enriching proposal %s: %s", p.symbol, e_err)
                    return None

            with ThreadPoolExecutor(max_workers=min(5, len(shortlisted_proposals))) as executor:
                futures = {executor.submit(_enrich_single, p): p for p in shortlisted_proposals}
                for f in as_completed(futures):
                    res = f.result()
                    if res is not None:
                        enriched_list.append(res)
                        logger.info(
                            "✅ Enriched %s: provider=%s, sentiment=%.2f, conf=%.2f -> %.2f",
                            res.proposal.symbol,
                            res.llm_provider,
                            res.sentiment_score,
                            res.proposal.confidence,
                            res.adjusted_confidence,
                        )

        # Step 4: Persist research enrichments to proposal_enrichments table
        if enriched_list:
            logger.info("Writing %d research enrichments to PostgreSQL database...", len(enriched_list))
            self.allocator.persist_enrichments(enriched_list)

        # Step 4b: Apply Kronos ML signal deltas (non-fatal; zero delta when disabled/unavailable)
        if enriched_list and getattr(settings, "KRONOS_ENABLED", False):
            from core.research.enricher import apply_kronos_signal
            kronos_enriched: list[EnrichedProposal] = []
            for ep in enriched_list:
                kron_res = kronos_signals.get(ep.proposal.symbol)
                ep_final = apply_kronos_signal(ep, kron_res)
                kronos_enriched.append(ep_final)
                if ep_final.kronos_delta != 0.0:
                    logger.info(
                        "🤖 Kronos adjusted %s: direction=%s kron_conf=%.3f "
                        "delta=%+.4f final_conf=%.4f (was %.4f after LLM)",
                        ep_final.proposal.symbol,
                        ep_final.kronos_direction,
                        ep_final.kronos_confidence,
                        ep_final.kronos_delta,
                        ep_final.adjusted_confidence,
                        ep.adjusted_confidence,
                    )
                else:
                    logger.info(
                        "🤖 Kronos influence on %s is 0.0000 (circuit_open=%s, signal=%s)",
                        ep_final.proposal.symbol,
                        self.kronos_client.is_circuit_open(),
                        "none" if kron_res is None else str(kron_res.get("direction")),
                    )
            enriched_list = kronos_enriched

        # Step 5: Allocator Selection & Risk Guard Vetting
        allocation = self.allocator.allocate_enriched(enriched_list)
        logger.info(
            "Allocator result: %d selected, %d rejected for cycle %s",
            len(allocation.selected),
            len(allocation.rejected),
            cycle_id,
        )

        # Persist allocator decisions with rejection reasons (P6)
        try:
            self.allocator.persist_decisions(allocation)
        except Exception as alloc_err:
            logger.warning("Could not persist allocator decisions: %s", alloc_err)

        # Process approved orders with Risk Guard and execute in Paper Broker
        approved_count = 0
        open_positions_notional: float = 0.0
        open_positions_used_margin: float = 0.0
        try:
            with get_db_session() as session:
                open_pos_list = session.scalars(
                    select(Position).where(Position.is_open)
                ).all()
                open_positions_count = len(open_pos_list)
                for pos in open_pos_list:
                    notional = float(pos.qty) * float(pos.avg_entry_price)
                    open_positions_notional += notional
                    # margin_used stored on record; fall back to notional/leverage
                    if pos.margin_used and pos.margin_used > 0:
                        open_positions_used_margin += float(pos.margin_used)
                    else:
                        open_positions_used_margin += notional / max(1.0, float(pos.leverage))
                current_equity = self._get_current_equity()
                available_cash = max(0.0, current_equity - open_positions_used_margin)
                current_daily_pnl = sum(float(p.unrealized_pnl) for p in open_pos_list)
        except Exception:
            open_positions_count = 0
            open_positions_notional = 0.0
            open_positions_used_margin = 0.0
            current_equity = self._get_current_equity()
            available_cash = settings.START_CAPITAL_INR
            current_daily_pnl = 0.0

        for prop in allocation.selected:
            try:
                segment = "CRYPTO" if (getattr(prop, "sector", "") == "CRYPTO" or "USDT" in prop.symbol) else "EQUITY"
                product = "CNC" if segment == "CRYPTO" else "MIS"
                leverage = 5.0 if product == "MIS" else 1.0

                # ── Tick-size alignment ────────────────────────────────────────
                # Synthetic candle prices may have sub-tick floating-point noise.
                # Snap all price levels to the nearest 0.05 tick before submitting
                # to risk-guard, which enforces exchange-level tick compliance.
                def _snap(p: float, tick: float = 0.05) -> float:
                    return round(round(p / tick) * tick, 2)

                entry_price = _snap(prop.entry_price)
                sl_price    = _snap(prop.sl)
                tp_price    = _snap(prop.tp)

                verdict, _approved_qty, _reason, signed_order = self.risk_guard.evaluate_proposal(
                    proposal={
                        "proposal_id": prop.proposal_id,
                        "symbol": prop.symbol,
                        "strategy": prop.strategy,
                        "side": prop.side,
                        "qty": prop.requested_qty,
                        "price": entry_price,
                        "sl": sl_price,
                        "tp": tp_price,
                        "product": product,
                        "segment": segment,
                        "leverage": leverage,
                    },
                    current_equity=current_equity,
                    current_daily_pnl=current_daily_pnl,
                    current_open_positions=open_positions_count,
                    available_cash=available_cash,
                    open_positions_notional=open_positions_notional,
                    open_positions_used_margin=open_positions_used_margin,
                )

                if verdict in ("APPROVED", "SHRUNK") and signed_order:
                    approved_count += 1
                    open_positions_count += 1
                    # Update in-cycle running totals so subsequent proposals see used margin
                    approved_notional = float(_approved_qty) * float(prop.entry_price)
                    open_positions_notional += approved_notional
                    open_positions_used_margin += approved_notional / max(1.0, leverage)
                    available_cash = max(0.0, current_equity - open_positions_used_margin)
                    logger.info(
                        "🛡️ Risk Guard %s %s qty=%s (HMAC signed)",
                        verdict, prop.symbol, _approved_qty,
                    )

                    # Execute paper trade (records Order, Fill, updates Position & AuditLog)
                    self.broker.execute_order(signed_order)
                else:
                    logger.info("🛡️ Risk Guard REJECTED %s: %s", prop.symbol, _reason)
            except Exception as rg_err:
                logger.warning(
                    "Risk guard vetting encountered an issue for %s: %s",
                    prop.symbol, rg_err,
                )

        cycle_duration = round(time.time() - cycle_start, 2)
        summary = {
            "cycle_id": cycle_id,
            "proposals_generated": len(raw_proposals),
            "proposals_enriched": len(enriched_list),
            "proposals_selected": len(allocation.selected),
            "orders_approved": approved_count,
            "duration_sec": cycle_duration,
        }
        logger.info("🏁 CYCLE COMPLETE in %.2fs: %s", cycle_duration, summary)
        return summary
