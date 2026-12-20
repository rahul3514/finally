# Market Data Backend — Summary

**Status:** Complete and ready for downstream use. Two review rounds done; every finding from round 2 (`planning/MARKET_DATA_REVIEW.md`) is fixed. 112 tests, 100% coverage.

## What Was Built

A complete market data subsystem in `backend/app/market/` (8 modules, ~600 lines) providing live price simulation and real market data via a unified interface.

### Architecture

```
MarketDataSource (ABC)
├── SimulatorDataSource  →  GBM simulator (default, no API key needed)
└── MassiveDataSource    →  Polygon.io REST poller (when MASSIVE_API_KEY set)
        │
        ▼
   PriceCache (thread-safe, in-memory)
        │
        ├──→ SSE stream endpoint (/api/stream/prices)
        ├──→ Portfolio valuation
        └──→ Trade execution
```

### Modules

| File | Purpose |
|------|---------|
| `models.py` | `PriceUpdate` — immutable frozen dataclass (ticker, price, previous_price, timestamp, reference_price, change, day_change, direction) |
| `interface.py` | `MarketDataSource` — abstract base class defining `start/stop/add_ticker/remove_ticker/get_tickers` |
| `cache.py` | `PriceCache` — thread-safe price store with version counter for SSE change detection |
| `seed_prices.py` | Realistic seed prices, per-ticker GBM params (drift/volatility), correlation groups |
| `simulator.py` | `GBMSimulator` (Geometric Brownian Motion with Cholesky-correlated moves) + `SimulatorDataSource` |
| `massive_client.py` | `MassiveDataSource` — REST polling client for Polygon.io via the `massive` package |
| `factory.py` | `create_market_data_source()` — selects simulator or Massive based on `MASSIVE_API_KEY` env var |
| `stream.py` | `create_stream_router()` — FastAPI SSE endpoint factory using version-based change detection |

### Key Design Decisions

- **Strategy pattern** — both data sources implement the same ABC; downstream code is source-agnostic
- **PriceCache as single point of truth** — producers write, consumers read; no direct coupling
- **GBM with correlated moves** — Cholesky decomposition of sector-based correlation matrix; tech stocks correlate at 0.6, finance at 0.5, cross-sector at 0.3
- **Random shock events** — ~0.1% chance per tick per ticker of a 2-5% move for visual drama
- **SSE over WebSockets** — simpler, one-way push, universal browser support

## SSE Contract (for the frontend)

`GET /api/stream/prices` (`text/event-stream`):

- First message: `retry: 1000` (the browser reconnects 1s after a drop).
- Each `data:` event is a JSON map of **all** tracked tickers, sent whenever the cache changes (checked every 500ms):
  ```json
  {"AAPL": {"ticker": "AAPL", "price": 190.07, "previous_price": 190.05,
            "timestamp": 1797732637.11, "change": 0.02, "change_percent": 0.0105,
            "direction": "up", "reference_price": 190.0,
            "day_change": 0.07, "day_change_percent": 0.0368}, ...}
  ```
  - `change` / `change_percent` / `direction`: tick-to-tick, used for the green/red price flash.
  - `day_change` / `day_change_percent`: change vs `reference_price` (previous close for Massive, the starting price for the simulator), used for the watchlist's daily change %.
  - Each event replaces the previous one. A ticker missing from the map has been removed, and `{}` means nothing is tracked.
- `: ping` comment lines are sent after 15s with no data, to keep proxies from closing the connection. `EventSource` ignores them.

Tickers are always upper-case. Every source method normalizes input with `normalize_ticker()`.

## Test Suite

**112 tests, all passing; 100% line coverage.** 7 test modules in `backend/tests/market/`.

| Module | Tests | Covers |
|--------|-------|--------|
| test_models.py | 14 | `PriceUpdate`, including daily change fields |
| test_cache.py | 19 | `PriceCache`, reference price, version bumps on remove |
| test_simulator.py | 27 | GBM math (log-return mean/std checked statistically), correlations, seeded reproducibility, shock events |
| test_simulator_source.py | 14 | Simulator lifecycle, normalization, no writes after stop, loop resilience |
| test_factory.py | 7 | Source selection by `MASSIVE_API_KEY` |
| test_massive.py | 23 | Parsing real `TickerSnapshot` objects (not mocks), price fallbacks, mid-poll removal race, poll loop |
| test_stream.py | 8 | Router independence, SSE generator, heartbeat, empty-map on removal, HTTP endpoint |

Not covered: live calls to the real Massive API (no API key in CI).

## Code Review & Fixes Applied

**Round 2** (`planning/MARKET_DATA_REVIEW.md`) found 1 critical, 2 major, 7 minor and 5 hygiene items, all fixed. The most important: the Massive client read a non-existent `last_trade.timestamp` field, so real-data mode cached no prices.

**Round 1** (`planning/archive/MARKET_DATA_REVIEW.md`) found 7 issues, all resolved:

1. **pyproject.toml build config** — added `[tool.hatch.build.targets.wheel] packages = ["app"]`
2. **Lazy imports removed** — `massive` is a core dependency; imports moved to top level
3. **SSE return type fixed** — `_generate_events` annotated as `AsyncGenerator[str, None]`
4. **Public `get_tickers()`** — added to `GBMSimulator` to avoid private attribute access
5. **Correlation constants cleaned up** — removed unused `DEFAULT_CORR`, consolidated into `CROSS_GROUP_CORR`
6. **Unused test imports removed** — `pytest`, `math`, `asyncio` cleaned from 4 test files
7. **Massive test mocks fixed** — `source._client` set in tests, patches target correct names

## Demo

A Rich terminal demo is available at `backend/market_data_demo.py`:

```bash
cd backend
uv run --extra dev market_data_demo.py
```

Displays a live-updating dashboard with all 10 tickers, sparklines, color-coded direction arrows, and an event log for notable price moves. Runs 60 seconds or until Ctrl+C.

## Usage for Downstream Code

```python
from app.market import PriceCache, create_market_data_source

# Startup
cache = PriceCache()
source = create_market_data_source(cache)  # Reads MASSIVE_API_KEY
await source.start(["AAPL", "GOOGL", "MSFT", ...])

# Read prices
update = cache.get("AAPL")          # PriceUpdate or None
price = cache.get_price("AAPL")     # float or None
all_prices = cache.get_all()        # dict[str, PriceUpdate]

# Dynamic watchlist
await source.add_ticker("TSLA")
await source.remove_ticker("GOOGL")

# Shutdown
await source.stop()
```
