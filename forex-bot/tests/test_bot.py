"""The bot against a fake MT5 terminal."""
from types import SimpleNamespace as NS

import numpy as np
import pytest

from forexbot.bot import Bot, State
from forexbot.broker import Broker, BrokerError


class FakeMT5:
    ACCOUNT_TRADE_MODE_DEMO = 0
    SYMBOL_TRADE_MODE_FULL = 4
    TIMEFRAME_D1 = 16408
    ORDER_TYPE_BUY = POSITION_TYPE_BUY = 0
    ORDER_TYPE_SELL = POSITION_TYPE_SELL = 1
    ORDER_FILLING_FOK, ORDER_FILLING_IOC, ORDER_FILLING_RETURN = 0, 1, 2
    ORDER_TIME_GTC, TRADE_ACTION_DEAL = 0, 1
    TRADE_RETCODE_DONE, TRADE_RETCODE_DONE_PARTIAL = 10009, 10010

    def __init__(self, names=("EURUSD",)):
        self.symbols = [self.symbol(n) for n in names]
        self.trend = dict.fromkeys(names, 1)
        self.equity, self.spread, self.retcode = 10_000.0, 0.0001, 10009
        self.pos, self.sent = [], []

    @staticmethod
    def symbol(name, **kw):
        return NS(**{**dict(name=name, currency_base=name[:3], currency_profit=name[3:6], trade_mode=4,
                            visible=True, filling_mode=2, trade_tick_size=0.00001, digits=5,
                            volume_step=0.01, volume_min=0.01, volume_max=100.0), **kw})

    def last_error(self): return (-1, "fake")
    def account_info(self): return NS(equity=self.equity, trade_mode=0, login=1, server="Demo")
    def symbols_get(self): return self.symbols
    def symbol_select(self, *_): return True
    def symbol_info(self, name): return next(s for s in self.symbols if s.name == name)
    def positions_get(self): return None if self.pos is None else tuple(self.pos)

    def prices(self, name):
        return 1.1 + self.trend[name] * 0.0002 * np.arange(900)

    def copy_rates_from_pos(self, name, tf, start, count):
        assert start == 1, "must never read the bar still forming"
        close = self.prices(name)
        out = np.zeros(900, dtype=[("time", "i8")] + [(k, "f8") for k in ("open", "high", "low", "close")])
        out["time"] = np.arange(900) * 86400
        out["open"] = out["close"] = close
        out["high"], out["low"] = close + 0.004, close - 0.004
        return out[-count:]

    def symbol_info_tick(self, name):
        bid = self.prices(name)[-1]
        return NS(bid=bid, ask=bid + self.spread)

    def order_calc_profit(self, side, name, lots, a, b):
        return (b - a) * (1 if side == 0 else -1) * 100_000 * lots

    def order_send(self, r):
        self.sent.append(r)
        if self.retcode is None:
            return None
        if self.retcode == 10009:
            if "position" in r:
                self.pos = [p for p in self.pos if p.ticket != r["position"]]
            else:
                self.hold(r["symbol"], r["type"], r["magic"], r["volume"])
        return NS(retcode=self.retcode, comment="")

    def hold(self, name, side, magic, volume=0.1):
        self.pos.append(NS(symbol=name, type=side, magic=magic, volume=volume, ticket=len(self.pos) + 1, sl=1.0))


@pytest.fixture
def make(cfg, tmp_path):
    def build(mt5, trade=True):
        return Bot(Broker(mt5, cfg["bot"]), cfg, State(tmp_path / "s.json"), trade)
    return build


def test_opens_once_with_stop_and_half_percent_risk(make):
    mt5 = FakeMT5()
    bot = make(mt5)
    bot.cycle(); bot.cycle()
    assert len(mt5.sent) == 1
    r = mt5.sent[0]
    risk = (r["price"] - r["sl"]) * 100_000 * r["volume"]
    assert r["type"] == 0 and 45 < risk <= 50 and r["type_filling"] == mt5.ORDER_FILLING_IOC
    mt5.pos = []                  # stopped out: must not re-enter on the same bar, even after a restart
    make(mt5).cycle()
    assert len(mt5.sent) == 1


def test_sell_has_stop_above(make):
    mt5 = FakeMT5(); mt5.trend["EURUSD"] = -1
    make(mt5).cycle()
    assert mt5.sent[0]["type"] == 1 and mt5.sent[0]["sl"] > mt5.sent[0]["price"]


def test_dry_run_sends_nothing(make):
    mt5 = FakeMT5(("EURUSD", "GBPJPY")); mt5.hold("GBPJPY", 1, 5520200)
    make(mt5, trade=False).cycle()
    assert mt5.sent == []


def test_closes_when_trend_reverses(make, cfg):
    mt5 = FakeMT5(); mt5.hold("EURUSD", 1, cfg["bot"]["magic"])  # short in a rising market
    make(mt5).cycle()
    assert mt5.sent[0]["position"] == 1 and mt5.sent[0]["type"] == 0


def test_leaves_manual_trades_alone(make):
    mt5 = FakeMT5(); mt5.hold("EURUSD", 1, 0)
    make(mt5).cycle()
    assert mt5.sent == []


def test_failed_position_read_never_trades(make):
    mt5 = FakeMT5(); mt5.pos = None
    with pytest.raises(BrokerError):
        make(mt5).cycle()
    assert mt5.sent == []


def test_wide_spread_blocks_then_retries(make):
    mt5 = FakeMT5(); mt5.spread = 0.005
    bot = make(mt5); bot.cycle()
    assert mt5.sent == []
    mt5.spread = 0.0001; bot.cycle()
    assert len(mt5.sent) == 1


@pytest.mark.parametrize("retcode,attempts", [(10018, 2), (None, 1), (10012, 1), (10019, 1)])
def test_retries_only_when_surely_not_filled(make, retcode, attempts):
    mt5 = FakeMT5(); mt5.retcode = retcode
    bot = make(mt5); bot.cycle(); bot.cycle()
    assert len(mt5.sent) == attempts


def test_limits_same_currency(make):
    mt5 = FakeMT5(("EURUSD", "GBPUSD", "AUDUSD", "NZDUSD"))
    make(mt5).cycle()
    assert len(mt5.sent) == 2


def test_drawdown_halts_entries_but_still_closes(make, cfg):
    mt5 = FakeMT5(("EURUSD", "GBPJPY")); mt5.hold("GBPJPY", 1, cfg["bot"]["magic"])
    bot = make(mt5); bot.state.data["peak"] = 20_000
    bot.cycle()
    assert [r["symbol"] for r in mt5.sent] == ["GBPJPY"]


def test_universe_finds_suffixes_and_drops_non_forex(cfg):
    mt5 = FakeMT5(())
    S = FakeMT5.symbol
    mt5.symbols = [S("EURUSD.r"), S("EURUSD.raw", visible=False), S("USDTHB"), S("XAUUSD"), S("BTCUSD"),
                   S("USDRUB", trade_mode=3), S("US500", currency_base="USD", currency_profit="USD")]
    broker = Broker(mt5, cfg["bot"])
    assert [m.name for m in broker.markets(cfg["universe"])] == ["EURUSD.r", "USDTHB"]
    cfg["universe"]["include_metals"] = True
    assert "XAUUSD" in [m.name for m in broker.markets(cfg["universe"])]
