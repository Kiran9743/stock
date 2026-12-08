# OrderBlock-style Market Analytics (Demo)

A full-stack starter application with React + Vite, FastAPI, SQLite, JWT authentication,
demo OHLCV candles, heuristic order-block/liquidity signals, watchlist, and mock subscription UI.

> This is an educational/demo analytics app. Prices and signals are synthetic, not live NSE data
> or investment recommendations. The order-block detector is a simplified illustrative heuristic.

## Requirements
- Docker + Docker Compose (recommended), OR Python 3.11+ and Node.js 20+

## Run with Docker
```bash
cp .env.example .env
docker compose up --build
```
Open http://localhost:8080. API docs: http://localhost:8000/docs

## Run locally
Backend:
```bash
cd backend
python -m venv .venv
# Windows: .venv\Scripts\activate
source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
```
Frontend (new terminal):
```bash
cd frontend
npm install
npm run dev
```
Open http://localhost:5173. The Vite dev server proxies `/api` to FastAPI.

## Demo usage
- Register a user, then sign in.
- Dashboard shows synthetic NIFTY 50, BANKNIFTY, RELIANCE, TCS, INFY and HDFCBANK data.
- Explore the chart, detected bullish/bearish zones, liquidity levels and signals.
- Add/remove symbols from your watchlist.
- Subscription checkout is a mock flow only; no money is charged.

## API overview
- `POST /api/auth/register`, `POST /api/auth/login`
- `GET /api/market/overview`
- `GET /api/market/symbols`
- `GET /api/market/{symbol}/candles?interval=1d&limit=100`
- `GET /api/analysis/{symbol}`
- `GET/POST/DELETE /api/watchlist`
- `GET /api/billing/plans`, `POST /api/billing/checkout` (mock)

## Production checklist
1. Replace demo generator with a licensed market-data provider and handle provider terms/rate limits.
2. Use PostgreSQL, managed Redis, HTTPS, secure secrets, backups and migrations (Alembic).
3. Add rate limiting, email verification, password reset, audit logging and monitoring.
4. Integrate a real payment provider with verified server-side webhooks; do not trust client payment status.
5. Review financial regulations and clearly label analytics; never present heuristic signals as guaranteed advice.
6. Set `SECRET_KEY` to a long random secret and restrict CORS/hosts before deployment.
