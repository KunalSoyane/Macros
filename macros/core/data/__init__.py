"""core/data package for data models, validation, clients, and collection."""

from core.data.db import create_all_tables, get_database_url, get_db_session, get_engine, get_sessionmaker
from core.data.models import AuditLog, Base, Candle, Instrument, SessionFinalized
from core.data.resampler import align_timestamp_to_interval, resample_1m_to_5m
from core.data.validator import CandleData, CandleValidationError, CandleValidator

try:
    from core.data.client_coindcx import CoinDCXDataClient
    from core.data.client_upstox import UpstoxDataClient
    from core.data.collector import DEFAULT_TEST_SYMBOLS, MarketDataCollector
except ImportError:
    pass

__all__ = [
    "AuditLog",
    "Base",
    "Candle",
    "CandleData",
    "CandleValidationError",
    "CandleValidator",
    "CoinDCXDataClient",
    "DEFAULT_TEST_SYMBOLS",
    "Instrument",
    "MarketDataCollector",
    "SessionFinalized",
    "UpstoxDataClient",
    "align_timestamp_to_interval",
    "create_all_tables",
    "get_database_url",
    "get_db_session",
    "get_engine",
    "get_sessionmaker",
    "resample_1m_to_5m",
]
