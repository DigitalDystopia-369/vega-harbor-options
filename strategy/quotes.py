"""Deribit and Yahoo option-quote helpers for the Vega Harbor Options desk.

Deribit contracts (``BTC_USDC-29JAN27-50000-C``) are quoted by Deribit's public
API under ``BTC-29JAN27-50000-C`` (the ``_USDC`` suffix is dropped).  US listed
options are OCC symbols such as ``AAPL270115C00200000`` and are quoted by
Yahoo Finance's public chart API.  No API keys are needed for either.

Deribit rate-limits bursts with HTTP 429, so every call goes through
``fetch_json`` which retries with exponential backoff (and honours Retry-After).
"""

from __future__ import annotations

import json
import math
import time
import urllib.error
import urllib.request
from typing import Any
from urllib.parse import quote

USER_AGENT = "vega-harbor-options/1.0"
DERIBIT_API = "https://www.deribit.com/api/v2/public"
YAHOO_CHART = "https://query1.finance.yahoo.com/v8/finance/chart/"
MAX_RETRIES = 4
BACKOFF_SECONDS = 1.5


def fetch_json(url: str, retries: int = MAX_RETRIES) -> Any:
    """GET a JSON document, retrying on HTTP 429/5xx and transient network errors."""
    last: Exception | None = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=20) as resp:
                return json.loads(resp.read().decode("utf-8", "replace"))
        except urllib.error.HTTPError as exc:
            last = exc
            if exc.code not in (429, 500, 502, 503, 504):
                raise
            retry_after = exc.headers.get("Retry-After") if exc.headers else None
            wait = float(retry_after) if retry_after else BACKOFF_SECONDS * (2 ** attempt)
            time.sleep(min(wait, 30.0))
        except Exception as exc:  # network error: retry too
            last = exc
            time.sleep(BACKOFF_SECONDS * (2 ** attempt))
    raise RuntimeError(f"GET {url[:120]} failed after {retries} attempts: {last}")


def is_occ(symbol: str) -> bool:
    import re
    return re.fullmatch(r"[A-Z]{1,6}\d{6}[CP]\d{8}", symbol.upper()) is not None


def deribit_instrument(symbol: str) -> str:
    """Convert a predicted.gg Deribit symbol to Deribit's instrument name."""
    if symbol.startswith("BTC_USDC-"):
        return "BTC-" + symbol[len("BTC_USDC-"):]
    if symbol.startswith("ETH_USDC-"):
        return "ETH-" + symbol[len("ETH_USDC-"):]
    return symbol


def deribit_ticker(symbol: str) -> dict[str, Any]:
    """Deribit public ticker for a predicted.gg Deribit option symbol."""
    inst = deribit_instrument(symbol)
    doc = fetch_json(f"{DERIBIT_API}/ticker?instrument_name={quote(inst, safe='')}")
    return doc.get("result") if isinstance(doc.get("result"), dict) else {}


def ticker_price(ticker: dict[str, Any]) -> float | None:
    """Mid of best bid/ask from a ticker, or mark price when only one side quotes."""
    bid = ticker.get("best_bid_price")
    ask = ticker.get("best_ask_price")
    if bid is not None and ask is not None:
        b, a = float(bid), float(ask)
        if math.isfinite(b) and b > 0.0 and math.isfinite(a) and a > 0.0:
            return (b + a) / 2.0
    mark = ticker.get("mark_price")
    if mark is not None:
        m = float(mark)
        if math.isfinite(m) and m > 0.0:
            return m
    return None


def ticker_delta(ticker: dict[str, Any]) -> float | None:
    """Delta from a ticker's greeks."""
    greeks = ticker.get("greeks") if isinstance(ticker.get("greeks"), dict) else {}
    raw = greeks.get("delta")
    if raw is None:
        return None
    try:
        d = float(raw)
    except (TypeError, ValueError):
        return None
    return d if math.isfinite(d) else None


def deribit_price(symbol: str) -> float | None:
    return ticker_price(deribit_ticker(symbol))


def deribit_delta(symbol: str) -> float | None:
    return ticker_delta(deribit_ticker(symbol))


def yahoo_price(symbol: str) -> float | None:
    """Regular-market price for a US listed OCC option symbol from Yahoo chart API."""
    doc = fetch_json(f"{YAHOO_CHART}{quote(symbol, safe='')}?range=5d&interval=1d")
    res = (doc.get("chart") or {}).get("result") or []
    if not res:
        return None
    meta = res[0].get("meta") or {}
    for key in ("regularMarketPrice", "fulldayPrice", "previousClose"):
        raw = meta.get(key)
        if raw is not None:
            v = float(raw)
            if math.isfinite(v) and v > 0.0:
                return v
    return None


def option_price(symbol: str) -> float | None:
    """Best public mid price for any option symbol (Deribit or US OCC)."""
    if is_occ(symbol):
        return yahoo_price(symbol)
    return deribit_price(symbol)


def option_delta(symbol: str) -> float | None:
    """Delta when available (Deribit only); None for US listed options."""
    if is_occ(symbol):
        return None
    return deribit_delta(symbol)
