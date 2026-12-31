"""Daily portfolio backtest: signal on a closed bar, fill at the next bar's open."""
import io
import zipfile
from importlib import resources

import numpy as np
import pandas as pd

from .risk import exposure_ok
from .strategy import indicators

MAJORS = ["EUR", "GBP", "AUD", "NZD", "USD", "CAD", "CHF", "JPY"]


def ecb_bars() -> dict:
    """28 major pairs from the ECB's daily reference rates (one price a day, since 1999).

    open=high=low=close, so a signal is filled a full day later, and a stop is only seen at the
    daily fix and is filled at that worse price.
    """
    raw = resources.files("currency_converter").joinpath("eurofxref-hist.zip").read_bytes()
    with zipfile.ZipFile(io.BytesIO(raw)) as z:
        table = pd.read_csv(z.open(z.namelist()[0]), index_col="Date", parse_dates=True, na_values="N/A")
    table = table.sort_index()
    table["EUR"] = 1.0
    out = {}
    for i, base in enumerate(MAJORS):
        for quote in MAJORS[i + 1:]:
            price = (table[quote] / table[base]).dropna()
            out[base, quote] = pd.DataFrame({k: price for k in ("open", "high", "low", "close")})
    return out


def run(data: dict, cfg: dict, costs: dict | None = None):
    """data: {(base, quote): bars}. costs: optional round-trip cost per pair, as a share of price.

    Returns (equity curve starting at 1.0, trades). The bot's halt and daily stop are NOT applied:
    the curve shows the full drawdown of the strategy itself.
    """
    strat, risk, bt = cfg["strategy"], cfg["risk"], cfg["backtest"]
    costs = costs or {}
    days = sorted(set().union(*(b.index for b in data.values())))
    rows = {}
    for pair, bars in data.items():
        joined = bars.join(indicators(bars, strat).shift())  # what was known before this bar opened
        rows[pair] = {t.Index: t for t in joined.itertuples()}

    cash, open_, trades, curve = 1.0, {}, [], []

    def close(pair, price, day):
        nonlocal cash
        p = open_.pop(pair)
        cost = p["entry"] * (costs.get(pair, bt["cost"]) + bt["swap_per_year"] * (day - p["day"]).days / 365)
        r = (p["dir"] * (price - p["entry"]) - cost) / p["dist"]
        cash += p["risk"] * r
        trades.append({"pair": "".join(pair), "opened": p["day"], "closed": day, "dir": p["dir"], "r": r})

    def equity():
        return cash + sum(p["risk"] * p["dir"] * (p["last"] - p["entry"]) / p["dist"] for p in open_.values())

    for day in days:
        today = {pair: r[day] for pair, r in rows.items() if day in r}
        for pair in [p for p in open_ if p in today]:
            row, p = today[pair], open_[pair]
            if (row.exit_long if p["dir"] > 0 else row.exit_short) == True:  # noqa: E712 (may be NaN)
                close(pair, row.open, day)
        value = equity()
        for pair, row in sorted(today.items()):
            if pair in open_ or not row.entry or not row.atr > 0:  # NaN atr = not enough history
                continue
            d = int(row.entry)
            if not exposure_ok([(*k, p["dir"]) for k, p in open_.items()], *pair, d, risk):
                continue
            dist = strat["stop_atr"] * row.atr
            open_[pair] = {"dir": d, "entry": row.open, "dist": dist, "stop": row.open - d * dist,
                           "risk": value * risk["risk_per_trade"], "day": day, "last": row.open}
        for pair in [p for p in open_ if p in today]:
            row, p = today[pair], open_[pair]
            if p["dir"] > 0 and row.low <= p["stop"]:
                close(pair, min(row.open, p["stop"]), day)
            elif p["dir"] < 0 and row.high >= p["stop"]:
                close(pair, max(row.open, p["stop"]), day)
            else:
                p["last"] = row.close
        curve.append(equity())
    for pair in list(open_):
        close(pair, open_[pair]["last"], days[-1])
    curve[-1] = cash
    return pd.Series(curve, index=pd.DatetimeIndex(days)), pd.DataFrame(trades)


def report(curve: pd.Series, trades: pd.DataFrame) -> str:
    if trades.empty:
        return "ไม่มีการเทรดเลยในช่วงข้อมูลนี้"
    years = (curve.index[-1] - curve.index[0]).days / 365.25
    daily = curve.pct_change().dropna()
    drawdown = (curve / curve.cummax() - 1).min()
    wins, losses = trades.r[trades.r > 0], trades.r[trades.r <= 0]
    pf = wins.sum() / -losses.sum() if losses.sum() else np.inf
    out = [
        f"ช่วงเวลา        {curve.index[0]:%Y-%m-%d} ถึง {curve.index[-1]:%Y-%m-%d}",
        f"ผลตอบแทนรวม     {curve.iloc[-1] - 1:+.1%}  (เฉลี่ย {curve.iloc[-1] ** (1 / years) - 1:+.2%} ต่อปี)",
        f"Drawdown สูงสุด  {drawdown:.1%}",
        f"Sharpe          {daily.mean() / daily.std() * np.sqrt(252):.2f}",
        f"จำนวนไม้        {len(trades)}  ชนะ {len(wins) / len(trades):.0%}  profit factor {pf:.2f}  เฉลี่ย {trades.r.mean():+.3f}R",
        "",
        "แบ่งช่วง 5 ปี (ผลตอบแทนต่อปี):",
    ]
    for start in range(curve.index[0].year // 5 * 5, curve.index[-1].year + 1, 5):
        part = curve[(curve.index.year >= start) & (curve.index.year < start + 5)]
        before = curve[curve.index.year < start]
        base = before.iloc[-1] if len(before) else 1.0
        span = max((part.index[-1] - part.index[0]).days / 365.25, 0.1)
        out.append(f"  {part.index[0].year}-{part.index[-1].year}  {(part.iloc[-1] / base) ** (1 / span) - 1:+.2%}")
    return "\n".join(out)
