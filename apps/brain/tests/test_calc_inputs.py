"""Evidence and revision checks for verified calculations."""

import unittest

from brain.answer.calc import Calculation, Input, recompute


class CalculationInputsTest(unittest.TestCase):
    def test_conflicting_copies_withhold_entire_result_in_both_orders(self):
        copies = [Input("a", value, ("s1",)) for value in (4, 20)]
        other = Input("b", 10, ("s2",))
        for pair in (copies, copies[::-1]):
            calc = Calculation("mean", "hours", "orders", [other, *pair])
            self.assertIsNone(calc.result)
            self.assertIsNone(recompute(calc, lambda ids: ids))
            revised = Input("a", 8, ("s3",), revision=1)
            self.assertEqual(Calculation("mean", "hours", "orders", [*pair, revised]).result, 8)

    def test_sourced_copy_remains_required_in_both_orders(self):
        copies = [Input("a", 4, ()), Input("a", 4, ("s1",))]
        for pair in (copies, copies[::-1]):
            calc = Calculation("mean", "hours", "orders", pair)
            self.assertEqual(recompute(calc, lambda ids: ids), 4)
            self.assertIsNone(recompute(calc, lambda ids: ids - {"s1"}))

    def test_unsourced_latest_record_withholds_whole_count(self):
        inputs = [Input("a", 4, ("s1",)), Input("b", 10, ("s2",)), Input("a", 8, (), 1)]
        calc = Calculation("count", "", "orders", inputs)
        self.assertIsNone(calc.result)
        self.assertIsNone(recompute(calc, lambda ids: ids))
