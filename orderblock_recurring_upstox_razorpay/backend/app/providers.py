import os
import httpx
from fastapi import HTTPException

UPSTOX_TOKEN = os.getenv("UPSTOX_ACCESS_TOKEN", "").strip()
UPSTOX_BASE = "https://api.upstox.com"

INSTRUMENTS = {
    "NIFTY": ("NIFTY 50", "NSE_INDEX|Nifty 50", "Index"),
    "BANKNIFTY": ("NIFTY BANK", "NSE_INDEX|Nifty Bank", "Index"),
    "RELIANCE": ("Reliance Industries", "NSE_EQ|INE002A01018", "Energy"),
    "TCS": ("Tata Consultancy Services", "NSE_EQ|INE467B01029", "IT"),
    "INFY": ("Infosys", "NSE_EQ|INE009A01021", "IT"),
    "HDFCBANK": ("HDFC Bank", "NSE_EQ|INE040A01034", "Banking"),
    "ICICIBANK": ("ICICI Bank", "NSE_EQ|INE090A01021", "Banking"),
    "SBIN": ("State Bank of India", "NSE_EQ|INE062A01020", "Banking"),
}

async def live_quotes(symbols=None):
    if not UPSTOX_TOKEN:
        return None
    wanted = symbols or list(INSTRUMENTS)
    keys = [INSTRUMENTS[s][1] for s in wanted if s in INSTRUMENTS]
    if not keys:
        return []
    params = [("instrument_key", key) for key in keys]
    headers = {"Authorization": f"Bearer {UPSTOX_TOKEN}", "Accept": "application/json"}
    async with httpx.AsyncClient(timeout=12) as client:
        response = await client.get(f"{UPSTOX_BASE}/v3/market-quote/quotes", params=params, headers=headers)
    if response.status_code == 401:
        raise HTTPException(502, "Upstox access token is invalid or expired")
    if response.status_code >= 400:
        raise HTTPException(502, f"Upstox market-data error ({response.status_code})")
    payload = response.json()
    data = payload.get("data", {})
    output = []
    for symbol in wanted:
        if symbol not in INSTRUMENTS:
            continue
        name, key, sector = INSTRUMENTS[symbol]
        quote = data.get(key) or data.get(key.replace("|", ":")) or {}
        ltp = quote.get("last_price")
        if ltp is None:
            continue
        close = quote.get("ohlc", {}).get("close") or quote.get("close_price") or ltp
        change = float(ltp) - float(close)
        output.append({
            "symbol": symbol, "name": name, "price": float(ltp),
            "change": round(change, 2),
            "change_pct": round((change / float(close) * 100) if close else 0, 2),
            "sector": sector, "source": "Upstox live quote",
            "timestamp": quote.get("last_trade_time") or quote.get("timestamp")
        })
    return output


async def live_candles(symbol: str, unit: str = "days", interval: int = 1, limit: int = 100):
    if not UPSTOX_TOKEN:
        return None
    from datetime import date, timedelta
    item = INSTRUMENTS.get(symbol.upper())
    if not item:
        return None
    _, key, _ = item
    today = date.today()
    # Daily history is available for a long range; cap this request to a safe 1-year window.
    start = today - timedelta(days=min(max(limit * 2, 30), 365))
    url = f"{UPSTOX_BASE}/v3/historical-candle/{key}/{unit}/{interval}/{today.isoformat()}/{start.isoformat()}"
    headers = {"Authorization": f"Bearer {UPSTOX_TOKEN}", "Accept": "application/json"}
    async with httpx.AsyncClient(timeout=15) as client:
        response = await client.get(url, headers=headers)
    if response.status_code == 401:
        raise HTTPException(502, "Upstox access token is invalid or expired")
    if response.status_code >= 400:
        raise HTTPException(502, f"Upstox historical-candle error ({response.status_code})")
    raw = response.json().get("data", {}).get("candles", [])
    output = []
    for row in reversed(raw[-limit:]):
        output.append({
            "time": str(row[0])[:10], "open": float(row[1]), "high": float(row[2]),
            "low": float(row[3]), "close": float(row[4]),
            "volume": int(row[5] or 0)
        })
    return output
