"""One cycle = close what must close, then open what may open."""
import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path

from .risk import exposure_ok, lots_for_risk, update_guard
from .strategy import bars_needed, indicators

log = logging.getLogger("forexbot")


class State:
    """Survives restarts: which bar each pair last entered on, equity peak, halt flag."""

    def __init__(self, path: Path):
        self.path = path
        self.data = json.loads(path.read_text("utf-8")) if path.exists() else {}

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=1), "utf-8")
        os.replace(tmp, self.path)


class Bot:
    def __init__(self, broker, cfg: dict, state: State, trade: bool):
        self.broker, self.cfg, self.state, self.trade = broker, cfg, state, trade
        self.said = set()

    def say_once(self, key, message, *args):
        """A signal lasts a whole bar and the loop runs every minute: log each fact once."""
        if key not in self.said:
            self.said.add(key)
            log.info(message, *args)

    def cycle(self):
        cfg, broker = self.cfg, self.broker
        magic = cfg["bot"]["magic"]
        equity = broker.account().equity
        blocked = update_guard(
            self.state.data, datetime.now(timezone.utc).date().isoformat(), equity, cfg["risk"])
        self.state.save()

        markets = broker.markets(cfg["universe"])
        positions = broker.positions()
        mine = {p.symbol: p for p in positions if p.magic == magic}
        names = {m.name for m in markets} | set(mine)
        signals = {}
        for name in sorted(names):
            bars = broker.bars(name, cfg["strategy"]["timeframe"], bars_needed(cfg["strategy"]))
            if bars is not None:
                signals[name] = (bars.index[-1].isoformat(), indicators(bars, cfg["strategy"]).iloc[-1])

        for name, position in mine.items():
            if not position.sl:
                self.say_once(("nosl", position.ticket), "เตือน: %s ไม่มี stop loss ให้เข้าไปตั้งใน MT5", name)
            if name not in signals:
                continue
            bar, sig = signals[name]
            is_buy = position.type == broker.mt5.POSITION_TYPE_BUY
            if sig["exit_long"] if is_buy else sig["exit_short"]:
                if self.trade:
                    ok, detail = broker.close(position)
                    log.log(logging.INFO if ok else logging.WARNING, "ปิด %s: %s", name, detail)
                else:
                    self.say_once(("exit", name, bar), "[ทดลอง] จะปิด %s", name)

        if blocked:
            self.say_once(("blocked", self.state.data["day"], blocked), "%s", blocked)
            return

        # Re-read after closing: a rejected close still counts against the limits.
        positions = broker.positions()
        busy = {p.symbol for p in positions}  # includes manual trades: never mix with them
        by_name = {m.name: m for m in markets}
        held = []
        for p in positions:
            if p.magic == magic:
                m = by_name.get(p.symbol)
                base, quote = (m.base, m.quote) if m else (p.symbol[:3], p.symbol[3:6])
                held.append((base, quote, 1 if p.type == broker.mt5.POSITION_TYPE_BUY else -1))

        entered = self.state.data.setdefault("entered", {})
        candidates = []
        for m in markets:
            if m.name not in signals or m.name in busy:
                continue
            bar, sig = signals[m.name]
            if sig["entry"] == 0 or not sig["atr"] > 0 or entered.get(m.name) == bar:
                continue
            tick = broker.quote(m.name)
            if tick is None:
                continue
            spread = (tick.ask - tick.bid) / sig["atr"]
            if spread > cfg["universe"]["max_spread_atr"]:
                self.say_once(("spread", m.name, bar), "ข้าม %s: สเปรดกว้าง %.1f%% ของ ATR (จะลองใหม่)",
                              m.name, spread * 100)
                continue
            candidates.append((spread, m, bar, sig, tick))

        for _, m, bar, sig, tick in sorted(candidates, key=lambda c: (c[0], c[1].name)):  # cheapest first
            direction = int(sig["entry"])
            if not exposure_ok(held, m.base, m.quote, direction, cfg["risk"]):
                self.say_once(("limit", m.name, bar), "ข้าม %s: เต็มเพดานจำนวนไม้หรือสกุลเงิน", m.name)
                continue
            price = tick.ask if direction > 0 else tick.bid
            stop = price - direction * cfg["strategy"]["stop_atr"] * sig["atr"]
            info = broker.info(m.name)
            lots = lots_for_risk(equity * cfg["risk"]["risk_per_trade"],
                                 broker.loss_per_lot(m.name, direction, price, stop),
                                 info.volume_step, info.volume_min, info.volume_max)
            if lots == 0:
                self.say_once(("small", m.name, bar), "ข้าม %s: ทุนน้อยเกินไป lot ขั้นต่ำเสี่ยงเกินกำหนด", m.name)
                continue
            side = "BUY" if direction > 0 else "SELL"
            if self.trade:
                # Saved before sending: if the reply is lost, the order may still have gone through.
                entered[m.name] = bar
                self.state.save()
                ok, detail = broker.open(m.name, direction, lots, price, stop)
                log.log(logging.INFO if ok else logging.WARNING, "%s %s %.2f lot @ %s SL %.5f: %s",
                        side, m.name, lots, price, stop, detail)
                if not ok and not detail.startswith("ไม่ทราบผล"):
                    if self._retryable(detail):
                        del entered[m.name]
                        self.state.save()
                    continue
            else:
                self.say_once(("entry", m.name, bar), "[ทดลอง] จะ %s %s %.2f lot @ %s SL %.5f",
                              side, m.name, lots, price, stop)
            held.append((m.base, m.quote, direction))

    @staticmethod
    def _retryable(detail: str) -> bool:
        # requote, price changed, price off, market closed, algo trading off: definitely not filled, worth trying again
        return detail.split()[0] in {"10004", "10018", "10020", "10021", "10027"}
