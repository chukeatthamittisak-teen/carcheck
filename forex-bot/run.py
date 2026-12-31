"""คำสั่ง: scan | backtest | run | reset-halt   (ดู README.md)"""
import argparse
import logging
import sys
import time
import tomllib
from pathlib import Path

from forexbot import backtest
from forexbot.bot import Bot, State
from forexbot.broker import Broker, BrokerError
from forexbot.strategy import bars_needed, indicators

HERE = Path(__file__).parent
log = logging.getLogger("forexbot")


def connect(cfg):
    try:
        import MetaTrader5 as mt5
    except ImportError:
        sys.exit("ไม่พบแพ็กเกจ MetaTrader5: ต้องรันบน Windows แล้ว pip install -r requirements.txt")
    broker = Broker(mt5, cfg["bot"])
    account = broker.connect()
    kind = "DEMO" if broker.is_demo() else "เงินจริง"
    print(f"บัญชี {account.login} @ {account.server} [{kind}] equity {account.equity:.2f} {account.currency}")
    return broker, account


def state_for(account):
    return State(HERE / "state" / f"{account.server}-{account.login}.json".replace("/", "_"))


def scan(cfg, args):
    broker, _ = connect(cfg)
    limit = cfg["universe"]["max_spread_atr"]
    rows = []
    for m in broker.markets(cfg["universe"]):
        bars = broker.bars(m.name, cfg["strategy"]["timeframe"], bars_needed(cfg["strategy"]))
        tick = broker.quote(m.name)
        if bars is None or tick is None:
            print(f"{m.name:<14} ยังไม่มีข้อมูล (ลองรันใหม่อีกครั้ง)")
            continue
        sig = indicators(bars, cfg["strategy"]).iloc[-1]
        rows.append(((tick.ask - tick.bid) / sig["atr"], m.name, {1: "BUY", -1: "SELL"}.get(int(sig["entry"]), "-")))
    print(f"{'คู่เงิน':<14} สเปรด/ATR  ใช้ได้  สัญญาณ")
    for spread, name, signal in sorted(rows):
        print(f"{name:<14} {spread:8.2%}  {'ใช่' if spread <= limit else 'แพง':<5}  {signal}")


def run_backtest(cfg, args):
    if args.source == "ecb":
        data, costs = backtest.ecb_bars(), None
        cfg["strategy"]["timeframe"] = "D1"
    else:
        broker, _ = connect(cfg)
        data, costs = {}, {}
        for m in broker.markets(cfg["universe"]):
            bars = broker.bars(m.name, cfg["strategy"]["timeframe"], args.bars)
            tick = broker.quote(m.name)
            if bars is None or tick is None or len(bars) < bars_needed(cfg["strategy"]):
                continue
            atr = indicators(bars, cfg["strategy"])["atr"].iloc[-1]
            if (tick.ask - tick.bid) / atr > cfg["universe"]["max_spread_atr"]:
                continue
            data[m.base, m.quote] = bars
            # the live spread now, plus about 7 USD per 100,000 commission
            costs[m.base, m.quote] = (tick.ask - tick.bid) / tick.bid + 0.00007
    if not data:
        sys.exit("ไม่มีข้อมูลให้ทดสอบ")
    print(f"ทดสอบ {len(data)} คู่\n")
    print(backtest.report(*backtest.run(data, cfg, costs)))


def run_bot(cfg, args):
    broker, account = connect(cfg)
    if args.trade and not broker.is_demo() and not (args.real and cfg["account"]["allow_real"]):
        sys.exit("นี่คือบัญชีเงินจริง บอทจะไม่ส่งคำสั่ง (ต้องตั้ง allow_real = true และใส่ --real)")
    if args.trade and not broker.trading_enabled():
        sys.exit("MT5 ยังไม่อนุญาตให้บอทเทรด: กดปุ่ม Algo Trading และล็อกอินด้วยรหัสหลัก (ไม่ใช่ investor)")
    bot = Bot(broker, cfg, state_for(account), trade=args.trade)
    log.info("เริ่ม: %s", "ส่งคำสั่งจริงเข้าบัญชี" if args.trade else "โหมดทดลอง ไม่ส่งคำสั่ง")
    while True:
        try:
            now = broker.account()
            if (now.login, now.server) != (account.login, account.server):
                sys.exit("มีการสลับบัญชีใน MT5: หยุดบอทเพื่อความปลอดภัย")
            bot.cycle()
        except BrokerError as error:
            log.warning("%s (จะลองใหม่)", error)
            broker.mt5.initialize()
        except Exception:
            log.exception("ข้อผิดพลาดที่ไม่คาดคิด (จะลองใหม่)")
        if args.once:
            break
        time.sleep(cfg["bot"]["poll_seconds"])


def reset_halt(cfg, args):
    _, account = connect(cfg)
    state = state_for(account)
    state.data.update(halted=False, peak=account.equity)
    state.save()
    print("ปลดการหยุดแล้ว เริ่มนับจุดสูงสุดใหม่จาก equity ปัจจุบัน")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("scan", help="ดูทุกคู่ที่โบรกเปิดให้เทรด").set_defaults(func=scan)
    p = sub.add_parser("backtest", help="ทดสอบย้อนหลัง")
    p.add_argument("--source", choices=["ecb", "mt5"], default="ecb")
    p.add_argument("--bars", type=int, default=3000)
    p.set_defaults(func=run_backtest)
    p = sub.add_parser("run", help="รันบอท (ไม่ใส่ --trade = ไม่ส่งคำสั่ง)")
    p.add_argument("--trade", action="store_true")
    p.add_argument("--real", action="store_true")
    p.add_argument("--once", action="store_true")
    p.set_defaults(func=run_bot)
    sub.add_parser("reset-halt", help="ปลดการหยุดจาก drawdown").set_defaults(func=reset_halt)
    args = parser.parse_args()

    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")
    (HERE / "logs").mkdir(exist_ok=True)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                        handlers=[logging.StreamHandler(),
                                  logging.FileHandler(HERE / "logs" / "bot.log", encoding="utf-8")])
    cfg = tomllib.loads((HERE / "config.toml").read_text("utf-8"))
    try:
        args.func(cfg, args)
    except BrokerError as error:
        sys.exit(str(error))
    except KeyboardInterrupt:
        print("หยุดบอทแล้ว (ไม้ที่เปิดอยู่ยังมี stop loss ที่โบรกเกอร์)")


if __name__ == "__main__":
    main()
