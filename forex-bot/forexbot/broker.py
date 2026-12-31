"""The only module that talks to MetaTrader 5."""
from dataclasses import dataclass
import math

import pandas as pd

FIAT = set(
    "USD EUR GBP JPY CHF AUD NZD CAD SEK NOK DKK PLN CZK HUF RON TRY ZAR MXN BRL CLP COP "
    "SGD HKD CNH CNY THB INR IDR KRW TWD PHP MYR ILS RUB SAR AED".split()
)
METALS = {"XAU", "XAG"}


class BrokerError(RuntimeError):
    pass


@dataclass
class Market:
    name: str
    base: str
    quote: str


class Broker:
    def __init__(self, mt5, bot_cfg: dict):
        self.mt5, self.cfg = mt5, bot_cfg

    def _need(self, value, what):
        # MT5 reports failure as None. Treating that as "no positions" would double up trades.
        if value is None:
            raise BrokerError(f"{what}: {self.mt5.last_error()}")
        return value

    def connect(self):
        if not self.mt5.initialize():
            raise BrokerError(f"เชื่อมต่อ MT5 ไม่ได้ (เปิดโปรแกรมและล็อกอินหรือยัง): {self.mt5.last_error()}")
        return self.account()

    def account(self):
        return self._need(self.mt5.account_info(), "account_info")

    def is_demo(self) -> bool:
        return self.account().trade_mode == self.mt5.ACCOUNT_TRADE_MODE_DEMO

    def trading_enabled(self) -> bool:
        terminal = self._need(self.mt5.terminal_info(), "terminal_info")
        account = self.account()
        return bool(terminal.connected and terminal.trade_allowed and account.trade_allowed and account.trade_expert)

    def markets(self, universe: dict) -> list[Market]:
        """Every fully tradable pair; one symbol per pair if the broker lists variants."""
        allowed = FIAT | (METALS if universe["include_metals"] else set())
        excluded = set(universe["exclude"])
        best = {}
        for s in self._need(self.mt5.symbols_get(), "symbols_get"):
            base, quote = s.currency_base, s.currency_profit
            if s.trade_mode != self.mt5.SYMBOL_TRADE_MODE_FULL or base == quote:
                continue
            if base not in allowed or quote not in FIAT or not s.name.upper().startswith(base + quote):
                continue
            if base + quote in excluded or s.name in excluded:
                continue
            rank = (not s.visible, len(s.name), s.name)
            if (base, quote) not in best or rank < best[base, quote][0]:
                best[base, quote] = rank, Market(s.name, base, quote)
        return sorted((m for _, m in best.values()), key=lambda m: m.name)

    def bars(self, name: str, timeframe: str, count: int) -> pd.DataFrame | None:
        """Closed bars only (position 0 is the bar still forming)."""
        self.mt5.symbol_select(name, True)
        rates = self.mt5.copy_rates_from_pos(name, getattr(self.mt5, f"TIMEFRAME_{timeframe}"), 1, count)
        if rates is None or len(rates) == 0:
            return None
        frame = pd.DataFrame(rates)
        frame.index = pd.to_datetime(frame["time"], unit="s")
        return frame[["open", "high", "low", "close"]]

    def quote(self, name: str):
        tick = self.mt5.symbol_info_tick(name)
        return tick if tick is not None and tick.bid > 0 and tick.ask >= tick.bid else None

    def info(self, name: str):
        return self._need(self.mt5.symbol_info(name), f"symbol_info {name}")

    def positions(self):
        return list(self._need(self.mt5.positions_get(), "positions_get"))

    def loss_per_lot(self, name, direction, price, stop) -> float:
        side = self.mt5.ORDER_TYPE_BUY if direction > 0 else self.mt5.ORDER_TYPE_SELL
        return -self._need(self.mt5.order_calc_profit(side, name, 1.0, price, stop), f"order_calc_profit {name}")

    def _filling(self, info):
        # symbol_info.filling_mode is a bit mask: 1 = FOK, 2 = IOC
        if info.filling_mode & 2:
            return self.mt5.ORDER_FILLING_IOC
        if info.filling_mode & 1:
            return self.mt5.ORDER_FILLING_FOK
        return self.mt5.ORDER_FILLING_RETURN

    def _send(self, request) -> tuple[bool, str]:
        result = self.mt5.order_send(request)
        if result is None:
            return False, f"ไม่ทราบผล: {self.mt5.last_error()}"
        ok = result.retcode in (self.mt5.TRADE_RETCODE_DONE, self.mt5.TRADE_RETCODE_DONE_PARTIAL)
        return ok, f"{result.retcode} {result.comment}"

    def open(self, name, direction, lots, price, stop) -> tuple[bool, str]:
        info = self.info(name)
        # Round the stop towards the entry so that rounding never adds risk.
        ticks = stop / info.trade_tick_size
        ticks = math.ceil(ticks - 1e-9) if direction > 0 else math.floor(ticks + 1e-9)
        return self._send({
            "action": self.mt5.TRADE_ACTION_DEAL, "symbol": name, "volume": lots,
            "type": self.mt5.ORDER_TYPE_BUY if direction > 0 else self.mt5.ORDER_TYPE_SELL,
            "price": price, "sl": round(ticks * info.trade_tick_size, info.digits),
            "deviation": self.cfg["deviation_points"], "magic": self.cfg["magic"], "comment": "forexbot",
            "type_time": self.mt5.ORDER_TIME_GTC, "type_filling": self._filling(info),
        })

    def close(self, position) -> tuple[bool, str]:
        tick = self.quote(position.symbol)
        if tick is None:
            return False, "ไม่มีราคา"
        is_buy = position.type == self.mt5.POSITION_TYPE_BUY
        return self._send({
            "action": self.mt5.TRADE_ACTION_DEAL, "symbol": position.symbol, "volume": position.volume,
            "type": self.mt5.ORDER_TYPE_SELL if is_buy else self.mt5.ORDER_TYPE_BUY,
            "position": position.ticket, "price": tick.bid if is_buy else tick.ask,
            "deviation": self.cfg["deviation_points"], "magic": self.cfg["magic"], "comment": "forexbot exit",
            "type_time": self.mt5.ORDER_TIME_GTC, "type_filling": self._filling(self.info(position.symbol)),
        })
