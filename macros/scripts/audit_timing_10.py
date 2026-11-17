import time
import requests
from datetime import datetime, timezone, timedelta
from config import settings
from core.data.client_upstox import UpstoxDataClient
from core.data.resampler import resample_1m_to_timeframe
from core.engine import TradingEngine

IST = timezone(timedelta(hours=5, minutes=30))
now_utc = datetime.now(timezone.utc)
now_ist = datetime.now(IST)

print("=== TIMING BREAKDOWN PROFILE ===")

# Stage 1: News fetch (once per cycle)
from core.research.fetcher import SafeFetcher
fetcher = SafeFetcher()
t0 = time.perf_counter()
articles = []
for feed_url in ["https://economictimes.indiatimes.com/markets/rssfeeds/1977021501.cms", "https://news.google.com/rss/search?q=NSE+stocks+India&hl=en-IN&gl=IN&ceid=IN:en"]:
    try:
        articles.extend(fetcher.fetch_rss_headlines(feed_url, max_items=5))
    except Exception:
        pass
t_news = time.perf_counter() - t0
print(f"Stage 1 [News Fetch (cycle-level)]:       {t_news*1000:.2f} ms ({len(articles)} articles)")

# Stage 2: Daily instrument master check / download
t0 = time.perf_counter()
# Check if instrument master is downloaded
url = "https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz"
try:
    resp = requests.head(url, timeout=3.0)
    t_master = time.perf_counter() - t0
    print(f"Stage 2 [Instrument Master (HTTP HEAD)]:  {t_master*1000:.2f} ms (status {resp.status_code})")
except Exception as e:
    t_master = time.perf_counter() - t0
    print(f"Stage 2 [Instrument Master (HTTP HEAD)]:  {t_master*1000:.2f} ms (err: {e})")

# Upstox Data Client
client = UpstoxDataClient()

# Stage 3: Intraday 1m candles fetch for 1 symbol (BEL)
t0 = time.perf_counter()
raw_1m = client.fetch_intraday_candles("BEL")
t_intra = time.perf_counter() - t0
print(f"Stage 3 [Intraday 1m Candles Fetch]:     {t_intra*1000:.2f} ms ({len(raw_1m)} bars)")

# Stage 4: Historical 1m supplement fetch (if < 51 bars or warmup needed)
t0 = time.perf_counter()
hist_1m = client.fetch_historical_candles("BEL", "1minute", from_date=now_ist.date() - timedelta(days=5), to_date=now_ist.date())
t_hist = time.perf_counter() - t0
print(f"Stage 4 [Historical 1m Candles Fetch]:   {t_hist*1000:.2f} ms ({len(hist_1m)} bars)")

# Stage 5: Resampling 1m to 5m
all_1m = (hist_1m or []) + (raw_1m or [])
valid = TradingEngine._filter_valid_warmup_candles(all_1m, now_ist.date())
t0 = time.perf_counter()
resampled = resample_1m_to_timeframe(valid, timeframe="5m", exclude_in_progress=True, now=now_utc)
t_resample = time.perf_counter() - t0
print(f"Stage 5 [Resample 1m to 5m]:              {t_resample*1000:.2f} ms ({len(resampled)} 5m bars)")

# Stage 6: Daily bars fetch for ATR
t0 = time.perf_counter()
daily_bars = client.fetch_historical_candles("BEL", "day", from_date=now_ist.date() - timedelta(days=35), to_date=now_ist.date())
t_daily = time.perf_counter() - t0
print(f"Stage 6 [Daily Bars (Day Interval)]:      {t_daily*1000:.2f} ms ({len(daily_bars)} bars)")

# Stage 7: Kronos HTTP call
t0 = time.perf_counter()
kronos_url = "http://kronos:8001/predict"
try:
    resp = requests.post(kronos_url, json={"symbol": "BEL", "features": [1.0]*10}, timeout=1.0)
    t_kronos = time.perf_counter() - t0
    print(f"Stage 7 [Kronos ML Signal HTTP]:         {t_kronos*1000:.2f} ms (status {resp.status_code})")
except Exception as e:
    t_kronos = time.perf_counter() - t0
    print(f"Stage 7 [Kronos ML Signal HTTP]:         {t_kronos*1000:.2f} ms (fallback/timeout: {type(e).__name__})")

# Total per-symbol time
per_symbol_total = t_intra + t_hist + t_resample + t_daily + t_kronos
print(f"--- Total Per-Symbol Latency:             {per_symbol_total*1000:.2f} ms ({per_symbol_total:.2f}s) ---")
