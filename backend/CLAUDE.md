# Backend — Developer Guide

## Project Setup

```bash
cd backend
uv sync --extra dev   # Install all dependencies including test/lint tools
```

Python is pinned to 3.12 via `.python-version` (matches the Docker image). `uv` downloads it if needed.

## Market Data API

The market data subsystem lives in `app/market/`. Use these imports:

```python
from app.market import (
    PriceCache, PriceUpdate, MarketDataSource, create_market_data_source, normalize_ticker,
)
```

### Core Types

- **`PriceUpdate`** — Immutable dataclass: `ticker`, `price`, `previous_price`, `timestamp`, `reference_price`, plus properties `change`, `change_percent` (tick-to-tick), `day_change`, `day_change_percent` (vs `reference_price`), `direction` ("up"/"down"/"flat"), and `to_dict()` for JSON serialization.
  - `reference_price` is the daily-change baseline: previous close for Massive, the first price seen (seed price) for the simulator. Use `day_change_percent` for the watchlist's daily change %.

- **`PriceCache`** — Thread-safe in-memory store. Key methods:
  - `update(ticker, price, timestamp=None, reference_price=None) -> PriceUpdate`
  - `get(ticker) -> PriceUpdate | None`
  - `get_price(ticker) -> float | None`
  - `get_all() -> dict[str, PriceUpdate]`
  - `remove(ticker)`
  - `version` property — monotonic counter, increments on every update and removal (for SSE change detection)

- **`MarketDataSource`** — Abstract interface implemented by `SimulatorDataSource` and `MassiveDataSource`. Lifecycle: `start(tickers)` -> `add_ticker()` / `remove_ticker()` -> `stop()`. All methods normalize tickers (strip + upper-case), and a stopped source never writes to the cache again.
  - `SimulatorDataSource(cache, seed=42)` gives reproducible prices for tests.

- **`normalize_ticker(t)`** — canonical ticker form. Use it in API routes before storing tickers in the database so they match the cache keys.

- **`create_market_data_source(cache)`** — Factory. Returns `MassiveDataSource` if `MASSIVE_API_KEY` is set, otherwise `SimulatorDataSource`.

### SSE Streaming

```python
from app.market import create_stream_router

router = create_stream_router(price_cache)  # Returns FastAPI APIRouter
# Endpoint: GET /api/stream/prices (text/event-stream)
```

Each `data:` event is a JSON map of **all** tickers: `{"AAPL": {<PriceUpdate.to_dict()>}, ...}`, sent when the cache changes; `{}` means nothing is tracked. A `: ping` comment is sent after 15s of silence. Call `create_stream_router` once per app; each call returns a new router. Full contract: `planning/MARKET_DATA_SUMMARY.md`.

### Seed Data

Default tickers: AAPL, GOOGL, MSFT, AMZN, TSLA, NVDA, META, JPM, V, NFLX. Seed prices and per-ticker volatility/drift params are in `app/market/seed_prices.py`.

## Running Tests

```bash
uv run --extra dev pytest -v              # All tests
uv run --extra dev pytest --cov=app       # With coverage
uv run --extra dev ruff check app/ tests/ # Lint
```

## Demo

```bash
uv run --extra dev market_data_demo.py   # Live terminal dashboard with simulated prices
```
