"""Signal library for the Vega Harbor Options desk (predicted-options-all-week-01).

Pure functions only: plain numbers and lists in, plain numbers out, so the
whole module is unit-tested offline without network access.

Design
------
The venue scores annualised MPPM(gamma = 10) over daily splits.  Options are
priced in coins for Deribit contracts (one contract = one coin) and in dollars
per share for US listed contracts (100 shares per contract).  Gamma = 10
punishes variance and drawdowns hard, so the desk:

* ranks contracts by risk-adjusted momentum of the option's own premium
  (log return over a lookback divided by realised volatility of the premium);
* only buys when momentum is clearly positive;
* reads the Deribit delta to prefer directional contracts (calls on strength,
  puts on weakness);
* sizes inversely to volatility, caps single-name and gross exposure, and
  stops out on a drawdown from entry or when momentum flips.
"""

from __future__ import annotations

import math

HOURS_PER_YEAR = 24 * 365


def log_returns(closes: list[float]) -> list[float]:
    """Consecutive log returns; empty when fewer than two prices are given."""
    out: list[float] = []
    for i in range(1, len(closes)):
        if closes[i - 1] > 0.0 and closes[i] > 0.0:
            out.append(math.log(closes[i] / closes[i - 1]))
    return out


def volatility(closes: list[float], window: int = 24) -> float | None:
    """Annualised volatility of the last ``window`` log returns."""
    rets = log_returns(closes[-(window + 1):])
    if len(rets) < 3:
        return None
    mean = sum(rets) / len(rets)
    var = sum((r - mean) ** 2 for r in rets) / (len(rets) - 1)
    return math.sqrt(var) * math.sqrt(HOURS_PER_YEAR)


def ema(values: list[float], span: int) -> float | None:
    """Exponential moving average with smoothing ``2/(span+1)``."""
    if not values or span <= 0:
        return None
    alpha = 2.0 / (span + 1.0)
    out = values[0]
    for v in values[1:]:
        out = alpha * v + (1.0 - alpha) * out
    return out


def momentum_score(closes: list[float], lookback: int = 24, vol_window: int = 24) -> float:
    """Risk-adjusted momentum of the option premium: total log return over
    ``lookback`` observations divided by annualised volatility (floored at
    0.20 so a quiet contract cannot produce an unbounded score)."""
    if len(closes) < lookback + 1:
        return 0.0
    start = closes[-(lookback + 1)]
    end = closes[-1]
    if start <= 0.0 or end <= 0.0:
        return 0.0
    total = math.log(end / start)
    vol = volatility(closes, vol_window)
    if vol is None:
        return 0.0
    return total / max(vol, 0.20)


def trend_direction(score: float, threshold: float = 0.05) -> int:
    """+1 for a long signal, -1 for a short signal, 0 for no signal."""
    if score >= threshold:
        return 1
    if score <= -threshold:
        return -1
    return 0


def pick_direction(delta: float | None, momentum: int) -> str | None:
    """Choose 'C' (call) or 'P' (put) from delta and the momentum sign.

    Positive momentum: prefer calls (delta > 0) or puts with negative delta only
    when no direction is clear.  Negative momentum on the underlying is read
    from a put's premium (positive momentum on a put).
    """
    if momentum == 0:
        return None
    if delta is None:
        return None
    if momentum > 0:
        return "C" if delta > 0 else "P"
    return "P" if delta > 0 else "C"


def max_drawdown(closes: list[float]) -> float:
    """Maximum peak-to-trough decline as a positive fraction (0.05 = 5%)."""
    peak = 0.0
    worst = 0.0
    for p in closes:
        if p > peak:
            peak = p
        if peak > 0.0:
            worst = max(worst, (peak - p) / peak)
    return worst


def drawdown_guard(closes: list[float], soft: float = 0.25, hard: float = 0.60) -> float:
    """Multiplier in [0, 1] that fades exposure as drawdown deepens."""
    dd = max_drawdown(closes)
    if dd <= soft:
        return 1.0
    if dd >= hard:
        return 0.0
    return (hard - dd) / (hard - soft)


def position_target(score: float, vol: float | None, equity: float, price: float,
                      max_weight: float = 0.10, target_vol: float = 1.0,
                      min_score: float = 0.010) -> float:
    """Notional target (USD) for one option contract.

    * 0 when the score is below ``min_score`` or inputs are invalid.
    * Inverse-volatility weight ``target_vol / vol`` capped at ``max_weight``.
      Volatility is floored at 0.20 so a nearly-flat premium series still sizes
      (it just gets the maximum weight cap).
    * Confidence scaling in [0.5, 1.0] from the score strength.
    """
    if price <= 0.0 or equity <= 0.0 or vol is None or vol < 0.0:
        return 0.0
    if abs(score) < min_score:
        return 0.0
    raw_weight = min(max_weight, target_vol / max(vol, 0.20))
    confidence = min(1.0, 0.5 + 0.5 * min(1.0, (abs(score) - min_score) / 1.0))
    return equity * raw_weight * confidence


def tranche_notional(target: float, placed: int, first_share: float = 0.5) -> float:
    """Notional of the next entry tranche: first_share at entry, the rest later."""
    if placed <= 0:
        return target * first_share
    if placed == 1:
        return target * (1.0 - first_share)
    return 0.0


def unit_multiplier(symbol: str) -> int:
    """US listed OCC options cover 100 shares; Deribit contracts cover one coin."""
    import re
    return 100 if re.fullmatch(r"[A-Z]{1,6}\d{6}[CP]\d{8}", symbol.upper()) else 1
