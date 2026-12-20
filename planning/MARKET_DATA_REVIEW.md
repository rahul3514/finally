# Market Data Backend — Code Review (Round 2)

> **Status: all findings resolved** — see [§6 Resolution](#6-resolution). C1, M1 and M2 were fixed in PR #3; everything else on branch `fix/market-data-review-remaining`.

**Date:** 2026-12-20
**Scope:** `backend/app/market/` (8 modules), `backend/tests/market/` (6 test modules), `backend/pyproject.toml`
**Reference docs:** `planning/PLAN.md` §6, `planning/MARKET_DATA_SUMMARY.md`, `planning/archive/*`
**Previous review:** `planning/archive/MARKET_DATA_REVIEW.md` (all 7 items from that review are confirmed fixed)

---

## 1. Verdict

The simulator path is solid and ready for downstream use: clean architecture, correct GBM math, good tests, and a working SSE stream (verified live). **The Massive (real data) path is broken**: it never writes a price to the cache when given real API objects, and the unit tests miss this because they use `MagicMock` snapshots. There are also two smaller correctness bugs (a shared SSE router and the simulator writing to the cache after `stop()`) and one real gap against the PLAN (no daily-change baseline).

| Severity | Count | Items |
|---|---|---|
| Critical | 1 | C1 |
| Major | 2 | M1, M2 |
| Minor | 7 | m1–m7 |
| Nits / hygiene | 5 | n1–n5 |

Fix C1, M1 and M2 before the backend API work starts building on this module. Each one is a few lines.

---

## 2. Test and Tooling Results

| Check | Result |
|---|---|
| `uv run --extra dev pytest` | **73 passed**, 0 failed (2.8s) |
| Coverage (`--cov=app`) | **91% overall** (the summary doc says 84%, which is out of date) |
| `ruff check app/ tests/ market_data_demo.py` | All checks passed |
| `ruff format --check` | 3 test files would be reformatted (`test_models.py`, `test_simulator.py`, `test_simulator_source.py`) |
| Warnings | 73 × `DeprecationWarning: asyncio.DefaultEventLoopPolicy` from `tests/conftest.py` |
| Live SSE check | Ran the router under uvicorn with the simulator and sampled `/api/stream/prices` with curl. It returned `retry: 1000`, then a `data:` event about every 500ms with correct payloads |

Coverage per module:

| Module | Cover | Uncovered |
|---|---|---|
| models.py, cache.py, factory.py, interface.py, seed_prices.py, `__init__.py` | 100% | — |
| simulator.py | 98% | L149 (duplicate guard), L268-269 (exception log) |
| massive_client.py | 94% | L85-87 (`_poll_loop`), L125 (`_fetch_snapshots`) |
| stream.py | **33%** | the whole endpoint and generator |

Environment note: the venv resolved to **Python 3.14.8**. `pyproject.toml` allows `>=3.12` and the Dockerfile plan uses 3.12, so local tests and production run on different interpreters. Consider adding a `.python-version` with `3.12` (see n4).

---

## 3. Findings

### C1 — Critical: Massive client reads a non-existent attribute, so it produces no prices

`massive_client.py:103`

```python
timestamp = snap.last_trade.timestamp / 1000.0
```

The real `massive.rest.models.LastTrade` has **no `timestamp` attribute**. Its fields are `sip_timestamp`, `participant_timestamp` and `trf_timestamp`, all in **nanoseconds** (Polygon's `lastTrade.t`). Every real snapshot raises `AttributeError`. The `except (AttributeError, TypeError)` block catches it and logs "Skipping snapshot", so the cache stays empty and the app shows no prices whenever `MASSIVE_API_KEY` is set.

Reproduced with a real deserialized object:

```python
s = TickerSnapshot.from_dict({"ticker": "AAPL",
    "lastTrade": {"p": 190.5, "t": 1707580800123456789, "s": 100}})
s.last_trade.timestamp   # AttributeError: 'LastTrade' object has no attribute 'timestamp'
# after _poll_once(): cache.get("AAPL") -> None
```

**Why the tests miss it:** `_make_snapshot()` in `test_massive.py` builds snapshots with `MagicMock`, which accepts any attribute name. `test_timestamp_conversion` therefore checks a millisecond conversion that never happens against the real API. The wrong unit and field name probably came from `planning/archive/MASSIVE_API.md`, which shows `last_trade.timestamp` in milliseconds.

**Fix:**
```python
price = snap.last_trade.price
ts_ns = snap.last_trade.sip_timestamp
timestamp = ts_ns / 1e9 if ts_ns else None
```
Rewrite the tests to build fixtures with `TickerSnapshot.from_dict({...})` (real model objects, not mocks) so that schema drift fails the tests. Also consider a fallback when `last_trade` is `None` (for example outside trading hours or on limited plans): use `snap.day.close`, then `snap.prev_day.close`.

### M1 — Major: `create_stream_router` reuses one module-level router

`stream.py:17, 26`

`router` is created once at import time. Each call to `create_stream_router(cache)` registers **another** `/prices` route on that same object and returns it. Verified:

```
r1 = create_stream_router(PriceCache()); r2 = create_stream_router(PriceCache())
r1 is r2 -> True;  routes -> ['/api/stream/prices', '/api/stream/prices']
```

FastAPI matches the first route, so the second call's cache is ignored. This will happen in practice in test suites that build a fresh app per test: every test after the first streams from a stale cache. The docstring's claim that this pattern "lets us inject the PriceCache without globals" is therefore false.

**Fix:** move `router = APIRouter(prefix="/api/stream", tags=["streaming"])` inside `create_stream_router`.

### M2 — Major: no baseline for "daily change %" (gap against PLAN)

PLAN §10 requires the watchlist to show **daily change %**. `PriceUpdate.change` and `change_percent` measure tick-to-tick change (from the previous 500ms update), which is not useful as a daily figure. Nothing in the module tracks a session-open or previous-close price, so the frontend cannot compute daily change from the SSE payload.

**Fix (small):** store a reference price per ticker in the cache, set on the ticker's first update: the seed price for the simulator, and `snap.prev_day.close` (or `todays_change_percent`) for Massive. Expose it as `open_price` / `day_change_percent` in `PriceUpdate.to_dict()`. Agree on the field name in `planning/` so the frontend agent can rely on it.

### m1 — `stop()` on the simulator does not stop cache writes

`simulator.py:232-258`. The interface says "After stop(), the source will not write to the cache again." `SimulatorDataSource.stop()` cancels the task but keeps `self._sim`. A later `add_ticker()` still seeds the cache (verified: `PYPL` appeared in the cache after `stop()`). Set `self._sim = None` in `stop()`.

### m2 — Inconsistent ticker normalization between sources

`MassiveDataSource.add_ticker/remove_ticker` apply `.upper().strip()`. `SimulatorDataSource` and `GBMSimulator` do not, so `add_ticker("pypl")` creates a separate `pypl` series next to `PYPL` (verified: tickers became `['AAPL', 'PYPL', 'pypl']`). `start(tickers)` normalizes in neither source. Normalize in one place, either in both sources (including `start`) or at the API layer, and document which.

### m3 — `PriceCache.remove()` does not bump `version`

`cache.py:59-62`. The SSE generator only sends when `version` changes. With the simulator, the next tick (≤500ms later) hides this. With Massive (15s poll), a removed ticker stays in clients' latest snapshot for up to 15s. Increment `_version` in `remove()` when a key was actually removed.

### m4 — Race: an in-flight Massive poll can re-add a removed ticker

`massive_client.py:72-76, 97-108`. `remove_ticker()` deletes the ticker from the cache, but a poll already running in `asyncio.to_thread` still returns a snapshot for it and writes it back. The ticker then stays in the cache indefinitely, because later polls no longer include it and nothing removes it. Fix: in `_poll_once`, skip snapshots whose ticker is no longer in `self._tickers`. Also pass a copy of the list to the thread (`tickers=list(self._tickers)`) instead of the live list.

### m5 — `timestamp or time.time()` treats `0.0` as missing

`cache.py:30`. Use `timestamp if timestamp is not None else time.time()`. The impact is cosmetic, but the code is wrong as written, and it becomes relevant with the C1 fix, which can pass `None`.

### m6 — SSE stream sends no heartbeat while prices are unchanged

`stream.py:75-85`. With Massive polling every 15s, the connection is silent for 15s at a time. Some proxies, load balancers (App Runner and Render are listed as deploy targets) and browser idle heuristics drop silent streams. Send an SSE comment (`": ping\n\n"`) if nothing has been sent for about 10s. Also note the payload format: each event carries a **map of all tickers**, not one ticker per event as PLAN §6 implies. That works, but record it as the contract in `planning/` for the frontend agent.

### m7 — SSE endpoint is effectively untested (33%)

`stream.py` has no tests. The generator can be tested directly without a server by passing a stub `request` whose `is_disconnected()` returns `False` and then `True`, and checking that the generator yields `retry:` and then a `data:` line whose JSON matches `PriceUpdate.to_dict()`. Add a test that two `create_stream_router` calls return independent routers; it would have caught M1.

### Nits / hygiene

- **n1** `rich` is a core runtime dependency but only the demo script uses it. Move it to the `dev` extra (or a `demo` extra) to keep the Docker image lean.
- **n2** `tests/conftest.py` overrides `event_loop_policy` with the deprecated `asyncio.DefaultEventLoopPolicy` (73 warnings, and it will break on Python 3.16). pytest-asyncio's default already does this; delete the fixture.
- **n3** Run `ruff format` on the 3 flagged test files.
- **n4** Pin the interpreter (`.python-version` → `3.12`) to match the Docker image.
- **n5** `GBMSimulator._add_ticker_internal` assigns `TICKER_PARAMS[ticker]` by reference. Nothing mutates it today, but `dict(...)` (as already done for `DEFAULT_PARAMS`) is safer. The simulator also uses the global `random` / `np.random` state, so tests cannot reproduce a run exactly. An injectable `np.random.Generator` with a seed would make tests deterministic and allow statistical GBM tests (for example the mean and variance of log returns).

---

## 4. Things Done Well

- **Architecture:** a clean strategy pattern. `MarketDataSource` ABC → `PriceCache` as the single source of truth → consumers. Downstream code never touches the source directly. Matches PLAN §6.
- **GBM math is correct:** `S·exp((μ−σ²/2)dt + σ√dt·Z)` with `dt` in trading-year units. Correlated shocks come from a Cholesky factor of a block correlation matrix (tech 0.6, finance 0.5, cross 0.3). That matrix is always positive-definite, so `np.linalg.cholesky` cannot fail as tickers are added.
- **Event-loop hygiene:** the synchronous Massive client runs in `asyncio.to_thread`. Both loops survive exceptions. `stop()` is idempotent and awaits cancellation correctly.
- **Immediate data:** both sources seed the cache in `start()` (the simulator from seed prices, Massive with an immediate first poll), so the first SSE event arrives at once.
- **SSE details:** the `retry: 1000` directive, `X-Accel-Buffering: no`, disconnect detection, and version-based change detection that avoids resending identical snapshots.
- **Models:** `PriceUpdate` is a frozen, slotted dataclass with derived properties, and its `to_dict()` gives one clear serialization contract.
- **Tests:** fast (under 3s), well named, and covering edge cases (empty ticker lists, duplicates, a single ticker, zero previous price, rounding, idempotent stop).

---

## 5. Recommended Actions (priority order)

1. **C1** Read `last_trade.sip_timestamp` (in ns) and rewrite the Massive tests to use real `TickerSnapshot.from_dict` fixtures. Correct `planning/archive/MASSIVE_API.md` as well.
2. **M1** Create the `APIRouter` inside `create_stream_router`, and add a regression test.
3. **M2** Add a daily reference price (`open_price` / `day_change_percent`) to `PriceUpdate` and the SSE payload, and document the field names for the frontend.
4. **m1–m4** Set `_sim = None` in `stop()`; normalize tickers consistently; bump `version` on `remove()`; drop stale tickers in `_poll_once`.
5. **m6/m7** Add an SSE heartbeat and tests for the stream generator.
6. Nits: move `rich` to an extra, delete the deprecated conftest fixture, run `ruff format`, pin Python 3.12.
7. Update `MARKET_DATA_SUMMARY.md`, which currently says "all issues resolved", 84% coverage, and has no known issues. Change it once the items above are fixed.

---

## 6. Resolution

Every finding above is fixed. **112 tests pass on Python 3.12 with 100% line coverage, no warnings, and clean `ruff check` / `ruff format`.**

| ID | Fix |
|---|---|
| C1 | Reads `last_trade.sip_timestamp` (ns → s). Tests build real `TickerSnapshot.from_dict` fixtures. Price falls back to `day.close`, then `prev_day.close`, when there is no last trade (e.g. pre-market). `MASSIVE_API.md` corrected. *(PR #3, fallback added later)* |
| M1 | `create_stream_router` creates a new `APIRouter` on each call. Regression test added. *(PR #3)* |
| M2 | `PriceUpdate.reference_price`, `day_change` and `day_change_percent` added and included in the SSE payload. The baseline is `prev_day.close` for Massive and the starting price for the simulator. *(PR #3)* |
| m1 | `SimulatorDataSource.stop()` clears `_sim`, so nothing writes to the cache afterwards. |
| m2 | New `normalize_ticker()` helper (exported) is used in `start` / `add_ticker` / `remove_ticker` of both sources. `start` also removes duplicates. |
| m3 | `PriceCache.remove()` bumps `version` when a ticker was actually removed. |
| m4 | The poll thread receives a copy of the ticker list, and snapshots for tickers removed mid-poll are discarded. |
| m5 | `timestamp if timestamp is not None else time.time()`. *(PR #3)* |
| m6 | `: ping` heartbeat after 15s of silence. An empty `{}` event is sent when the last ticker is removed. `CancelledError` is now re-raised instead of swallowed. The payload contract is documented in `MARKET_DATA_SUMMARY.md`. |
| m7 | `test_stream.py`: router independence, generator, heartbeat, empty map, and an HTTP endpoint test via `httpx.ASGITransport`. `stream.py` coverage is 100%. |
| n1 | `rich` moved to the `dev` extra. The demo runs with `uv run --extra dev market_data_demo.py`. |
| n2 | Deprecated `conftest.py` event-loop fixture removed (0 warnings). |
| n3 | `ruff format` applied to the whole package and tests. |
| n4 | `backend/.python-version` pins 3.12, and the venv and lockfile were rebuilt on 3.12.15. |
| n5 | `TICKER_PARAMS` copied per ticker. `GBMSimulator` / `SimulatorDataSource` take a `seed` and use one `np.random.Generator` for all randomness. New statistical tests check log-return mean and std, pairwise correlation (0.6 / 0.3), shock sizes, and seeded reproducibility. |

Additional changes: `httpx` was added to the dev extra for ASGI endpoint tests, the simulator loop's exception handling is now tested, and a malformed Massive snapshot is skipped without aborting the rest of the poll.

**Remaining limitation:** the Massive client has not been run against the live API, because no `MASSIVE_API_KEY` is available. Its parsing is tested against the library's real model classes.
