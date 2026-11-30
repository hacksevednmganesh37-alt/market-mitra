"""Alpha Vantage historical daily data. Never expose credentials to clients."""
import json
import math
import os
import threading
import time
from datetime import date, timedelta
from urllib.parse import urlencode
from urllib.request import urlopen

# Explicitly supported US symbols; NSE mapping and rights are not verified.
SYMBOLS = ("IBM", "AAPL", "MSFT", "NVDA", "AMZN", "GOOGL")
_lock = threading.Lock()
_cache = {}
_attempts = {}
TTL = 86400


def parse_daily(payload, today=None):
    """Return educational history at least 30 calendar days old."""
    cutoff = (today or date.today()) - timedelta(days=30)
    rows = []
    for day, values in payload.get("Time Series (Daily)", {}).items():
        try:
            d = date.fromisoformat(day)
            close = float(values["4. close"])
            if d <= cutoff and math.isfinite(close) and close > 0:
                rows.append({"date": day, "close": close})
        except (ValueError, TypeError, KeyError):
            continue
    rows.sort(key=lambda r: r["date"])
    if not rows:
        raise ValueError("No usable historical data returned by provider")
    return rows[-60:]


def daily(symbol):
    if symbol not in SYMBOLS:
        raise ValueError("Unsupported symbol")
    # Public redistribution requires explicit permission from provider.
    if os.getenv("MITRA_HISTORICAL_DISPLAY_ALLOWED") != "1":
        raise PermissionError("Historical display is disabled pending data permission")
    key = os.getenv("ALPHA_VANTAGE_API_KEY")
    if not key:
        raise RuntimeError("Market data key not configured")
    with _lock:
        now = time.monotonic()
        cached = _cache.get(symbol)
        if cached and now - cached[0] < TTL:
            return cached[1]
        if now - _attempts.get(symbol, -1e9) < 300:
            if cached:
                return {**cached[1], "stale": True}
            raise RuntimeError("Provider retry cooldown")
        _attempts[symbol] = now
        try:
            query = urlencode({"function": "TIME_SERIES_DAILY", "symbol": symbol, "outputsize": "compact", "apikey": key})
            with urlopen("https://www.alphavantage.co/query?" + query, timeout=12) as response:
                payload = json.load(response)
            rows = parse_daily(payload)
            result = {"symbol": symbol, "currency": "USD", "source": "Alpha Vantage", "delay_days_min": 30,
                      "as_of": rows[-1]["date"], "history": rows, "stale": False}
            _cache[symbol] = (now, result)
            return result
        except Exception:
            if cached:
                return {**cached[1], "stale": True}
            raise RuntimeError("Historical market data unavailable; check provider access or quota") from None
