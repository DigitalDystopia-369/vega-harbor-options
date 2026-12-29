"""Unit tests for the options decision function in strategy/bot.py (no network)."""

from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from strategy import bot, risk

UP = [0.05 * (1.01 ** i) for i in range(80)]
DOWN = [0.50 * (0.99 ** i) for i in range(80)]
FLAT = [0.20] * 80


class TestDecide(unittest.TestCase):
    def test_buys_uptrend_premium(self):
        qm = {"BTC_USDC-29JAN27-50000-C": {"history": UP, "price": UP[-1], "delta": 0.5},
              "BTC_USDC-29JAN27-50000-P": {"history": DOWN, "price": DOWN[-1], "delta": -0.5},
              "ETH_USDC-29JAN27-1600-P": {"history": FLAT, "price": 0.2, "delta": -0.5}}
        intents = bot.decide({}, qm, 100_000.0, {})
        syms = [i["symbol"] for i in intents]
        self.assertIn("BTC_USDC-29JAN27-50000-C", syms)
        self.assertNotIn("BTC_USDC-29JAN27-50000-P", syms)
        self.assertNotIn("ETH_USDC-29JAN27-1600-P", syms)
        self.assertTrue(all(i["action"] == "buy" for i in intents))
        self.assertEqual(intents[0]["position_effect"], "open")

    def test_respects_max_names(self):
        qm = {f"SYM{i}": {"history": UP, "price": UP[-1], "delta": 0.5} for i in range(10)}
        intents = bot.decide({}, qm, 100_000.0, {})
        self.assertEqual(len(intents), risk.MAX_NAMES)

    def test_total_notional_within_gross_cap(self):
        qm = {f"SYM{i}": {"history": UP, "price": UP[-1], "delta": 0.5} for i in range(10)}
        intents = bot.decide({}, qm, 100_000.0, {})
        self.assertLessEqual(sum(i["notional"] for i in intents), 100_000.0 * risk.MAX_GROSS_EXPOSURE + 1e-6)

    def test_exit_stop_loss(self):
        positions = {"BTC_USDC-29JAN27-50000-C": {"symbol": "BTC_USDC-29JAN27-50000-C", "qty": "0.1", "mark_price": "0.035"}}
        qm = {"BTC_USDC-29JAN27-50000-C": {"history": [0.06] * 79 + [0.035], "price": 0.035, "delta": 0.3}}
        intents = bot.decide(positions, qm, 100_000.0, {"BTC_USDC-29JAN27-50000-C": 0.06})
        sells = [i for i in intents if i.get("close")]
        self.assertEqual(len(sells), 1)
        self.assertEqual(sells[0]["why"], "stop_loss")
        self.assertEqual(sells[0]["action"], "sell")

    def test_exit_on_signal_flip(self):
        positions = {"BTC_USDC-29JAN27-50000-C": {"symbol": "BTC_USDC-29JAN27-50000-C", "qty": "0.1", "mark_price": str(DOWN[-1])}}
        qm = {"BTC_USDC-29JAN27-50000-C": {"history": DOWN, "price": DOWN[-1], "delta": 0.3}}
        intents = bot.decide(positions, qm, 100_000.0, {"BTC_USDC-29JAN27-50000-C": DOWN[-1]})
        sells = [i for i in intents if i.get("close")]
        self.assertEqual(len(sells), 1)
        self.assertEqual(sells[0]["why"], "signal_flip")

    def test_neutral_score_does_not_exit(self):
        # A very mild uptrend whose score sits inside the neutral band (direction 0)
        # must NOT close a long: that is hysteresis, not a reversal.
        neutral_up = [0.2 * (1.0001 ** i) * (1.002 if i % 2 == 0 else 0.998) for i in range(80)]
        with self.subTest("neutral"):
            from strategy import signals
            self.assertEqual(signals.trend_direction(signals.momentum_score(neutral_up, 24, 24), risk.TREND_THRESHOLD), 0)
        positions = {"BTC_USDC-29JAN27-50000-C": {"symbol": "BTC_USDC-29JAN27-50000-C", "qty": "0.1", "mark_price": str(neutral_up[-1])}}
        qm = {"BTC_USDC-29JAN27-50000-C": {"history": neutral_up, "price": neutral_up[-1], "delta": 0.3}}
        intents = bot.decide(positions, qm, 100_000.0, {"BTC_USDC-29JAN27-50000-C": neutral_up[-1]})
        sells = [i for i in intents if i.get("close")]
        self.assertEqual(sells, [])

    def test_no_duplicate_entry_for_held_symbol(self):
        positions = {"BTC_USDC-29JAN27-50000-C": {"symbol": "BTC_USDC-29JAN27-50000-C", "qty": "0.1", "mark_price": str(UP[-1])}}
        qm = {"BTC_USDC-29JAN27-50000-C": {"history": UP, "price": UP[-1], "delta": 0.5}}
        intents = bot.decide(positions, qm, 100_000.0, {"BTC_USDC-29JAN27-50000-C": UP[-1]})
        self.assertFalse([i for i in intents if not i.get("close")])

    def test_pending_symbol_is_skipped(self):
        qm = {"A": {"history": UP, "price": UP[-1], "delta": 0.5}, "B": {"history": UP, "price": UP[-1], "delta": 0.5}}
        intents = bot.decide({}, qm, 100_000.0, {}, pending_symbols={"A"})
        self.assertEqual([i["symbol"] for i in intents], ["B"])

    def test_cooldown_blocks_reentry(self):
        sym = "BTC_USDC-29JAN27-50000-C"
        qm = {sym: {"history": UP, "price": UP[-1], "delta": 0.5}}
        blocked = bot.decide({}, qm, 100_000.0, {}, now_ts=1_000_000.0,
                              cooldown_until={sym: 1_000_000.0 + 3600})
        self.assertEqual(blocked, [])
        allowed = bot.decide({}, qm, 100_000.0, {}, now_ts=1_000_000.0 + 3601,
                              cooldown_until={sym: 1_000_000.0 + 3600})
        self.assertEqual(len(allowed), 1)

    def test_second_tranche_after_interval(self):
        sym = "BTC_USDC-29JAN27-50000-C"
        positions = {sym: {"symbol": sym, "qty": "0.1", "mark_price": str(UP[-1])}}
        ent = {sym: UP[-1], sym + ":at": 1_000_000.0}
        qm = {sym: {"history": UP, "price": UP[-1], "delta": 0.5}}
        early = bot.decide(positions, qm, 100_000.0, ent, None, {sym: 1}, now_ts=1_000_000.0 + 10)
        self.assertEqual(early, [])
        late = bot.decide(positions, qm, 100_000.0, ent, None, {sym: 1}, now_ts=1_000_000.0 + bot.TRANCHE_INTERVAL_SEC + 1)
        self.assertEqual(len(late), 1)
        self.assertIn("tranche2", late[0]["why"])


if __name__ == "__main__":
    unittest.main()
