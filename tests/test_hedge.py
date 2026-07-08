from __future__ import annotations

import unittest

from hedge import (
    equal_profit_contracts,
    fill_from_book,
    kalshi_taker_fee,
    outcome_profits,
    recommend_hedge,
    recommend_hedge_from_book,
)


class FeeTests(unittest.TestCase):
    def test_fee_rounds_up_to_next_cent_per_order(self):
        # 0.07 * 15 * 0.40 * 0.60 = 0.252 -> $0.26
        self.assertEqual(kalshi_taker_fee(0.40, 15), 0.26)
        # exact cent boundary stays put: 0.07 * 100 * 0.25 = 1.75
        self.assertEqual(kalshi_taker_fee(0.50, 100), 1.75)

    def test_fee_zero_contracts(self):
        self.assertEqual(kalshi_taker_fee(0.50, 0), 0.0)

    def test_fee_rejects_invalid_price(self):
        with self.assertRaises(ValueError):
            kalshi_taker_fee(0.0)
        with self.assertRaises(ValueError):
            kalshi_taker_fee(1.0)


class SolverTests(unittest.TestCase):
    def test_cash_lock_design_doc_example(self):
        # trading_design.md §2.4: d=2.70, S=$25, p=$0.55
        result = recommend_hedge(hr_odds=2.70, stake=25, kalshi_price=0.55, stake_type="cash")
        self.assertEqual(result.contracts, 67)
        self.assertAlmostEqual(result.fee, 1.17)
        self.assertAlmostEqual(result.hard_rock_wins_profit, 4.48, places=2)
        self.assertAlmostEqual(result.kalshi_wins_profit, 3.98, places=2)
        self.assertAlmostEqual(result.locked_profit, 3.98, places=2)
        self.assertAlmostEqual(result.total_outlay, 25 + 36.85 + 1.17, places=2)

    def test_cash_equal_profit_when_target_is_integer(self):
        # C* = S*d = 20 exactly
        result = outcome_profits(hr_odds=2.0, stake=10, kalshi_price=0.45, contracts=20, stake_type="cash")
        self.assertAlmostEqual(result.hard_rock_wins_profit, result.kalshi_wins_profit, places=9)
        self.assertAlmostEqual(result.locked_profit, 0.65, places=2)

    def test_bonus_branch_matches_legacy_behavior(self):
        # legacy test values: d=2.50, B=$10, p=$0.40 -> 15 contracts
        result = recommend_hedge(hr_odds=2.50, stake=10, kalshi_price=0.40, stake_type="bonus")
        self.assertEqual(result.contracts, 15)
        self.assertAlmostEqual(result.hard_rock_wins_profit, result.kalshi_wins_profit, places=9)
        self.assertAlmostEqual(result.locked_profit, 8.74, places=2)
        # bonus stake is not cash at risk
        self.assertAlmostEqual(result.total_outlay, result.kalshi_cost + result.fee, places=9)

    def test_bonus_conversion_design_doc_example(self):
        # trading_design.md §2.4: B=$25 at d=3.00, p=$0.68 -> 61% conversion
        result = recommend_hedge(hr_odds=3.00, stake=25, kalshi_price=0.68, stake_type="bonus")
        self.assertEqual(result.contracts, 50)
        self.assertAlmostEqual(result.locked_profit, 15.23, places=2)

    def test_equal_profit_targets(self):
        self.assertAlmostEqual(equal_profit_contracts(2.7, 25, "cash"), 67.5)
        self.assertAlmostEqual(equal_profit_contracts(3.0, 25, "bonus"), 50.0)

    def test_validation_errors(self):
        with self.assertRaises(ValueError):
            recommend_hedge(hr_odds=1.0, stake=10, kalshi_price=0.5)
        with self.assertRaises(ValueError):
            recommend_hedge(hr_odds=2.0, stake=0, kalshi_price=0.5)
        with self.assertRaises(ValueError):
            recommend_hedge(hr_odds=2.0, stake=10, kalshi_price=0.5, stake_type="freeroll")
        with self.assertRaises(ValueError):
            outcome_profits(hr_odds=2.0, stake=10, kalshi_price=0.5, contracts=-1)


class BookTests(unittest.TestCase):
    LEVELS = [(0.55, 40), (0.56, 50)]

    def test_fill_walks_levels_with_per_level_fees(self):
        fill = fill_from_book(self.LEVELS, 67)
        self.assertEqual(fill.contracts, 67)
        self.assertFalse(fill.exhausted)
        self.assertAlmostEqual(fill.cost, 40 * 0.55 + 27 * 0.56, places=9)
        # ceil(0.07*40*0.55*0.45)=0.70, ceil(0.07*27*0.56*0.44)=0.47
        self.assertAlmostEqual(fill.fee, 0.70 + 0.47, places=9)

    def test_fill_reports_exhausted_book(self):
        fill = fill_from_book(self.LEVELS, 200)
        self.assertEqual(fill.contracts, 90)
        self.assertTrue(fill.exhausted)

    def test_fill_takes_whole_contracts_from_fractional_levels(self):
        fill = fill_from_book([(0.55, 40.0), (0.56, 50.27), (0.57, 0.9)], 200)
        self.assertEqual(fill.contracts, 90)
        self.assertTrue(fill.exhausted)
        self.assertAlmostEqual(fill.cost, 40 * 0.55 + 50 * 0.56, places=9)

    def test_fill_zero_contracts(self):
        fill = fill_from_book(self.LEVELS, 0)
        self.assertEqual(fill.contracts, 0)
        self.assertEqual(fill.cost, 0.0)
        self.assertEqual(fill.fee, 0.0)
        self.assertFalse(fill.exhausted)

    def test_recommend_from_deep_book_matches_scalar_solver(self):
        deep = [(0.55, 100)]
        from_book = recommend_hedge_from_book(hr_odds=2.70, stake=25, levels=deep, stake_type="cash")
        scalar = recommend_hedge(hr_odds=2.70, stake=25, kalshi_price=0.55, stake_type="cash")
        self.assertEqual(from_book.contracts, scalar.contracts)
        self.assertAlmostEqual(from_book.locked_profit, scalar.locked_profit, places=9)

    def test_recommend_from_book_caps_at_depth(self):
        shallow = [(0.55, 30)]
        result = recommend_hedge_from_book(hr_odds=2.70, stake=25, levels=shallow, stake_type="cash")
        self.assertEqual(result.contracts, 30)
        # under-hedged: the Kalshi-wins outcome is the honest minimum
        self.assertLess(result.kalshi_wins_profit, result.hard_rock_wins_profit)

    def test_recommend_from_empty_book_raises(self):
        with self.assertRaises(ValueError):
            recommend_hedge_from_book(hr_odds=2.70, stake=25, levels=[], stake_type="cash")


if __name__ == "__main__":
    unittest.main()
