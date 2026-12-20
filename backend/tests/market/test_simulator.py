"""Tests for GBMSimulator."""

import math

import numpy as np
import pytest

from app.market.seed_prices import SEED_PRICES, TICKER_PARAMS
from app.market.simulator import GBMSimulator


class TestGBMSimulator:
    """Unit tests for the GBM price simulator."""

    def test_step_returns_all_tickers(self):
        """Test that step() returns prices for all tickers."""
        sim = GBMSimulator(tickers=["AAPL", "GOOGL"])
        result = sim.step()
        assert set(result.keys()) == {"AAPL", "GOOGL"}

    def test_prices_are_positive(self):
        """GBM prices can never go negative (exp() is always positive)."""
        sim = GBMSimulator(tickers=["AAPL"])
        for _ in range(10_000):
            prices = sim.step()
            assert prices["AAPL"] > 0

    def test_initial_prices_match_seeds(self):
        """Test that initial prices match seed prices."""
        sim = GBMSimulator(tickers=["AAPL"])
        # Before any step, price should be the seed price
        assert sim.get_price("AAPL") == SEED_PRICES["AAPL"]

    def test_add_ticker(self):
        """Test adding a ticker dynamically."""
        sim = GBMSimulator(tickers=["AAPL"])
        sim.add_ticker("TSLA")
        result = sim.step()
        assert "TSLA" in result

    def test_remove_ticker(self):
        """Test removing a ticker."""
        sim = GBMSimulator(tickers=["AAPL", "GOOGL"])
        sim.remove_ticker("GOOGL")
        result = sim.step()
        assert "GOOGL" not in result
        assert "AAPL" in result

    def test_add_duplicate_is_noop(self):
        """Test that adding a duplicate ticker is a no-op."""
        sim = GBMSimulator(tickers=["AAPL"])
        sim.add_ticker("AAPL")
        assert len(sim._tickers) == 1

    def test_remove_nonexistent_is_noop(self):
        """Test that removing a non-existent ticker is a no-op."""
        sim = GBMSimulator(tickers=["AAPL"])
        sim.remove_ticker("NOPE")  # Should not raise

    def test_unknown_ticker_gets_random_seed_price(self):
        """Test that unknown tickers get random seed prices."""
        sim = GBMSimulator(tickers=["ZZZZ"])
        price = sim.get_price("ZZZZ")
        assert price is not None
        assert 50.0 <= price <= 300.0

    def test_empty_step(self):
        """Test stepping with no tickers."""
        sim = GBMSimulator(tickers=[])
        result = sim.step()
        assert result == {}

    def test_prices_change_over_time(self):
        """After many steps, prices should have drifted from their seeds."""
        sim = GBMSimulator(tickers=["AAPL"])
        initial_price = sim.get_price("AAPL")

        for _ in range(1000):
            sim.step()

        final_price = sim.get_price("AAPL")
        # Price should have changed (extremely unlikely to be exactly the seed)
        assert final_price != initial_price

    def test_cholesky_rebuilds_on_add(self):
        """Test that Cholesky matrix is rebuilt when tickers are added."""
        sim = GBMSimulator(tickers=["AAPL"])
        assert sim._cholesky is None  # Only 1 ticker, no correlation matrix
        sim.add_ticker("GOOGL")
        assert sim._cholesky is not None  # Now 2 tickers, matrix exists

    def test_cholesky_none_with_one_ticker(self):
        """Test that Cholesky is None with only one ticker."""
        sim = GBMSimulator(tickers=["AAPL"])
        assert sim._cholesky is None

    def test_get_price_returns_none_for_unknown(self):
        """Test that get_price returns None for unknown ticker."""
        sim = GBMSimulator(tickers=["AAPL"])
        assert sim.get_price("UNKNOWN") is None

    def test_pairwise_correlation_tech_stocks(self):
        """Test that tech stocks have high correlation."""
        corr = GBMSimulator._pairwise_correlation("AAPL", "GOOGL")
        assert corr == 0.6

    def test_pairwise_correlation_finance_stocks(self):
        """Test that finance stocks have moderate correlation."""
        corr = GBMSimulator._pairwise_correlation("JPM", "V")
        assert corr == 0.5

    def test_pairwise_correlation_tsla(self):
        """Test that TSLA has lower correlation with everything."""
        corr = GBMSimulator._pairwise_correlation("TSLA", "AAPL")
        assert corr == 0.3
        corr = GBMSimulator._pairwise_correlation("TSLA", "JPM")
        assert corr == 0.3

    def test_pairwise_correlation_cross_sector(self):
        """Test cross-sector correlation."""
        corr = GBMSimulator._pairwise_correlation("AAPL", "JPM")
        assert corr == 0.3

    def test_default_dt_is_reasonable(self):
        """Test that default dt is a reasonable small value."""
        assert 0 < GBMSimulator.DEFAULT_DT < 0.0001

    def test_prices_rounded_to_two_decimals(self):
        """Test that prices are rounded to 2 decimal places."""
        sim = GBMSimulator(tickers=["AAPL"])
        result = sim.step()
        price_str = str(result["AAPL"])
        # Check that we have at most 2 decimal places
        if "." in price_str:
            decimal_part = price_str.split(".")[1]
            assert len(decimal_part) <= 2

    def test_seed_makes_runs_reproducible(self):
        """Test that the same seed produces identical price paths, including events."""
        a = GBMSimulator(tickers=["AAPL", "ZZZZ"], event_probability=0.5, seed=42)
        b = GBMSimulator(tickers=["AAPL", "ZZZZ"], event_probability=0.5, seed=42)
        assert [a.step() for _ in range(50)] == [b.step() for _ in range(50)]

    def test_different_seeds_differ(self):
        """Test that different seeds produce different paths."""
        a = GBMSimulator(tickers=["AAPL"], seed=1)
        b = GBMSimulator(tickers=["AAPL"], seed=2)
        assert [a.step() for _ in range(20)] != [b.step() for _ in range(20)]

    def test_gbm_log_return_statistics(self):
        """Log returns should have mean (mu - sigma^2/2)*dt and std sigma*sqrt(dt)."""
        dt = 1 / 252  # Daily steps so the drift is measurable
        sim = GBMSimulator(tickers=["AAPL"], dt=dt, event_probability=0.0, seed=7)
        sigma, mu = 0.22, 0.05
        n = 20_000
        log_returns = np.empty(n)
        prev = sim.get_price("AAPL")
        for i in range(n):
            sim.step()
            cur = sim.get_price("AAPL")
            log_returns[i] = math.log(cur / prev)
            prev = cur

        expected_std = sigma * math.sqrt(dt)
        expected_mean = (mu - 0.5 * sigma**2) * dt
        assert log_returns.std() == pytest.approx(expected_std, rel=0.03)
        # Standard error of the mean is std/sqrt(n); allow 4 standard errors
        assert abs(log_returns.mean() - expected_mean) < 4 * expected_std / math.sqrt(n)

    def test_correlated_moves(self):
        """Tech pairs should show ~0.6 correlation of log returns; TSLA ~0.3."""
        sim = GBMSimulator(tickers=["AAPL", "MSFT", "TSLA"], event_probability=0.0, seed=3)
        n = 20_000
        rets = np.empty((n, 3))
        prev = np.array([sim.get_price(t) for t in ["AAPL", "MSFT", "TSLA"]])
        for i in range(n):
            sim.step()
            cur = np.array([sim.get_price(t) for t in ["AAPL", "MSFT", "TSLA"]])
            rets[i] = np.log(cur / prev)
            prev = cur
        corr = np.corrcoef(rets.T)
        assert corr[0, 1] == pytest.approx(0.6, abs=0.03)
        assert corr[0, 2] == pytest.approx(0.3, abs=0.03)

    def test_events_apply_shock(self):
        """With event probability 1, every tick includes a 2-5% shock."""
        sim = GBMSimulator(tickers=["AAPL"], event_probability=1.0, seed=0)
        before = sim.get_price("AAPL")
        sim.step()
        move = abs(sim.get_price("AAPL") / before - 1)
        assert 0.019 < move < 0.051

    def test_ticker_params_not_shared(self):
        """Mutating one simulator's params must not leak into the module constants."""
        sim = GBMSimulator(tickers=["AAPL"])
        sim._params["AAPL"]["sigma"] = 9.9
        assert TICKER_PARAMS["AAPL"]["sigma"] == 0.22

    def test_large_ticker_set_cholesky(self):
        """Cholesky must succeed for many mixed known/unknown tickers."""
        tickers = list(SEED_PRICES) + [f"T{i}" for i in range(40)]
        sim = GBMSimulator(tickers=tickers, seed=0)
        assert len(sim.step()) == len(tickers)

    def test_duplicate_tickers_in_constructor(self):
        """Test that duplicate initial tickers are tracked once."""
        sim = GBMSimulator(tickers=["AAPL", "AAPL", "MSFT"])
        assert sim.get_tickers() == ["AAPL", "MSFT"]
