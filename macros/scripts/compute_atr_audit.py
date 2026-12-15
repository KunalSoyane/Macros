import os
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pandas as pd
import numpy as np
from datetime import datetime, timezone, timedelta
from sqlalchemy import text
from core.data.db import get_db_session
from core.analysis.indicators import compute_snapshot

IST = timezone(timedelta(hours=5, minutes=30))
target_dt = datetime(2026, 11, 9, 11, 0, 0, tzinfo=IST)

with get_db_session() as session:
    rows = session.execute(text('''
        SELECT i.symbol, c.ts, c.open, c.high, c.low, c.close, c.volume 
        FROM candles c
        JOIN instruments i ON c.instrument_id = i.id
        WHERE c.interval = '1m'
          AND c.ts::date = '2026-11-09'
          AND c.ts <= :target_dt
        ORDER BY i.symbol, c.ts ASC
    '''), {'target_dt': target_dt}).fetchall()

df = pd.DataFrame(rows, columns=['symbol', 'timestamp', 'open', 'high', 'low', 'close', 'volume'])
symbols = sorted(df['symbol'].unique())

print(f"Total unique symbols with candles up to 11:00 IST on 2026-11-09: {len(symbols)}")

results = []
for sym in symbols:
    sym_df = df[df['symbol'] == sym].copy()
    if len(sym_df) < 15:
        continue
    sym_df['timestamp'] = pd.to_datetime(sym_df['timestamp'])
    sym_df.set_index('timestamp', inplace=True)
    res_df = sym_df.resample('5min', label='right', closed='right').agg({
        'open': 'first',
        'high': 'max',
        'low': 'min',
        'close': 'last',
        'volume': 'sum'
    }).dropna()
    
    try:
        snap = compute_snapshot(
            symbol=sym,
            highs=res_df['high'].tolist(),
            lows=res_df['low'].tolist(),
            closes=res_df['close'].tolist(),
            volumes=res_df['volume'].tolist(),
            opens=res_df['open'].tolist(),
        )
        atr_14 = float(snap.atr_14)
        close = float(snap.last_close)
        atr_pct = (atr_14 / close) * 100.0 if close > 0 else 0.0
        results.append({
            'symbol': sym,
            'atr_14': round(atr_14, 6),
            'close': round(close, 2),
            'atr_pct': round(atr_pct, 4)
        })
    except Exception as e:
        # If fewer bars than MIN_BARS_REQUIRED, compute standard wilder ATR manually
        h = res_df['high'].values
        l = res_df['low'].values
        c = res_df['close'].values
        tr1 = h[1:] - l[1:]
        tr2 = np.abs(h[1:] - c[:-1])
        tr3 = np.abs(l[1:] - c[:-1])
        tr = np.maximum(tr1, np.maximum(tr2, tr3))
        atr_val = float(np.mean(tr[-14:])) if len(tr) >= 14 else float(np.mean(tr))
        close_val = float(c[-1])
        atr_pct = (atr_val / close_val) * 100.0 if close_val > 0 else 0.0
        results.append({
            'symbol': sym,
            'atr_14': round(atr_val, 6),
            'close': round(close_val, 2),
            'atr_pct': round(atr_pct, 4)
        })

res_df = pd.DataFrame(results)
print(res_df.to_string())

min_val = res_df['atr_pct'].min()
med_val = res_df['atr_pct'].median()
max_val = res_df['atr_pct'].max()
std_val = res_df['atr_pct'].std()

print("\n=== SUMMARY STATS (atr_pct) ===")
print(f"Min:    {min_val:.4f}%")
print(f"Median: {med_val:.4f}%")
print(f"Max:    {max_val:.4f}%")
print(f"Std:    {std_val:.4f}%")

# Query sample proposals for 5 sample symbols at 11:00 IST or for that session
print("\n=== PROPOSALS FOR 5 SAMPLE SYMBOLS (2026-11-09) ===")
sample_symbols = ['BEL', 'HAL', 'TCS', 'AXISBANK', 'RELIANCE']
with get_db_session() as session:
    props = session.execute(text('''
        SELECT proposal_id, symbol, strategy, side, entry_price, sl, tp, requested_qty, confidence, regime_label, ts
        FROM proposals
        WHERE symbol IN ('BEL', 'HAL', 'TCS', 'AXISBANK', 'RELIANCE')
          AND ts::date = '2026-11-09'
        ORDER BY ts ASC, symbol ASC
    ''')).fetchall()
    
    if props:
        prop_df = pd.DataFrame(props, columns=['proposal_id', 'symbol', 'strategy', 'side', 'entry_price', 'sl', 'tp', 'qty', 'conf', 'regime', 'ts'])
        print(prop_df.to_string())
    else:
        print("No proposals persisted in DB for 2026-11-09; checking viability observations:")
        viabs = session.execute(text('''
            SELECT obs_date, symbol, atr_pct, stop_pct, qty, notional, fees, fee_R, reject_reason
            FROM viability_observations
            WHERE symbol IN ('BEL', 'HAL', 'TCS', 'AXISBANK', 'RELIANCE')
              AND obs_date = '2026-11-09'
            ORDER BY symbol ASC
        ''')).fetchall()
        if viabs:
            v_df = pd.DataFrame(viabs, columns=['date', 'symbol', 'atr_pct', 'stop_pct', 'qty', 'notional', 'fees', 'fee_R', 'reason'])
            print(v_df.to_string())
        else:
            print("No viability observations found.")
