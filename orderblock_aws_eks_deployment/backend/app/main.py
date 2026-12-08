import os
from fastapi import FastAPI, Depends, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.orm import Session
from sqlalchemy import select, inspect, text
from datetime import datetime, timedelta, timezone
import os, hmac, hashlib
import razorpay
from .database import Base, engine, get_db
from .models import User, WatchlistItem, Payment
from .schemas import RegisterIn, LoginIn, TokenOut, UserOut, WatchlistIn
from .security import hash_password, verify_password, create_token, get_current_user
from . import market
from .providers import live_quotes, live_candles, UPSTOX_TOKEN

Base.metadata.create_all(bind=engine)
# Lightweight SQLite migration for users upgrading from the first demo ZIP.
if engine.dialect.name == "sqlite":
    with engine.begin() as conn:
        columns = {c["name"] for c in inspect(engine).get_columns("users")}
        if "plan" not in columns:
            conn.execute(text("ALTER TABLE users ADD COLUMN plan VARCHAR(24) NOT NULL DEFAULT 'free'"))
        if "plan_expires_at" not in columns:
            conn.execute(text("ALTER TABLE users ADD COLUMN plan_expires_at DATETIME"))
app = FastAPI(title="OrderBlock Demo API", version="1.0.0",
              description="Synthetic market data and educational heuristic analytics.")
origins = os.getenv("CORS_ORIGINS", "http://localhost:5173,http://localhost:8080").split(",")
app.add_middleware(CORSMiddleware, allow_origins=[x.strip() for x in origins],
                   allow_credentials=True, allow_methods=["*"], allow_headers=["*"])

@app.get("/")
def root_health():
    return {"service": "orderblock-api", "status": "ok"}

@app.get("/api/health")
def health():
    return {"status": "ok", "data_mode": "live" if UPSTOX_TOKEN else "synthetic_demo"}

@app.post("/api/auth/register", response_model=TokenOut)
def register(body: RegisterIn, db: Session = Depends(get_db)):
    email = body.email.lower()
    if db.scalar(select(User).where(User.email == email)):
        raise HTTPException(409, "Email already registered")
    user = User(name=body.name.strip(), email=email, password_hash=hash_password(body.password))
    db.add(user); db.commit(); db.refresh(user)
    return {"access_token": create_token(user.id), "user": user}

@app.post("/api/auth/login", response_model=TokenOut)
def login(body: LoginIn, db: Session = Depends(get_db)):
    user = db.scalar(select(User).where(User.email == body.email.lower()))
    if not user or not verify_password(body.password, user.password_hash):
        raise HTTPException(401, "Incorrect email or password")
    return {"access_token": create_token(user.id), "user": user}

@app.get("/api/auth/me", response_model=UserOut)
def me(user: User = Depends(get_current_user)):
    return user

@app.get("/api/market/overview")
async def market_overview():
    if UPSTOX_TOKEN:
        rows = await live_quotes()
        return {"market_status": "LIVE" if rows else "LIVE_NO_QUOTES",
                "data_source": "Upstox", "indices": [x for x in rows if x["sector"] == "Index"],
                "movers": [x for x in rows if x["sector"] != "Index"]}
    rows = market.overview()
    return {"market_status": "DEMO", "data_source": "Synthetic demo data",
            "indices": rows[:2], "movers": rows[2:]}

@app.get("/api/market/quotes")
async def market_quotes(symbols: str = "NIFTY,BANKNIFTY,RELIANCE,TCS,INFY,HDFCBANK,ICICIBANK,SBIN"):
    selected = [x.strip().upper() for x in symbols.split(",") if x.strip()]
    if UPSTOX_TOKEN:
        return {"mode": "live", "quotes": await live_quotes(selected)}
    return {"mode": "demo", "quotes": [x for x in market.overview() if x["symbol"] in selected]}

@app.get("/api/market/symbols")
def symbols():
    return [{"symbol": s, **v} for s, v in market.SYMBOLS.items()]

@app.get("/api/market/{symbol}/candles")
def get_candles(symbol: str, limit: int = 100):
    data = market.candles(symbol, max(20, min(limit, 250)))
    if data is None: raise HTTPException(404, "Unknown symbol")
    return data

@app.get("/api/analysis/{symbol}")
async def analysis(symbol: str):
    if UPSTOX_TOKEN:
        cs = await live_candles(symbol, unit="days", interval=1, limit=100)
        if cs is None:
            raise HTTPException(404, "Unknown symbol")
        if len(cs) < 6:
            raise HTTPException(502, "Not enough historical candles returned by provider")
        zones = []
        for i in range(3, len(cs)-2):
            prev, cur = cs[i-1], cs[i]
            body = abs(cur["close"] - cur["open"])
            sample = cs[max(0, i-5):i]
            avg_range = sum(x["high"]-x["low"] for x in sample) / max(1, len(sample))
            if body > avg_range * 0.8:
                if cur["close"] > cur["open"] and prev["close"] < prev["open"]:
                    zones.append({"type":"bullish","low":prev["low"],"high":prev["open"],"time":prev["time"]})
                elif cur["close"] < cur["open"] and prev["close"] > prev["open"]:
                    zones.append({"type":"bearish","low":prev["open"],"high":prev["high"],"time":prev["time"]})
        recent = cs[-20:]
        trend = "Bullish" if cs[-1]["close"] >= cs[-6]["close"] else "Bearish"
        return {"symbol":symbol.upper(),"trend":trend,"last_price":cs[-1]["close"],
                "zones":zones[-8:],
                "liquidity":[{"type":"Buy-side liquidity","level":round(max(x["high"] for x in recent),2)},
                             {"type":"Sell-side liquidity","level":round(min(x["low"] for x in recent),2)}],
                "signal":"Bullish bias" if trend=="Bullish" else "Bearish bias",
                "candles":cs,"data_source":"Upstox historical candles"}
    data = market.analyze(symbol)
    if data is None: raise HTTPException(404, "Unknown symbol")
    data["data_source"] = "Synthetic demo data"
    return data

@app.get("/api/watchlist")
def get_watchlist(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    return [x.symbol for x in user.watchlist]

@app.post("/api/watchlist")
def add_watchlist(body: WatchlistIn, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    symbol = body.symbol.upper()
    if symbol not in market.SYMBOLS: raise HTTPException(404, "Unknown symbol")
    exists = db.scalar(select(WatchlistItem).where(WatchlistItem.user_id == user.id, WatchlistItem.symbol == symbol))
    if not exists:
        db.add(WatchlistItem(user_id=user.id, symbol=symbol)); db.commit()
    return {"message": "Added", "symbol": symbol}

@app.delete("/api/watchlist/{symbol}")
def remove_watchlist(symbol: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    item = db.scalar(select(WatchlistItem).where(WatchlistItem.user_id == user.id, WatchlistItem.symbol == symbol.upper()))
    if item: db.delete(item); db.commit()
    return {"message": "Removed"}


@app.get("/api/billing/plans")
def plans():
    return [{"id":"free","name":"Free","price":0,"features":["Market dashboard","Basic chart analysis"]},
            {"id":"pro_monthly","name":"Pro Monthly","price":499,"currency":"INR","billing":"monthly",
             "features":["Advanced chart workspace","Saved watchlists","More analysis tools"]}]

def razorpay_client():
    key_id = os.getenv("RAZORPAY_KEY_ID", "")
    key_secret = os.getenv("RAZORPAY_KEY_SECRET", "")
    if not key_id or not key_secret:
        raise HTTPException(503, "Razorpay is not configured. Add API keys to backend environment.")
    return razorpay.Client(auth=(key_id, key_secret))

@app.get("/api/billing/config")
def billing_config():
    return {"enabled": bool(os.getenv("RAZORPAY_KEY_ID") and os.getenv("RAZORPAY_KEY_SECRET")
                            and os.getenv("RAZORPAY_PLAN_ID")),
            "key_id": os.getenv("RAZORPAY_KEY_ID", "")}

@app.get("/api/billing/status")
def billing_status(user: User = Depends(get_current_user)):
    active = user.plan == "pro" and user.plan_expires_at and user.plan_expires_at.replace(tzinfo=timezone.utc) > datetime.now(timezone.utc)
    return {"plan": user.plan if active else "free",
            "active": bool(active),
            "expires_at": user.plan_expires_at.isoformat() if user.plan_expires_at else None}

@app.post("/api/billing/create-subscription")
def create_subscription(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    client = razorpay_client()
    plan_id = os.getenv("RAZORPAY_PLAN_ID", "")
    if not plan_id:
        raise HTTPException(503, "Create the ₹499 monthly plan in Razorpay Dashboard and set RAZORPAY_PLAN_ID.")
    # total_count=12 means 12 monthly billing cycles. Change this only after deciding the billing term.
    sub = client.subscription.create(data={
        "plan_id": plan_id,
        "total_count": 12,
        "quantity": 1,
        "customer_notify": 1,
        "notes": {"user_id": str(user.id), "app": "OrderBlock"}
    })
    db.add(Payment(user_id=user.id, order_id=sub["id"], amount=49900, currency="INR", status="subscription_created"))
    db.commit()
    return {"subscription_id": sub["id"], "key_id": os.getenv("RAZORPAY_KEY_ID"),
            "name": "OrderBlock Pro", "description": "₹499 monthly membership",
            "short_url": sub.get("short_url")}

@app.post("/api/billing/verify-subscription")
def verify_subscription(payload: dict, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    sub_id = payload.get("razorpay_subscription_id", "")
    payment_id = payload.get("razorpay_payment_id", "")
    signature = payload.get("razorpay_signature", "")
    record = db.scalar(select(Payment).where(Payment.order_id == sub_id, Payment.user_id == user.id))
    if not record:
        raise HTTPException(404, "Subscription not found")
    try:
        razorpay_client().utility.verify_subscription_payment_signature({
            "razorpay_subscription_id": sub_id,
            "razorpay_payment_id": payment_id,
            "razorpay_signature": signature
        })
    except Exception:
        raise HTTPException(400, "Subscription payment signature verification failed")
    record.payment_id = payment_id
    record.status = "authorization_verified"
    # Do not activate membership from browser callback alone; webhook is authoritative.
    db.commit()
    return {"status": "authorization_verified",
            "message": "Payment signature verified. Membership activates when Razorpay confirms subscription activation."}

from fastapi import Request, Header

@app.post("/api/billing/webhook")
async def razorpay_webhook(request: Request, x_razorpay_signature: str = Header(default=""),
                            db: Session = Depends(get_db)):
    raw = await request.body()
    secret = os.getenv("RAZORPAY_WEBHOOK_SECRET", "")
    if not secret:
        raise HTTPException(503, "Webhook secret is not configured")
    expected = hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, x_razorpay_signature):
        raise HTTPException(400, "Invalid webhook signature")
    import json
    event = json.loads(raw.decode("utf-8"))
    event_name = event.get("event", "")
    payload = event.get("payload", {})
    sub_entity = payload.get("subscription", {}).get("entity", {})
    payment_entity = payload.get("payment", {}).get("entity", {})
    sub_id = sub_entity.get("id") or payment_entity.get("subscription_id")
    if not sub_id:
        return {"status": "ignored"}
    record = db.scalar(select(Payment).where(Payment.order_id == sub_id))
    if not record:
        return {"status": "unknown_subscription"}
    user = db.get(User, record.user_id)
    if not user:
        return {"status": "unknown_user"}
    if event_name in ("subscription.activated", "subscription.charged"):
        user.plan = "pro"
        # Webhook event is the authoritative confirmation of activation/renewal.
        now = datetime.now(timezone.utc)
        current_expiry = user.plan_expires_at
        if current_expiry and current_expiry.replace(tzinfo=timezone.utc) > now:
            user.plan_expires_at = current_expiry.replace(tzinfo=timezone.utc) + timedelta(days=30)
        else:
            user.plan_expires_at = now + timedelta(days=30)
        record.status = "active"
        if payment_entity.get("id"):
            record.payment_id = payment_entity["id"]
    elif event_name in ("subscription.cancelled", "subscription.halted", "subscription.completed"):
        user.plan = "free"
        user.plan_expires_at = None
        record.status = event_name.replace("subscription.", "")
    elif event_name == "subscription.paused":
        user.plan = "free"
        record.status = "paused"
    db.commit()
    return {"status": "ok"}
