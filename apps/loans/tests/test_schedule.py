import datetime
from decimal import Decimal

from django.test import SimpleTestCase

from apps.loans.schedule import add_months, build_schedule, total_cost

D = datetime.date


class ScheduleTests(SimpleTestCase):
    def test_add_months_wraps_years(self):
        self.assertEqual(add_months(D(2026, 11, 1), 3), D(2027, 2, 1))
        self.assertEqual(add_months(D(2026, 1, 1), 0), D(2026, 1, 1))
        self.assertEqual(add_months(D(2026, 12, 1), 13), D(2028, 1, 1))

    def test_annuity_principal_is_fully_repaid_and_payments_are_stable(self):
        rows = build_schedule(Decimal("1000000"), Decimal("2"), 12, D(2026, 4, 1), "annuity")
        self.assertEqual(len(rows), 12)
        self.assertEqual(sum(r["principal"] for r in rows), Decimal("1000000"))
        monthly = Decimal("1000000") * (Decimal("0.02") / 12) / (1 - (1 + Decimal("0.02") / 12) ** -12)
        for r in rows[:-1]:
            self.assertAlmostEqual(float(r["amount"]), float(monthly), delta=1.0)
        self.assertAlmostEqual(float(rows[-1]["amount"]), float(monthly), delta=12.0)  # la dernière absorbe les arrondis
        self.assertEqual([r["period"] for r in rows][:3], [D(2026, 4, 1), D(2026, 5, 1), D(2026, 6, 1)])
        self.assertEqual(rows[-1]["period"], D(2027, 3, 1))
        self.assertTrue(all(r["interest"] >= 0 and r["amount"] == r["principal"] + r["interest"] for r in rows))
        self.assertGreater(rows[0]["interest"], rows[-1]["interest"])  # intérêts décroissants sur capital restant dû

    def test_amounts_are_whole_francs(self):
        for r in build_schedule(Decimal("333333"), Decimal("2"), 7, D(2026, 1, 1)):
            for key in ("principal", "interest", "amount"):
                self.assertEqual(r[key], r[key].to_integral_value())

    def test_zero_rate_gives_equal_parts_with_remainder_on_last(self):
        rows = build_schedule(Decimal("100000"), Decimal("0"), 3, D(2026, 1, 1))
        self.assertEqual([r["amount"] for r in rows], [Decimal("33333"), Decimal("33333"), Decimal("33334")])
        self.assertEqual(total_cost(rows), Decimal("100000"))

    def test_simple_method(self):
        rows = build_schedule(Decimal("1200000"), Decimal("2"), 12, D(2026, 1, 1), "simple")
        self.assertEqual(sum(r["principal"] for r in rows), Decimal("1200000"))
        self.assertEqual(sum(r["interest"] for r in rows), Decimal("24000"))  # 1 200 000 × 2 % × 12/12
        self.assertEqual({r["principal"] for r in rows[:-1]}, {Decimal("100000")})

    def test_single_installment_and_invalid_input(self):
        rows = build_schedule(Decimal("50000"), Decimal("0"), 1, D(2026, 3, 1))
        self.assertEqual((len(rows), rows[0]["amount"], rows[0]["period"]), (1, Decimal("50000"), D(2026, 3, 1)))
        with self.assertRaises(ValueError):
            build_schedule(Decimal("50000"), Decimal("2"), 0, D(2026, 3, 1))

    def test_total_cost_exceeds_principal_when_rate_positive(self):
        rows = build_schedule(Decimal("600000"), Decimal("2"), 6, D(2026, 1, 1))
        self.assertGreater(total_cost(rows), Decimal("600000"))
        self.assertLess(total_cost(rows) - Decimal("600000"), Decimal("6000"))
