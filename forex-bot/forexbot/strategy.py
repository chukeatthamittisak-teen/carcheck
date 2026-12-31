"""Trend-following breakout. Pure functions: no broker, no state."""
import pandas as pd


def indicators(bars: pd.DataFrame, cfg: dict) -> pd.DataFrame:
    """Every row uses only that bar and earlier ones, so a row is known once its bar has closed."""
    close = bars["close"]
    prev = close.shift()
    true_range = pd.concat(
        [bars["high"] - bars["low"], (bars["high"] - prev).abs(), (bars["low"] - prev).abs()], axis=1
    ).max(axis=1)
    out = pd.DataFrame(index=bars.index)
    out["atr"] = true_range.rolling(cfg["atr_bars"]).mean()
    ema = close.ewm(span=cfg["ema_bars"], adjust=False, min_periods=cfg["ema_bars"]).mean()

    n, m = cfg["entry_bars"], cfg["exit_bars"]
    long = (close > close.shift().rolling(n).max()) & (close > ema)
    short = (close < close.shift().rolling(n).min()) & (close < ema)
    out["entry"] = long.astype(int) - short.astype(int)
    out["exit_long"] = close < close.shift().rolling(m).min()
    out["exit_short"] = close > close.shift().rolling(m).max()
    return out


def bars_needed(cfg: dict) -> int:
    return max(cfg["entry_bars"], cfg["exit_bars"], cfg["atr_bars"], cfg["ema_bars"] * 4) + 5
