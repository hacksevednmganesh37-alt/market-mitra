"""Replay: run the Analyst's scoring + the Trader's rules + the risk rules over the last N trading days.

Lets a beginner (or a judge) see a month of agent trading in seconds, using real past prices.
Replay uses price data only (no news, no AI calls), so it is fast and free to run any time.
"""
import json
from datetime import timedelta
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

import pandas as pd

from mitra import lessons, market, portfolio, store, trader


def nse_history(ticker, benchmark_day):
    symbol = quote(ticker.removesuffix(".NS"), safe="")
    params = urlencode({"from": str(benchmark_day - timedelta(days=210)), "to": str(benchmark_day)})
    request = Request(f"https://api.tejhq.dev/v1/ohlcv/nse/{symbol}?{params}",
                      headers={"Accept": "application/json", "User-Agent": "MarketMitra/1.0"})
    with urlopen(request, timeout=5) as response:
        payload = json.load(response)
    rows = payload if isinstance(payload, list) else payload.get("rows", payload.get("data", []))
    frame = pd.DataFrame(rows)
    if "series" in frame:
        frame = frame.loc[frame["series"] == "EQ"].copy()
    frame.index = pd.to_datetime(frame["date"])
    frame = frame.rename(columns=str.title)[["Open", "High", "Low", "Close", "Volume"]]
    frame = frame.apply(pd.to_numeric).dropna().sort_index()
    if len(frame) < 90 or frame.index.has_duplicates:
        raise ValueError("Incomplete daily history")
    return frame


def replay_history(ticker, market_code, source, end_day):
    if market_code == "IN" and source != "yahoo":
        try:
            frame = nse_history(ticker, end_day)
            if source == "tejhq" or frame.index[-1].date() == end_day:
                return frame, "TejHQ · unadjusted closing prices"
        except (OSError, ValueError, KeyError, TypeError):
            if source == "tejhq":
                raise
    return market.history(ticker), "Yahoo Finance · adjusted prices"


def cut(df: pd.DataFrame, day) -> pd.DataFrame:
    return df[df.index.normalize() <= day]


def replay(market_code: str, tickers: list[str], risk: str = "medium", days: int | None = None,
           capital: float | None = None, source: str = "auto") -> dict:
    cfg = market.MARKETS[market_code]
    capital = capital or portfolio.DEFAULT_CAPITAL[market_code]
    bench = market.history(cfg["benchmark"])
    end_day = bench.index[-1].date()
    sources = {}
    data = {}
    for t in tickers:
        try:
            data[t], sources[t] = replay_history(t, market_code, source, end_day)
        except Exception:
            if source != "auto":
                raise ValueError(f"Selected source has no usable history for {t}")
            continue
    if not data:
        raise RuntimeError("Could not load prices for any of the selected assets.")
    # strip timezones so days from different exchanges line up
    data = {t: df.tz_localize(None) if df.index.tz is not None else df for t, df in data.items()}
    bench = bench.tz_localize(None) if bench.index.tz is not None else bench

    common_end = min(frame.index[-1] for frame in data.values())
    bench = cut(bench, common_end)
    data = {ticker: cut(frame, bench.index[-1]) for ticker, frame in data.items()}
    all_days = sorted(bench.index.normalize().unique())
    if len(all_days) < 2:
        raise ValueError("Insufficient benchmark history")
    cutoff = all_days[-1] - pd.DateOffset(months=1)
    play_days = [day for day in all_days if day > cutoff] if days is None else all_days[-days:]
    earlier = [day for day in all_days if day < play_days[0]]
    if not earlier:
        raise ValueError("Insufficient history before the replay window")
    start_day = earlier[-1]
    performance = []
    for ticker, frame in data.items():
        before = cut(frame, start_day)
        window = frame.loc[(frame.index > start_day) & (frame.index <= play_days[-1])]
        if before.empty or window.empty:
            continue
        start = float(before["Close"].iloc[-1])
        end = float(window["Close"].iloc[-1])
        performance.append({"ticker": ticker, "source": sources[ticker], "return_pct": round((end / start - 1) * 100, 2)})

    p = portfolio.new(market_code, capital)
    p["start_benchmark"] = float(cut(bench, start_day)["Close"].iloc[-1])
    timeline = []
    sold_on: dict[str, int] = {}   # ticker -> index of the day it was sold (for the cool-off rule)
    for i, day in enumerate(play_days):
        assets = []
        for t, df in data.items():
            past = cut(df, day)
            if len(past) < 60:
                continue
            r = market.technicals(t, past)
            r.update(news_sentiment=0.0, news_reason="Replay uses price data only.", event="",
                     score=r["tech_score"])
            r["view"] = "Bullish" if r["score"] >= 25 else "Bearish" if r["score"] <= -25 else "Neutral"
            assets.append(r)
        if not assets:
            continue
        assets.sort(key=lambda r: -r["score"])
        insights = {"market": market_code, "market_name": cfg["name"], "currency": cfg["currency"], "assets": assets}
        prices = {r["ticker"]: r["price"] for r in assets}

        exits = trader.auto_exits(p, prices)
        done = trader.execute(p, exits, f"replay-{day.date()}")
        sold_on.update({t["ticker"]: i for t in done if t["side"] == "SELL"})
        cooling = {t for t, j in sold_on.items() if i - j < trader.COOL_OFF_DAYS}
        plan = trader.rule_based(insights, p)
        checked = trader.risk_check(plan, insights, p, risk, cooling)
        done += trader.execute(p, checked, f"replay-{day.date()}")
        sold_on.update({t["ticker"]: i for t in done if t["side"] == "SELL"})
        notable = [d for d in exits + checked if d["action"] != "HOLD" or d["status"] == "vetoed"]
        for d in notable:
            d["lesson"] = lessons.for_decision(d)

        bench_price = float(cut(bench, day)["Close"].iloc[-1])
        eq = portfolio.equity(p, prices)
        timeline.append({
            "date": str(day.date()), "equity": eq, "benchmark_price": bench_price,
            "return_pct": round((eq / capital - 1) * 100, 2),
            "benchmark_return_pct": round((bench_price / p["start_benchmark"] - 1) * 100, 2),
            "trades": done,
            "decisions": [{k: d.get(k) for k in ("ticker", "action", "status", "qty", "price", "stop_loss",
                                                  "target", "reason", "veto", "lesson")} for d in notable],
            "top_idea": {"ticker": assets[0]["ticker"], "score": assets[0]["score"],
                         "notes": assets[0]["tech_notes"]},
        })

    last_prices = {t: float(df["Close"].iloc[-1]) for t, df in data.items()}
    sc = portfolio.scorecard(p, last_prices, timeline[-1]["benchmark_price"] if timeline else None)
    return {"market": market_code, "market_name": cfg["name"], "currency": cfg["currency"],
            "benchmark_name": cfg["benchmark_name"], "risk": risk, "capital": capital,
            "ending_cash": p["cash"], "performance": performance, "days": timeline, "scorecard": sc, "created": store.now()}
