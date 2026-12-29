"""Risk controls for the Vega Harbor Options desk.

All functions are pure and unit-tested offline.
"""

from __future__ import annotations

MAX_GROSS_EXPOSURE = 0.50     # never more than 50% of equity at risk
MAX_SINGLE_WEIGHT = 0.10      # at most 10% of equity notional in one contract
MAX_NAMES = 6                 # at most six option contracts at once
MIN_ORDER_NOTIONAL = 200.0    # skip dust orders (they only add fee noise)
STOP_LOSS_PCT = 0.35          # exit after a 35% adverse move from entry
TAKE_PROFIT_PCT = 0.80        # take profit after an 80% favourable move
TREND_THRESHOLD = 0.010       # minimum |risk-adjusted momentum| for a position
TRANCHE_INTERVAL_SEC = 1800   # 30 minutes between the two entry tranches
COOLDOWN_SEC = 6 * 3600       # after an exit, do not re-enter the same contract for 6 hours


def allowed_notional(equity: float, current_gross: float, price: float,
                       max_weight: float = MAX_SINGLE_WEIGHT) -> float:
    """How much new notional may be opened right now (>= 0)."""
    if equity <= 0.0 or price <= 0.0:
        return 0.0
    headroom = equity * MAX_GROSS_EXPOSURE - current_gross
    per_name = equity * max_weight
    return max(0.0, min(headroom, per_name))


def should_exit(entry_price: float, last_price: float) -> str | None:
    """Return a reason string when an open long option position should be closed."""
    if entry_price <= 0.0 or last_price <= 0.0:
        return None
    gain = last_price / entry_price - 1.0
    if gain <= -STOP_LOSS_PCT:
        return "stop_loss"
    if gain >= TAKE_PROFIT_PCT:
        return "take_profit"
    return None


def clamp_weight(weight: float) -> float:
    return max(0.0, min(MAX_SINGLE_WEIGHT, weight))


def floor_qty(qty: float, decimals: int) -> str:
    """Round a quantity down to ``decimals`` places as a decimal string."""
    import math
    scale = 10 ** decimals
    return f"{math.floor(qty * scale + 1e-9) / scale:.{decimals}f}"


def contracts_for_notional(notional: float, unit_value: float, decimals: int) -> str:
    """Quantity of contracts for a USD notional, floored to the venue's increments.

    ``unit_value`` is the USD value of one contract (for Deribit options:
    coin premium * underlying price; for US options: premium * 100).
    Returns "0" when the notional cannot buy one increment.
    """
    if notional <= 0.0 or unit_value <= 0.0:
        return "0"
    return floor_qty(notional / unit_value, decimals)
