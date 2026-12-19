from decimal import Decimal

from django.test import SimpleTestCase

from wallet.clients.money import MAX_INT64, decimal_to_minor, format_minor, minor_to_decimal


class MoneyHelpersTests(SimpleTestCase):
    def test_decimal_to_minor_valid(self):
        self.assertEqual(decimal_to_minor(Decimal("0.01")), 1)
        self.assertEqual(decimal_to_minor(Decimal("15.50")), 1550)
        self.assertEqual(decimal_to_minor(Decimal("100")), 10000)
        self.assertEqual(decimal_to_minor(Decimal("123456.78")), 12345678)

    def test_decimal_to_minor_rejects_invalid_values(self):
        invalid_cases = [
            Decimal("0"),
            Decimal("-5.00"),
            Decimal("1.005"),
            Decimal("NaN"),
            Decimal("Infinity"),
            Decimal(MAX_INT64),  # * 100 overflows int64
        ]
        for value in invalid_cases:
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    decimal_to_minor(value)

    def test_minor_to_decimal(self):
        self.assertEqual(minor_to_decimal(0), Decimal("0.00"))
        self.assertEqual(minor_to_decimal(1550), Decimal("15.50"))
        self.assertEqual(minor_to_decimal(-505), Decimal("-5.05"))

    def test_format_minor(self):
        self.assertEqual(format_minor(150050, "RUB"), "1 500.50 RUB")
        self.assertEqual(format_minor(1500, "USD", signed=True), "+15.00 USD")
        self.assertEqual(format_minor(-1500, "USD", signed=True), "-15.00 USD")
        self.assertEqual(format_minor(0, "EUR", signed=True), "0.00 EUR")
