"""Tests for the SSE streaming router and generator."""

import json
from unittest.mock import patch

import httpx
from fastapi import FastAPI

from app.market.cache import PriceCache
from app.market.stream import _generate_events, create_stream_router


class _FakeRequest:
    """Minimal Request stand-in: reports disconnect after N checks."""

    def __init__(self, connected_checks: int) -> None:
        self._remaining = connected_checks
        self.client = None

    async def is_disconnected(self) -> bool:
        self._remaining -= 1
        return self._remaining < 0


class TestStreamRouter:
    """Tests for create_stream_router."""

    def test_each_call_returns_new_router(self):
        """Test routers are independent so each app gets its own cache."""
        r1 = create_stream_router(PriceCache())
        r2 = create_stream_router(PriceCache())
        assert r1 is not r2
        assert [route.path for route in r2.routes] == ["/api/stream/prices"]


class TestGenerateEvents:
    """Tests for the SSE event generator."""

    async def test_yields_retry_then_price_data(self):
        """Test the stream starts with a retry directive followed by prices."""
        cache = PriceCache()
        cache.update("AAPL", 190.00)
        events = [e async for e in _generate_events(cache, _FakeRequest(1), interval=0)]

        assert events[0] == "retry: 1000\n\n"
        assert events[1].startswith("data: ") and events[1].endswith("\n\n")
        payload = json.loads(events[1][len("data: ") :])
        assert payload == {"AAPL": cache.get("AAPL").to_dict()}

    async def test_skips_unchanged_versions(self):
        """Test no duplicate events are sent while the cache is unchanged."""
        cache = PriceCache()
        cache.update("AAPL", 190.00)
        events = [e async for e in _generate_events(cache, _FakeRequest(3), interval=0)]
        assert len([e for e in events if e.startswith("data:")]) == 1

    async def test_empty_cache_sends_no_data(self):
        """Test no data events are sent before any prices exist."""
        events = [e async for e in _generate_events(PriceCache(), _FakeRequest(2), interval=0)]
        assert events == ["retry: 1000\n\n"]

    async def test_heartbeat_when_idle(self):
        """Test a keep-alive comment is sent when no prices change."""
        events = [
            e
            async for e in _generate_events(
                PriceCache(), _FakeRequest(2), interval=0, heartbeat_interval=0
            )
        ]
        assert ": ping\n\n" in events

    async def test_no_heartbeat_while_streaming(self):
        """Test heartbeats are not sent when data was just sent."""
        cache = PriceCache()
        cache.update("AAPL", 190.00)
        events = [
            e
            async for e in _generate_events(
                cache, _FakeRequest(1), interval=0, heartbeat_interval=60
            )
        ]
        assert ": ping\n\n" not in events

    async def test_last_ticker_removal_sends_empty_map(self):
        """Test clients learn that the last ticker was removed."""
        cache = PriceCache()
        cache.update("AAPL", 190.00)
        request = _FakeRequest(2)
        gen = _generate_events(cache, request, interval=0)

        assert await anext(gen) == "retry: 1000\n\n"
        assert json.loads((await anext(gen))[len("data: ") :]) != {}
        cache.remove("AAPL")
        assert await anext(gen) == "data: {}\n\n"

    async def test_endpoint_streams_over_http(self):
        """Test the mounted endpoint returns an event stream with price data."""
        cache = PriceCache()
        cache.update("AAPL", 190.00)
        app = FastAPI()
        app.include_router(create_stream_router(cache))

        with patch("app.market.stream._generate_events", _one_shot_events):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                resp = await client.get("/api/stream/prices")

        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("text/event-stream")
        assert resp.headers["cache-control"] == "no-cache"
        assert '"AAPL"' in resp.text


async def _one_shot_events(price_cache, request):
    """Finite stand-in for the generator so the HTTP response completes."""
    async for event in _generate_events(price_cache, _FakeRequest(1), interval=0):
        yield event
