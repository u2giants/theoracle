"""Calculation regressions that do not require the database fixtures."""

from unittest import TestCase

from brain.answer.calc import Calculation, Input, recompute


class CalculationEvidenceTests(TestCase):
    def test_conflicting_copies_withhold_calculation_in_both_orders(self) -> None:
        copies = [Input("PO-1", 4.0, ("src-a",)), Input("PO-1", 20.0, ("src-a",))]
        other = Input("PO-2", 10.0, ("src-b",))
        for order in (copies, copies[::-1]):
            calc = Calculation("median", "hours", "orders", [*order, other])
            self.assertIsNone(calc.result)
            self.assertIsNone(recompute(calc, lambda ids: ids))

    def test_sourced_copy_requires_visibility_in_both_orders(self) -> None:
        copies = [Input("PO-1", 4.0, ()), Input("PO-1", 4.0, ("src-a",))]
        for order in (copies, copies[::-1]):
            calc = Calculation("median", "hours", "orders", order)
            self.assertEqual(recompute(calc, lambda ids: ids), 4.0)
            self.assertIsNone(recompute(calc, lambda ids: set()))

    def test_record_without_evidence_withholds_entire_calculation(self) -> None:
        inputs = [Input("PO-1", 4.0, ()), Input("PO-2", 10.0, ("src-b",))]
        calc = Calculation("count", "orders", "orders", inputs)
        self.assertIsNone(calc.result)
        self.assertIsNone(recompute(calc, lambda ids: ids))
