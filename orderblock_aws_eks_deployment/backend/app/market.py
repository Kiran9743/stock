import math, random
from datetime import date, timedelta

SYMBOLS = {
    "NIFTY": {"name": "NIFTY 50", "base": 24650.0, "sector": "Index"},
    "BANKNIFTY": {"name": "NIFTY BANK", "base": 55800.0, "sector": "Index"},
    "RELIANCE": {"name": "Reliance Industries", "base": 1450.0, "sector": "Energy"},
    "TCS": {"name": "Tata Consultancy Services", "base": 3250.0, "sector": "IT"},
    "INFY": {"name": "Infosys", "base": 1580.0, "sector": "IT"},
    "HDFCBANK": {"name": "HDFC Bank", "base": 1720.0, "sector": "Banking"},
    "ICICIBANK": {"name": "ICICI Bank", "base": 1280.0, "sector": "Banking"},
    "SBIN": {"name": "State Bank of India", "base": 820.0, "sector": "Banking"},
}

def candles(symbol: str, limit: int = 100):
    info = SYMBOLS.get(symbol.upper())
    if not info:
        return None
    seed = sum(ord(c) for c in symbol.upper())
    rng = random.Random(seed)
    price = info["base"] * 0.94
    result = []
    start = date.today() - timedelta(days=limit * 2)
    day = 0
    while len(result) < limit:
        d = start + timedelta(days=day)
        day += 1
        if d.weekday() >= 5:
            continue
        drift = rng.uniform(-0.012, 0.013)
        open_price = price
        close = max(1, open_price * (1 + drift))
        high = max(open_price, close) * (1 + rng.uniform(0.001, 0.009))
        low = min(open_price, close) * (1 - rng.uniform(0.001, 0.009))
        volume = rng.randint(800000, 8500000)
        result.append({"time": d.isoformat(), "open": round(open_price, 2), "high": round(high, 2),
                       "low": round(low, 2), "close": round(close, 2), "volume": volume})
        price = close
    # normalize final candle around the displayed base while preserving shape
    factor = info["base"] / result[-1]["close"]
    for c in result:
        for k in ("open", "high", "low", "close"):
            c[k] = round(c[k] * factor, 2)
    return result

def overview():
    rows = []
    for symbol, info in SYMBOLS.items():
        cs = candles(symbol, 2)
        price = cs[-1]["close"]
        previous = cs[-2]["close"]
        change = price - previous
        rows.append({"symbol": symbol, "name": info["name"], "price": price,
                     "change": round(change, 2), "change_pct": round(change / previous * 100, 2),
                     "sector": info["sector"]})
    return rows

def analyze(symbol: str):
    cs = candles(symbol, 100)
    if not cs:
        return None
    zones = []
    for i in range(3, len(cs)-2):
        prev, cur, nxt = cs[i-1], cs[i], cs[i+1]
        # Simplified illustrative displacement + opposite candle heuristic.
        body = abs(cur["close"] - cur["open"])
        avg_range = sum(x["high"] - x["low"] for x in cs[max(0, i-5):i]) / max(1, len(cs[max(0, i-5):i]))
        if body > avg_range * 0.8:
            if cur["close"] > cur["open"] and prev["close"] < prev["open"]:
                zones.append({"type": "bullish", "low": prev["low"], "high": prev["open"], "time": prev["time"]})
            elif cur["close"] < cur["open"] and prev["close"] > prev["open"]:
                zones.append({"type": "bearish", "low": prev["open"], "high": prev["high"], "time": prev["time"]})
    last = cs[-1]
    recent = cs[-20:]
    swing_high = max(x["high"] for x in recent)
    swing_low = min(x["low"] for x in recent)
    trend = "Bullish" if last["close"] >= cs[-6]["close"] else "Bearish"
    return {"symbol": symbol.upper(), "trend": trend, "last_price": last["close"],
            "zones": zones[-8:],
            "liquidity": [{"type": "Buy-side liquidity", "level": round(swing_high, 2)},
                          {"type": "Sell-side liquidity", "level": round(swing_low, 2)}],
            "signal": "Bullish bias" if trend == "Bullish" else "Bearish bias",
            "candles": cs}
