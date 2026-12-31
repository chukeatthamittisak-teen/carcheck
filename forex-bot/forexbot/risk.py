"""Limits shared by the live bot and the backtest, so both follow the same rules."""
import math
from collections import Counter


def exposure_ok(open_positions, base, quote, direction, cfg) -> bool:
    """open_positions: iterable of (base, quote, direction), direction +1 buy / -1 sell."""
    held = list(open_positions)
    if len(held) >= cfg["max_positions"]:
        return False
    legs = Counter()
    for b, q, d in held:
        legs[b, d] += 1
        legs[q, -d] += 1
    cap = cfg["max_per_currency"]
    return legs[base, direction] < cap and legs[quote, -direction] < cap


def lots_for_risk(risk_money, loss_per_lot, step, minimum, maximum) -> float:
    """Round DOWN to the volume step; 0 means the smallest lot already risks too much."""
    if loss_per_lot <= 0 or step <= 0:
        return 0.0
    lots = math.floor(min(risk_money / loss_per_lot, maximum) / step + 1e-9) * step
    return round(lots, 8) if lots >= minimum - 1e-9 else 0.0


def update_guard(state: dict, day: str, equity: float, cfg: dict) -> str | None:
    """Update the day's start, the peak and the halt flag. Returns why entries are blocked, or None."""
    if state.get("day") != day:
        state["day"], state["day_equity"], state["day_blocked"] = day, equity, False
    state["peak"] = max(state.get("peak", equity), equity)
    if equity <= state["peak"] * (1 - cfg["max_drawdown"]):
        state["halted"] = True
    if equity <= state["day_equity"] * (1 - cfg["daily_loss_limit"]):
        state["day_blocked"] = True
    if state.get("halted"):
        return "drawdown เกินกำหนด: หยุดเปิดไม้ใหม่จนกว่าจะสั่ง reset-halt"
    if state["day_blocked"]:
        return "ขาดทุนวันนี้ถึงเพดาน: หยุดเปิดไม้ใหม่จนถึงพรุ่งนี้"
    return None
