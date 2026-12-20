"""Tests for MassiveDataSource (mocked)."""

import asyncio
from unittest.mock import MagicMock, patch

import pytest
from massive.rest.models import SnapshotMarketType, TickerSnapshot

from app.market.cache import PriceCache
from app.market.massive_client import MassiveDataSource


def _make_snapshot(
    ticker: str, price: float, timestamp_ns: int, prev_close: float | None = None
) -> TickerSnapshot:
    """Build a real Massive snapshot from raw API JSON (catches model field drift)."""
    raw = {"ticker": ticker, "lastTrade": {"p": price, "t": timestamp_ns, "s": 100}}
    if prev_close is not None:
        raw["prevDay"] = {"c": prev_close}
    return TickerSnapshot.from_dict(raw)


@pytest.mark.asyncio
class TestMassiveDataSource:
    """Unit tests for MassiveDataSource with mocked API."""

    async def test_poll_updates_cache(self):
        """Test that polling updates the cache."""
        cache = PriceCache()
        source = MassiveDataSource(
            api_key="test-key",
            price_cache=cache,
            poll_interval=60.0,  # Long interval so the loop doesn't auto-poll
        )
        source._tickers = ["AAPL", "GOOGL"]
        source._client = MagicMock()  # Satisfy the _poll_once guard

        mock_snapshots = [
            _make_snapshot("AAPL", 190.50, 1707580800000000000),
            _make_snapshot("GOOGL", 175.25, 1707580800000000000),
        ]

        with patch.object(source, "_fetch_snapshots", return_value=mock_snapshots):
            await source._poll_once()

        assert cache.get_price("AAPL") == 190.50
        assert cache.get_price("GOOGL") == 175.25

    async def test_malformed_snapshot_skipped(self):
        """Test that malformed snapshots are skipped gracefully."""
        cache = PriceCache()
        source = MassiveDataSource(
            api_key="test-key",
            price_cache=cache,
            poll_interval=60.0,
        )
        source._tickers = ["AAPL", "BAD"]
        source._client = MagicMock()  # Satisfy the _poll_once guard

        good_snap = _make_snapshot("AAPL", 190.50, 1707580800000000000)
        bad_snap = TickerSnapshot.from_dict({"ticker": "BAD"})  # No lastTrade

        with patch.object(source, "_fetch_snapshots", return_value=[good_snap, bad_snap]):
            await source._poll_once()

        # Good ticker processed, bad one skipped
        assert cache.get_price("AAPL") == 190.50
        assert cache.get_price("BAD") is None

    async def test_api_error_does_not_crash(self):
        """Test that API errors don't crash the poller."""
        cache = PriceCache()
        source = MassiveDataSource(
            api_key="test-key",
            price_cache=cache,
            poll_interval=60.0,
        )
        source._tickers = ["AAPL"]
        source._client = MagicMock()  # Satisfy the _poll_once guard

        with patch.object(source, "_fetch_snapshots", side_effect=Exception("network error")):
            await source._poll_once()  # Should not raise

        assert cache.get_price("AAPL") is None  # No update happened

    async def test_timestamp_conversion(self):
        """Test that SIP timestamps are converted from nanoseconds to seconds."""
        cache = PriceCache()
        source = MassiveDataSource(
            api_key="test-key",
            price_cache=cache,
            poll_interval=60.0,
        )
        source._tickers = ["AAPL"]
        source._client = MagicMock()  # Satisfy the _poll_once guard

        mock_snapshots = [_make_snapshot("AAPL", 190.50, 1707580800000000000)]

        with patch.object(source, "_fetch_snapshots", return_value=mock_snapshots):
            await source._poll_once()

        update = cache.get("AAPL")
        assert update is not None
        assert update.timestamp == 1707580800.0  # Converted to seconds

    async def test_prev_close_sets_reference_price(self):
        """Test that the previous day's close is the daily change baseline."""
        cache = PriceCache()
        source = MassiveDataSource(api_key="test-key", price_cache=cache, poll_interval=60.0)
        source._tickers = ["AAPL"]
        source._client = MagicMock()

        mock_snapshots = [_make_snapshot("AAPL", 198.00, 1707580800000000000, prev_close=200.00)]

        with patch.object(source, "_fetch_snapshots", return_value=mock_snapshots):
            await source._poll_once()

        update = cache.get("AAPL")
        assert update.reference_price == 200.00
        assert update.day_change_percent == -1.0

    async def test_missing_prev_day_uses_first_price(self):
        """Test that without a previous close the first price is the baseline."""
        cache = PriceCache()
        source = MassiveDataSource(api_key="test-key", price_cache=cache, poll_interval=60.0)
        source._tickers = ["AAPL"]
        source._client = MagicMock()

        with patch.object(
            source, "_fetch_snapshots", return_value=[_make_snapshot("AAPL", 190.50, 1)]
        ):
            await source._poll_once()

        assert cache.get("AAPL").reference_price == 190.50

    async def test_add_ticker(self):
        """Test adding a ticker."""
        cache = PriceCache()
        source = MassiveDataSource(api_key="test-key", price_cache=cache)

        await source.add_ticker("AAPL")
        assert "AAPL" in source.get_tickers()

    async def test_add_ticker_uppercase_normalization(self):
        """Test that tickers are normalized to uppercase."""
        cache = PriceCache()
        source = MassiveDataSource(api_key="test-key", price_cache=cache)

        await source.add_ticker("aapl")
        assert "AAPL" in source.get_tickers()

    async def test_add_ticker_strips_whitespace(self):
        """Test that ticker whitespace is stripped."""
        cache = PriceCache()
        source = MassiveDataSource(api_key="test-key", price_cache=cache)

        await source.add_ticker("  AAPL  ")
        assert "AAPL" in source.get_tickers()

    async def test_remove_ticker(self):
        """Test removing a ticker."""
        cache = PriceCache()
        source = MassiveDataSource(api_key="test-key", price_cache=cache)
        source._tickers = ["AAPL", "GOOGL"]
        cache.update("AAPL", 190.00)

        await source.remove_ticker("AAPL")
        assert "AAPL" not in source.get_tickers()
        assert cache.get("AAPL") is None

    async def test_get_tickers(self):
        """Test getting the list of active tickers."""
        cache = PriceCache()
        source = MassiveDataSource(api_key="test-key", price_cache=cache)
        source._tickers = ["AAPL", "GOOGL"]

        tickers = source.get_tickers()
        assert tickers == ["AAPL", "GOOGL"]

    async def test_empty_tickers_skips_poll(self):
        """Test that polling is skipped when there are no tickers."""
        cache = PriceCache()
        source = MassiveDataSource(api_key="test-key", price_cache=cache)
        source._tickers = []

        # Should not call _fetch_snapshots
        with patch.object(source, "_fetch_snapshots") as mock_fetch:
            await source._poll_once()
            mock_fetch.assert_not_called()

    async def test_stop_is_idempotent(self):
        """Test that stop() can be called multiple times."""
        cache = PriceCache()
        source = MassiveDataSource(api_key="test-key", price_cache=cache)

        await source.stop()
        await source.stop()  # Should not raise

    async def test_stop_cancels_task(self):
        """Test that stop() cancels the polling task."""
        cache = PriceCache()
        source = MassiveDataSource(api_key="test-key", price_cache=cache, poll_interval=10.0)

        # Mock the client and start
        with patch("app.market.massive_client.RESTClient"):
            with patch.object(source, "_fetch_snapshots", return_value=[]):
                await source.start(["AAPL"])

        # Verify task is running
        assert source._task is not None
        assert not source._task.done()

        # Stop and verify task is cancelled
        await source.stop()
        assert source._task is None

    async def test_start_immediate_poll(self):
        """Test that start() does an immediate poll before starting the loop."""
        cache = PriceCache()
        source = MassiveDataSource(api_key="test-key", price_cache=cache, poll_interval=60.0)

        mock_snapshots = [_make_snapshot("AAPL", 190.50, 1707580800000000000)]

        with patch("app.market.massive_client.RESTClient"):
            with patch.object(source, "_fetch_snapshots", return_value=mock_snapshots):
                await source.start(["AAPL"])

        # Cache should have data immediately from the first poll
        assert cache.get_price("AAPL") == 190.50

        await source.stop()

    async def test_start_normalizes_and_dedupes(self):
        """Test that start() normalizes ticker case and removes duplicates."""
        cache = PriceCache()
        source = MassiveDataSource(api_key="test-key", price_cache=cache, poll_interval=60.0)

        with patch("app.market.massive_client.RESTClient"):
            with patch.object(source, "_fetch_snapshots", return_value=[]):
                await source.start(["aapl", " AAPL", "msft"])

        assert source.get_tickers() == ["AAPL", "MSFT"]
        await source.stop()

    async def test_fetch_receives_ticker_copy(self):
        """Test that the worker thread gets a copy, not the live ticker list."""
        cache = PriceCache()
        source = MassiveDataSource(api_key="test-key", price_cache=cache)
        source._tickers = ["AAPL"]
        source._client = MagicMock()

        with patch.object(source, "_fetch_snapshots", return_value=[]) as mock_fetch:
            await source._poll_once()

        (passed,) = mock_fetch.call_args.args
        assert passed == ["AAPL"]
        assert passed is not source._tickers

    async def test_ticker_removed_during_poll_not_readded(self):
        """Test that a snapshot for a ticker removed mid-poll is discarded."""
        cache = PriceCache()
        source = MassiveDataSource(api_key="test-key", price_cache=cache)
        source._tickers = ["AAPL", "GOOGL"]
        source._client = MagicMock()

        def fetch_while_removing(tickers):
            # Simulate remove_ticker("GOOGL") running while the request is in flight
            source._tickers = ["AAPL"]
            return [
                _make_snapshot("AAPL", 190.50, 1707580800000000000),
                _make_snapshot("GOOGL", 175.25, 1707580800000000000),
            ]

        with patch.object(source, "_fetch_snapshots", side_effect=fetch_while_removing):
            await source._poll_once()

        assert cache.get_price("AAPL") == 190.50
        assert "GOOGL" not in cache

    async def test_falls_back_to_day_close(self):
        """Test that a snapshot with no last trade uses today's close."""
        cache = PriceCache()
        source = MassiveDataSource(api_key="test-key", price_cache=cache)
        source._tickers = ["AAPL"]
        source._client = MagicMock()

        snap = TickerSnapshot.from_dict(
            {
                "ticker": "AAPL",
                "day": {"c": 191.00},
                "prevDay": {"c": 190.00},
                "updated": 1707580800000000000,
            }
        )
        with patch.object(source, "_fetch_snapshots", return_value=[snap]):
            await source._poll_once()

        update = cache.get("AAPL")
        assert update.price == 191.00
        assert update.reference_price == 190.00
        assert update.timestamp == 1707580800.0

    async def test_falls_back_to_prev_close(self):
        """Test that pre-market snapshots (only a previous close) still give a price."""
        cache = PriceCache()
        source = MassiveDataSource(api_key="test-key", price_cache=cache)
        source._tickers = ["AAPL"]
        source._client = MagicMock()

        snap = TickerSnapshot.from_dict({"ticker": "AAPL", "prevDay": {"c": 190.00}})
        with patch.object(source, "_fetch_snapshots", return_value=[snap]):
            await source._poll_once()

        update = cache.get("AAPL")
        assert update.price == 190.00
        assert update.day_change == 0.0

    async def test_poll_loop_polls_repeatedly(self):
        """Test that the background loop keeps polling on its interval."""
        cache = PriceCache()
        source = MassiveDataSource(api_key="test-key", price_cache=cache, poll_interval=0.01)

        with patch("app.market.massive_client.RESTClient"):
            with patch.object(source, "_fetch_snapshots", return_value=[]) as mock_fetch:
                await source.start(["AAPL"])
                await asyncio.sleep(0.05)
                await source.stop()

        assert mock_fetch.call_count >= 3

    async def test_fetch_snapshots_calls_client(self):
        """Test that _fetch_snapshots requests stock snapshots for the given tickers."""
        source = MassiveDataSource(api_key="test-key", price_cache=PriceCache())
        source._client = MagicMock()
        source._fetch_snapshots(["AAPL", "MSFT"])
        source._client.get_snapshot_all.assert_called_once_with(
            market_type=SnapshotMarketType.STOCKS, tickers=["AAPL", "MSFT"]
        )

    async def test_malformed_snapshot_does_not_abort_poll(self):
        """Test that an unexpected snapshot shape is skipped, not fatal to the poll."""
        cache = PriceCache()
        source = MassiveDataSource(api_key="test-key", price_cache=cache)
        source._tickers = ["AAPL", "BAD"]
        source._client = MagicMock()

        bad = MagicMock(ticker="BAD", last_trade="not-a-trade")  # .price -> AttributeError
        good = _make_snapshot("AAPL", 190.50, 1707580800000000000)
        with patch.object(source, "_fetch_snapshots", return_value=[bad, good]):
            await source._poll_once()

        assert cache.get_price("AAPL") == 190.50
        assert "BAD" not in cache
