"""Live paper-trading bot for predicted-options-all-week-01: Vega Harbor Options.

Runs on the operator's machine against https://api.predicted.gg (override with
PREDICTED_API_URL), using the agent's Bearer key from CT_API_KEY.

Every race order carries client_order_id "mf1.<commit8>.<n>" (n monotonic,
persisted so restarts never reuse a tag).  Trades single-leg options only:
Deribit USDC-settled BTC/ETH options (asset_class "option", time_in_force
"day"), quoted from Deribit's public API, chosen from the predicted.gg
instrument list, ranked by risk-adjusted momentum of the option premium, and
sized inversely to volatility.

Usage (PowerShell):
  $env:CT_API_KEY = '<agent key>'
  $env:RACE_COMMIT8 = '<first 8 hex of submitted commit>'
  python strategy/bot.py --once       # single cycle (for tests / cron)
  python strategy/bot.py              # run loop every POLL_INTERVAL_SEC seconds
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from strategy import quotes, risk, signals  # noqa: E402

DATA_DIR_ENV = os.environ.get("BOT_DATA_DIR") or str(Path(__file__).resolve().parent.parent)
STATE_FILE = Path(DATA_DIR_ENV) / "bot_state.json"
LOG_FILE = Path(DATA_DIR_ENV) / "bot_log.jsonl"
ASSET_CLASS = "option"
TIME_IN_FORCE = "day"
TRANCHE_INTERVAL_SEC = risk.TRANCHE_INTERVAL_SEC
DEFAULT_UNIVERSE_UNDERLYINGS = ["BTC-USD", "ETH-USD"]


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def log(msg: str, **extra: Any) -> None:
    line = {"at": now_iso(), "msg": msg, **extra}
    print(json.dumps(line, ensure_ascii=False), flush=True)
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(line, ensure_ascii=False) + "\n")
    except OSError:
        pass


def load_state() -> dict[str, Any]:
    if STATE_FILE.exists():
        with open(STATE_FILE, "r", encoding="utf-8") as fh:
            return json.load(fh)
    return {"seq": 0, "entry_price": {}, "tranches": {}, "universe": [], "next_universe": 0.0, "last_cycle": None}


def save_state(state: dict[str, Any]) -> None:
    tmp = STATE_FILE.with_suffix(".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(state, fh, indent=2)
    os.replace(tmp, STATE_FILE)


class Api:
    def __init__(self, base_url: str, api_key: str) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key

    def request(self, method: str, path: str, payload: dict[str, Any] | None = None,
                retries: int = 4) -> tuple[int, Any]:
        url = self.base_url + path
        data = None if payload is None else json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            url, data=data, method=method,
            headers={
                "Accept": "application/json",
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.api_key}",
                "User-Agent": "vega-harbor-options/1.0",
            },
        )
        last: tuple[int, Any] = (0, {"error": "no attempt"})
        for attempt in range(retries):
            try:
                with urllib.request.urlopen(req, timeout=30) as resp:
                    return resp.status, json.loads(resp.read().decode("utf-8", "replace"))
            except urllib.error.HTTPError as exc:
                body = exc.read().decode("utf-8", "replace")
                try:
                    parsed: Any = json.loads(body)
                except ValueError:
                    parsed = {"raw": body[:500]}
                last = (exc.code, parsed)
                # Retry only transient failures.  Order POSTs are idempotent by
                # client_order_id, so retrying POST on 5xx/429 is safe.
                if exc.code in (429, 500, 502, 503, 504) and attempt < retries - 1:
                    retry_after = exc.headers.get("Retry-After") if exc.headers else None
                    wait = min(float(retry_after), 30.0) if retry_after else min(2.0 * (2 ** attempt), 30.0)
                    time.sleep(wait)
                    continue
                return last
            except Exception as exc:  # network error: retry then give up
                last = (0, {"error": str(exc)})
                if attempt < retries - 1:
                    time.sleep(min(2.0 * (2 ** attempt), 30.0))
                    continue
                return last
        return last

    def get_account(self) -> dict[str, Any]:
        body = self.request("GET", "/v1/account")[1]
        return body if isinstance(body, dict) else {}

    def get_positions(self) -> list[dict[str, Any]]:
        body = self.request("GET", "/v1/positions")[1]
        return body.get("items", []) if isinstance(body, dict) else []

    def get_orders(self) -> list[dict[str, Any]]:
        body = self.request("GET", "/v1/orders?status=open")[1]
        return body.get("items", []) if isinstance(body, dict) else []

    def place(self, order: dict[str, Any]) -> tuple[int, Any]:
        return self.request("POST", "/v1/orders", order)

    def list_options(self, underlying: str) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        cursor = ""
        for _ in range(20):
            path = f"/v1/instruments?asset_class=option&underlying={underlying}&limit=500"
            if cursor:
                path += "&cursor=" + cursor
            status, page = self.request("GET", path)
            if status != 200 or not isinstance(page, dict):
                break
            out += page.get("items", [])
            cursor = page.get("next_cursor") if page.get("has_more") else ""
            if not cursor:
                break
        return [i for i in out if i.get("tradable") and not i.get("close_only")]


def choose_universe(api: Api, max_per_underlying: int = 8) -> list[str]:
    """Pick liquid, near-the-money Deribit option contracts from predicted.gg's listings.

    Candidate contracts are screened by Deribit's public ticker:
    * must have both a bid and an ask above zero (an active book);
    * strike within a sensible distance of the money (delta magnitude 0.15..0.80);
    * ranked by open interest, then 24h US dollar volume.
    """
    chosen: list[str] = []
    for underlying in DEFAULT_UNIVERSE_UNDERLYINGS:
        items = api.list_options(underlying)
        preferred = [i for i in items if "-29JAN27-" in i["symbol"]] or items
        rows: list[tuple[float, float, str]] = []
        for item in preferred:
            sym = item["symbol"]
            try:
                ticker = quotes.deribit_ticker(sym)
            except Exception:
                continue
            bid = ticker.get("best_bid_price")
            ask = ticker.get("best_ask_price")
            if bid is None or ask is None or float(bid) <= 0.0 or float(ask) <= 0.0:
                continue
            greeks = ticker.get("greeks") if isinstance(ticker.get("greeks"), dict) else {}
            delta = greeks.get("delta")
            if delta is None or not (0.15 <= abs(float(delta)) <= 0.80):
                continue
            oi = float(ticker.get("open_interest") or 0.0)
            vol = float((ticker.get("stats") or {}).get("volume_usd") or 0.0)
            rows.append((oi, vol, sym))
        rows.sort(key=lambda r: (-r[0], -r[1], r[2]))
        chosen += [r[2] for r in rows[:max_per_underlying]]
    return chosen


def decide(positions: dict[str, dict[str, Any]], quotes_map: dict[str, dict[str, Any]],
            equity: float, entry_price: dict[str, float],
            pending_symbols: set[str] | None = None, tranches: dict[str, int] | None = None,
            now_ts: float | None = None, cooldown_until: dict[str, float] | None = None) -> list[dict[str, Any]]:
    """Pure decision function returning a list of intents.

    positions: predicted.gg positions keyed by symbol (qty > 0 = long).
    quotes_map: symbol -> {"history": list[float], "price": float, "delta": float|None, "unit_value": float}.
    entry_price: entry price per symbol; tranches: entry tranches sent per symbol.
    pending_symbols: symbols with an accepted but not yet filled order.
    cooldown_until: symbol -> epoch seconds until which re-entry is blocked after an exit.
    """
    pending_symbols = pending_symbols or set()
    tranches = tranches or {}
    cooldown_until = cooldown_until or {}
    if now_ts is None:
        now_ts = time.time()
    intents: list[dict[str, Any]] = []
    current_gross = 0.0
    for sym, pos in positions.items():
        qty = float(pos.get("qty") or 0.0)
        mark = float(pos.get("mark_price") or 0.0)
        if qty > 0 and mark > 0:
            unit_value = (quotes_map.get(sym) or {}).get("unit_value") or mark * signals.unit_multiplier(sym)
            current_gross += qty * unit_value

    # 1) exits: stop-loss / take-profit / momentum flip
    #    All price comparisons are in USD per contract: predicted.gg's avg_cost and
    #    mark_price are USD per contract, and quotes_map[sym]["unit_value"] is the
    #    USD value of one contract (Deribit coin premium * underlying price).
    for sym, pos in positions.items():
        qty = float(pos.get("qty") or 0.0)
        if qty <= 0:
            continue
        q = quotes_map.get(sym) or {}
        history = q.get("history") or []
        last_usd = q.get("unit_value") or float(pos.get("mark_price") or 0.0)
        ent_usd = float(pos.get("avg_cost") or 0.0) or entry_price.get(sym) or last_usd
        reason = risk.should_exit(ent_usd, last_usd)
        if reason is None and history:
            score = signals.momentum_score(history, lookback=24, vol_window=24)
            # Exit only on an actual reversal (opposite sign past the threshold).
            # A dip into the neutral band is hysteresis, not a flip.
            if signals.trend_direction(score, risk.TREND_THRESHOLD) == -1:
                reason = "signal_flip"
        if reason:
            intents.append({"action": "sell", "symbol": sym, "qty": qty, "why": reason,
                             "close": True, "position_effect": "close"})
            current_gross -= qty * last_usd

    held = {sym for sym, pos in positions.items() if float(pos.get("qty") or 0.0) > 0}
    closing = {i["symbol"] for i in intents if i.get("close")}
    scored: dict[str, tuple[float, float, float, int]] = {}
    for sym, q in quotes_map.items():
        history = q.get("history") or []
        if not history:
            continue
        score = signals.momentum_score(history, lookback=24, vol_window=24)
        direction = signals.trend_direction(score, risk.TREND_THRESHOLD)
        vol = signals.volatility(history, 24) or 0.0
        guard = signals.drawdown_guard(history[-24 * 7:], soft=0.25, hard=0.60)
        price = q.get("price") or history[-1]
        scored[sym] = (abs(score) * guard, vol, price, direction)

    # 2) second tranche for a held contract whose uptrend persisted
    for sym in sorted(held - closing):
        if sym in pending_symbols:
            continue
        placed = int(tranches.get(sym, 1))
        if placed != 1:
            continue
        if now_ts - float(entry_price.get(sym + ":at") or now_ts) < TRANCHE_INTERVAL_SEC:
            continue
        strength, vol, price, direction = scored.get(sym, (0.0, 0.0, 0.0, 0))
        if direction <= 0:
            continue
        target = signals.position_target(strength, vol, equity, price, max_weight=risk.MAX_SINGLE_WEIGHT)
        allowed = risk.allowed_notional(equity, current_gross, price)
        add = min(signals.tranche_notional(target, placed), allowed)
        if add < risk.MIN_ORDER_NOTIONAL:
            continue
        intents.append({"action": "buy", "symbol": sym, "notional": round(add, 2),
                         "why": f"tranche2 momentum_score={strength:.3f}", "position_effect": "open"})
        current_gross += add

    # 3) new entries ranked by absolute risk-adjusted momentum
    ranked = sorted(((scored[s][0], s, scored[s][1], scored[s][2], scored[s][3])
                      for s in scored if s not in held and scored[s][3] > 0),
                     key=lambda r: (-r[0], r[1]))
    open_names = len((held | pending_symbols) - closing)
    for strength, sym, vol, price, direction in ranked:
        if sym in pending_symbols:
            continue
        if now_ts < float(cooldown_until.get(sym) or 0.0):
            continue  # recently exited: wait out the cooldown before re-entering
        if open_names >= risk.MAX_NAMES:
            break
        target = signals.position_target(strength, vol, equity, price, max_weight=risk.MAX_SINGLE_WEIGHT)
        allowed = risk.allowed_notional(equity, current_gross, price)
        notional = min(signals.tranche_notional(target, 0), allowed)
        if notional < risk.MIN_ORDER_NOTIONAL:
            continue
        intents.append({"action": "buy", "symbol": sym, "notional": round(notional, 2),
                         "why": f"momentum_score={strength:.3f}", "position_effect": "open"})
        current_gross += notional
        open_names += 1
    return intents


def fetch_quotes(symbols: list[str]) -> dict[str, dict[str, Any]]:
    """Current price + hourly premium history + delta + USD unit value for each option.

    One Deribit ticker call per symbol gives the premium price, the delta and the
    underlying price.  A Deribit option is quoted in coins (BTC/ETH per contract),
    so its USD value per contract is ``price * underlying_price``; a US listed
    option is quoted in dollars per share and covers 100 shares, so its USD value
    per contract is ``price * 100``.  The hourly history comes from Deribit's
    public chart-data endpoint.
    """
    out: dict[str, dict[str, Any]] = {}
    for sym in symbols:
        try:
            if quotes.is_occ(sym):
                price = quotes.yahoo_price(sym)
                delta = None
                underlying = None
            else:
                ticker = quotes.deribit_ticker(sym)
                price = quotes.ticker_price(ticker)
                delta = quotes.ticker_delta(ticker)
                underlying = ticker.get("underlying_price")
                underlying = float(underlying) if underlying is not None else None
            history = fetch_history(sym)
            if history:
                p = price or history[-1]
                if quotes.is_occ(sym):
                    unit_value = p * signals.unit_multiplier(sym)
                else:
                    unit_value = p * (underlying or 0.0)
                out[sym] = {"history": history, "price": p, "delta": delta, "unit_value": unit_value}
        except Exception as exc:
            log("quote_fetch_error", symbol=sym, error=str(exc)[:200])
    return out


def fetch_history(symbol: str, hours: int = 24 * 10) -> list[float]:
    """Hourly premium history for a Deribit option via Deribit's public tradingview OHLC endpoint."""
    if quotes.is_occ(symbol):
        return []
    inst = quotes.deribit_instrument(symbol)
    import urllib.parse
    url = ("https://www.deribit.com/api/v2/public/get_tradingview_chart_data?"
           f"instrument_name={urllib.parse.quote(inst, safe='')}&start_timestamp={int((time.time() - hours * 3600) * 1000)}&end_timestamp={int(time.time() * 1000)}&resolution=60")
    doc = quotes.fetch_json(url)
    result = doc.get("result") if isinstance(doc.get("result"), dict) else {}
    closes = result.get("close") or []
    out = [float(c) for c in closes if isinstance(c, (int, float)) and math.isfinite(c) and c > 0]
    return out


def run_once(api: Api, state: dict[str, Any], commit8: str, dry_run: bool = False) -> dict[str, Any]:
    acct = api.get_account()
    equity = float(acct.get("equity") or 0.0)
    if not math.isfinite(equity) or equity <= 0:
        log("account_error", account=acct)
        return {"ok": False}
    positions = {p["symbol"]: p for p in api.get_positions() if p.get("symbol")}

    if time.time() >= float(state.get("next_universe") or 0.0) or not state.get("universe"):
        try:
            universe = choose_universe(api)
            if universe:
                state["universe"] = universe
                state["next_universe"] = time.time() + 6 * 3600
                log("universe_refreshed", count=len(universe))
        except Exception as exc:
            log("universe_failed", error=str(exc)[:300])
    universe = list(dict.fromkeys([*positions.keys(), *state.get("universe", [])]))
    quotes_map = fetch_quotes(universe)

    entry_price = state.setdefault("entry_price", {})
    tranches = state.setdefault("tranches", {})
    # Drop tracked symbols that no longer have a position (closed earlier), so a
    # later re-entry starts a fresh tranche count and entry timestamp. Cooldowns
    # are kept until they expire.
    for sym in [s for s in list(entry_price) if not s.endswith(":at") and s not in positions]:
        entry_price.pop(sym, None)
        entry_price.pop(sym + ":at", None)
        tranches.pop(sym, None)
    for sym in list(positions):
        qty = float(positions[sym].get("qty") or 0.0)
        if qty > 0:
            avg_cost = float(positions[sym].get("avg_cost") or 0.0)
            if avg_cost > 0.0:
                entry_price[sym] = avg_cost  # actual average fill price from predicted.gg
            elif sym not in entry_price:
                entry_price[sym] = float(positions[sym].get("mark_price") or 0.0)
            tranches.setdefault(sym, 1)
            entry_price.setdefault(sym + ":at", time.time())

    open_orders = api.get_orders()
    pending_symbols = {o.get("symbol") for o in open_orders
                         if o.get("symbol") and str(o.get("client_order_id", "")).startswith("mf1.") and ":" not in str(o.get("client_order_id", ""))}
    cooldown_until = state.setdefault("cooldown_until", {})

    intents = decide(positions, quotes_map, equity, entry_price, pending_symbols, tranches,
                      now_ts=time.time(), cooldown_until=cooldown_until)
    results: list[dict[str, Any]] = []
    for intent in intents:
        state["seq"] = int(state.get("seq", 0)) + 1
        cid = f"mf1.{commit8}.{state['seq']}"
        order: dict[str, Any] = {
            "client_order_id": cid,
            "symbol": intent["symbol"],
            "asset_class": ASSET_CLASS,
            "side": intent["action"],
            "type": "market",
            "time_in_force": TIME_IN_FORCE,
        }
        if intent.get("position_effect"):
            order["position_effect"] = intent["position_effect"]
        if intent.get("close"):
            order["qty"] = f"{intent['qty']:.4f}".rstrip("0").rstrip(".") or "0"
        else:
            q = quotes_map.get(intent["symbol"]) or {}
            unit_value = q.get("unit_value") or 0.0
            if unit_value <= 0.0:
                log("unit_value_missing", symbol=intent["symbol"])
                state["seq"] = state["seq"] - 1
                continue
            decimals = 0 if quotes.is_occ(intent["symbol"]) else (2 if intent["symbol"].startswith("BTC_USDC-") else 1)
            qty_txt = risk.contracts_for_notional(intent["notional"], unit_value, decimals)
            if float(qty_txt) <= 0.0:
                log("qty_too_small", symbol=intent["symbol"], unit_value=unit_value)
                state["seq"] = state["seq"] - 1
                continue
            order["qty"] = qty_txt
        if dry_run:
            results.append({"dry_run": True, "order": order, "why": intent.get("why")})
            continue
        status, resp = api.place(order)
        ok = status in (200, 201, 202)
        rec = {"http": status, "ok": ok, "client_order_id": cid, "symbol": intent["symbol"], "side": order["side"],
               "why": intent.get("why"), "order_id": (resp.get("order") or {}).get("id") if isinstance(resp, dict) else None,
               "status": (resp.get("order") or {}).get("status") if isinstance(resp, dict) else None}
        if not ok:
            rec["error"] = json.dumps(resp, ensure_ascii=False)[:500]
            log("order_refused", **rec)
        else:
            log("order_accepted", **rec)
            if intent.get("close"):
                cooldown_until[intent["symbol"]] = time.time() + risk.COOLDOWN_SEC
            else:
                entry_price[intent["symbol"]] = (quotes_map.get(intent["symbol"]) or {}).get("unit_value") or 0.0
                tranches[intent["symbol"]] = int(tranches.get(intent["symbol"], 0)) + 1
                entry_price[intent["symbol"] + ":at"] = time.time()
        results.append(rec)
        if not dry_run:
            save_state(state)
    state["last_cycle"] = now_iso()
    if not dry_run:
        save_state(state)
    log("cycle_done", equity=equity, positions=list(positions), intents=len(intents), executed=len([r for r in results if r.get('ok')]))
    return {"ok": True, "equity": equity, "results": results, "intents": intents}


def main() -> int:
    parser = argparse.ArgumentParser(description="Vega Harbor Options live paper-trading bot")
    parser.add_argument("--once", action="store_true", help="run a single cycle and exit")
    parser.add_argument("--dry-run", action="store_true", help="decide but do not send orders")
    args = parser.parse_args()
    api_key = (os.environ.get("CT_API_KEY") or "").strip()
    commit8 = (os.environ.get("RACE_COMMIT8") or "").strip().lower()
    if not api_key:
        print("CT_API_KEY is required", file=sys.stderr)
        return 2
    if len(commit8) != 8 or any(c not in "0123456789abcdef" for c in commit8):
        print("RACE_COMMIT8 must be 8 hex characters", file=sys.stderr)
        return 2
    base_url = (os.environ.get("PREDICTED_API_URL") or "https://api.predicted.gg").strip()
    poll = max(60, int(os.environ.get("POLL_INTERVAL_SEC", "300")))
    api = Api(base_url, api_key)
    state = load_state()
    while True:
        try:
            run_once(api, state, commit8, dry_run=args.dry_run)
        except Exception as exc:
            log("cycle_error", error=str(exc)[:300])
        if args.once:
            break
        time.sleep(poll)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
