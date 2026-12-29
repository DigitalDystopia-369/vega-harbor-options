"""Offline unit tests for the Vega Harbor Options signal library.

Run: python -m unittest discover -s tests -v   (from the repository root)
"""

from __future__ import annotations

import math
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from strategy import quotes, risk, signals

UP = [0.05 * (1.01 ** i) for i in range(80)]
DOWN = [0.50 * (0.99 ** i) for i in range(80)]
FLAT = [0.20] * 80


class TestSignals(unittest.TestCase):
    def test_log_returns(self):
        r = signals.log_returns([1.0, 1.1, 1.21])
        self.assertEqual(len(r), 2)
        self.assertAlmostEqual(r[0], math.log(1.1), places=9)

    def test_volatility_zero_on_flat(self):
        self.assertAlmostEqual(signals.volatility([0.2] * 50, 24), 0.0, places=12)

    def test_volatility_none_when_short(self):
        self.assertIsNone(signals.volatility([0.2, 0.21], 24))

    def test_momentum_sign(self):
        self.assertGreater(signals.momentum_score(UP, 24, 24), 0.0)
        self.assertLess(signals.momentum_score(DOWN, 24, 24), 0.0)
        self.assertEqual(signals.momentum_score(FLAT, 24, 24), 0.0)
        self.assertEqual(signals.momentum_score([0.2, 0.3], 24, 24), 0.0)

    def test_trend_direction(self):
        self.assertEqual(signals.trend_direction(0.5), 1)
        self.assertEqual(signals.trend_direction(-0.5), -1)
        self.assertEqual(signals.trend_direction(0.01), 0)

    def test_pick_direction(self):
        self.assertEqual(signals.pick_direction(0.5, 1), "C")
        self.assertEqual(signals.pick_direction(-0.5, 1), "P")
        self.assertEqual(signals.pick_direction(0.5, -1), "P")
        self.assertEqual(signals.pick_direction(-0.5, -1), "C")
        self.assertIsNone(signals.pick_direction(0.5, 0))
        self.assertIsNone(signals.pick_direction(None, 1))

    def test_drawdown_and_guard(self):
        self.assertAlmostEqual(signals.max_drawdown([1.0, 1.2, 0.9, 1.3]), 0.25)
        self.assertEqual(signals.drawdown_guard([0.5, 0.51, 0.52], 0.25, 0.60), 1.0)
        self.assertEqual(signals.drawdown_guard([1.0, 0.3], 0.25, 0.60), 0.0)
        g = signals.drawdown_guard([1.0, 0.7], 0.25, 0.60)
        self.assertGreater(g, 0.0)
        self.assertLess(g, 1.0)

    def test_position_target_zero_below_threshold(self):
        self.assertEqual(signals.position_target(0.001, 1.0, 100000.0, 0.06), 0.0)

    def test_position_target_inverse_vol(self):
        hi = signals.position_target(0.5, 2.0, 100000.0, 0.06, max_weight=1.0, target_vol=1.0)
        lo = signals.position_target(0.5, 1.0, 100000.0, 0.06, max_weight=1.0, target_vol=1.0)
        self.assertLess(hi, lo)
        self.assertGreater(hi, 0.0)

    def test_tranche_notional(self):
        self.assertAlmostEqual(signals.tranche_notional(10000.0, 0), 5000.0)
        self.assertAlmostEqual(signals.tranche_notional(10000.0, 1), 5000.0)
        self.assertEqual(signals.tranche_notional(10000.0, 2), 0.0)

    def test_unit_multiplier(self):
        self.assertEqual(signals.unit_multiplier("AAPL270115C00200000"), 100)
        self.assertEqual(signals.unit_multiplier("BTC_USDC-29JAN27-50000-C"), 1)
        self.assertEqual(signals.unit_multiplier("ETH_USDC-29JAN27-1600-P"), 1)


class TestRisk(unittest.TestCase):
    def test_allowed_notional_gross_cap(self):
        self.assertAlmostEqual(risk.allowed_notional(100000.0, 0.0, 0.05), 10000.0)
        self.assertAlmostEqual(risk.allowed_notional(100000.0, 48000.0, 0.05), 2000.0)
        self.assertEqual(risk.allowed_notional(100000.0, 50000.0, 0.05), 0.0)

    def test_should_exit(self):
        self.assertEqual(risk.should_exit(1.0, 0.60), "stop_loss")
        self.assertEqual(risk.should_exit(1.0, 1.90), "take_profit")
        self.assertIsNone(risk.should_exit(1.0, 1.05))

    def test_clamp_weight(self):
        self.assertEqual(risk.clamp_weight(0.9), risk.MAX_SINGLE_WEIGHT)
        self.assertEqual(risk.clamp_weight(-0.1), 0.0)

    def test_floor_qty(self):
        self.assertEqual(risk.floor_qty(0.12345, 2), "0.12")
        self.assertEqual(risk.floor_qty(123.9, 0), "123")
        self.assertEqual(risk.floor_qty(1.999, 1), "1.9")

    def test_contracts_for_notional_deribit(self):
        # $6000 notional, unit value $1100 per contract -> 5.45 floored to 2 decimals
        self.assertEqual(risk.contracts_for_notional(6000.0, 1100.0, 2), "5.45")
        # notional below one increment -> 0
        self.assertEqual(risk.contracts_for_notional(10.0, 1100.0, 2), "0.00")
        # invalid unit value -> "0"
        self.assertEqual(risk.contracts_for_notional(100.0, 0.0, 2), "0")

    def test_contracts_for_notional_us_listed(self):
        # US option priced $2.50/share, 100 shares = $250 per contract
        self.assertEqual(risk.contracts_for_notional(1000.0, 250.0, 0), "4")


class TestQuotesHelpers(unittest.TestCase):
    def test_is_occ(self):
        self.assertTrue(quotes.is_occ("AAPL270115C00200000"))
        self.assertFalse(quotes.is_occ("BTC_USDC-29JAN27-50000-C"))

    def test_deribit_instrument(self):
        self.assertEqual(quotes.deribit_instrument("BTC_USDC-29JAN27-50000-C"), "BTC-29JAN27-50000-C")
        self.assertEqual(quotes.deribit_instrument("ETH_USDC-29JAN27-1600-P"), "ETH-29JAN27-1600-P")

    def test_ticker_price_prefers_mid(self):
        self.assertAlmostEqual(quotes.ticker_price({"best_bid_price": 1.0, "best_ask_price": 2.0, "mark_price": 1.4}), 1.5)

    def test_ticker_price_falls_back_to_mark(self):
        self.assertAlmostEqual(quotes.ticker_price({"best_bid_price": None, "best_ask_price": 2.0, "mark_price": 1.4}), 1.4)

    def test_ticker_delta(self):
        self.assertAlmostEqual(quotes.ticker_delta({"greeks": {"delta": 0.42}}), 0.42)
        self.assertIsNone(quotes.ticker_delta({}))


if __name__ == "__main__":
    unittest.main()
