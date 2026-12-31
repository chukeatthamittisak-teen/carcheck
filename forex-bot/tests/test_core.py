import numpy as np
import pandas as pd
import pytest

from forexbot import backtest
from forexbot.risk import exposure_ok, lots_for_risk, update_guard
from forexbot.strategy import indicators


def flat_bars(prices):
    index = pd.date_range("2020-01-01", periods=len(prices))
    return pd.DataFrame({k: prices for k in ("open", "high", "low", "close")}, index=index, dtype=float)


def test_signals_never_change_when_future_bars_arrive(cfg):
    rng = np.random.default_rng(1)
    bars = flat_bars(np.exp(np.cumsum(rng.normal(0, 0.01, 600))))
    full = indicators(bars, cfg["strategy"])
    assert (full["entry"] != 0).any()
    for cut in (300, 450, 599):
        pd.testing.assert_frame_equal(indicators(bars.iloc[:cut], cfg["strategy"]), full.iloc[:cut])


def test_lots_round_down_and_skip_when_account_too_small():
    assert lots_for_risk(50, 300, 0.01, 0.01, 100) == 0.16
    assert lots_for_risk(1, 300, 0.01, 0.01, 100) == 0
    assert lots_for_risk(1e9, 300, 0.01, 0.01, 100) == 100
    assert lots_for_risk(50, 0, 0.01, 0.01, 100) == 0


def test_currency_exposure_counts_both_legs(cfg):
    held = [("EUR", "USD", 1), ("USD", "JPY", -1)]  # short USD twice
    assert not exposure_ok(held, "GBP", "USD", 1, cfg["risk"])
    assert exposure_ok(held, "GBP", "USD", -1, cfg["risk"])
    assert exposure_ok(held, "AUD", "CAD", 1, cfg["risk"])


def test_guard_daily_block_clears_next_day_but_halt_does_not(cfg):
    state = {}
    assert update_guard(state, "d1", 1000, cfg["risk"]) is None
    assert update_guard(state, "d1", 969, cfg["risk"])
    assert update_guard(state, "d1", 999, cfg["risk"])  # stays blocked for the day
    assert update_guard(state, "d2", 999, cfg["risk"]) is None
    assert update_guard(state, "d3", 849, cfg["risk"])
    assert update_guard(state, "d4", 2000, cfg["risk"])


def test_backtest_books_exact_result(cfg):
    cfg["strategy"].update(entry_bars=3, exit_bars=2, ema_bars=3, atr_bars=2, stop_atr=3.0)
    cfg["backtest"].update(cost=0, swap_per_year=0)
    # Breaks out at 101 (bar 5) -> filled at 102 (bar 6); falls to 103 (bar 9) -> filled at 102.5 (bar 10)
    bars = flat_bars([100, 100, 100, 100, 100, 101, 102, 104, 105, 103, 102.5, 102.5])
    curve, trades = backtest.run({("EUR", "USD"): bars}, cfg)
    # ATR at the signal = (0 + 1) / 2, stop distance 1.5, profit 0.5
    assert trades.r.iloc[0] == pytest.approx(0.5 / 1.5)
    assert curve.iloc[-1] == pytest.approx(1 + 0.005 * trades.r.sum())
    cfg["backtest"]["cost"] = 0.001
    _, costly = backtest.run({("EUR", "USD"): bars}, cfg)
    assert costly.r.iloc[0] == pytest.approx((0.5 - 0.102) / 1.5)


def test_backtest_gap_through_stop_fills_at_gap_price(cfg):
    cfg["strategy"].update(entry_bars=3, exit_bars=2, ema_bars=3, atr_bars=2)
    cfg["backtest"].update(cost=0, swap_per_year=0)
    _, trades = backtest.run({("EUR", "USD"): flat_bars([100] * 5 + [101, 102, 96, 96])}, cfg)
    assert trades.r.iloc[0] == pytest.approx(-6 / 1.5)
