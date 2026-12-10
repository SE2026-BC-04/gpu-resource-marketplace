"""Isolated D-PRICE amount vectors from C-ABI UNITS_AND_AMOUNT.md."""

import unittest

from gpu_marketplace.pricing.amount import AmountCalculationError, calculate_amount_base_units


CAP = "1000000000000000000000000"


class AmountVectorTests(unittest.TestCase):
    def calculate(self, price: object, count: object = 1, seconds: object = 1, **changes: object) -> str:
        inputs = dict(
            price_per_gpu_second_base_units=price,
            gpu_count=count,
            duration_seconds=seconds,
            total_gpu_count=2_147_483_647,
            token_supply_cap_base_units=CAP,
        )
        inputs.update(changes)
        return calculate_amount_base_units(**inputs)

    def assert_rejected(self, reason: str, price: object, count: object = 1, seconds: object = 1, **changes: object) -> None:
        with self.assertRaises(AmountCalculationError) as caught:
            self.calculate(price, count, seconds, **changes)
        self.assertEqual(caught.exception.reason, reason)

    def test_approved_amount_vectors_v1_through_v5(self) -> None:
        vectors = (
            ("V1", "1", 1, 1, "1"),
            ("V2", "10000000000000000", 2, 60, "1200000000000000000"),
            ("V3", "3858024691358", 3, 3601, "41678240740740474"),
            ("V4", "1", 2147483647, 2147483647, "4611686014132420609"),
            ("V5", "1000000000000000000", 1, 1000000, CAP),
        )
        for name, price, count, seconds, expected in vectors:
            with self.subTest(vector=name):
                self.assertEqual(self.calculate(price, count, seconds), expected)

    def test_approved_refusal_vectors_v6_through_v8(self) -> None:
        vectors = (
            ("V6", "9999999900000001", 1, 100000001, "AMOUNT_ABOVE_CAP"),
            ("V7", "0", 1, 60, "PRICE_NOT_POSITIVE"),
            ("V8", str(2**256 - 1), 2, 1, "PRICE_ABOVE_CAP"),
        )
        for name, price, count, seconds, reason in vectors:
            with self.subTest(vector=name):
                self.assert_rejected(reason, price, count, seconds)

    def test_unpriced_listing_and_noncanonical_price_are_rejected(self) -> None:
        self.assert_rejected("PRICE_NOT_CONFIGURED", None)
        for price in ("", "01", "+1", "-1", "1.0", "1e3", " 1", "1 ", "1\n", "9" * 79, 1, 1.0, True):
            with self.subTest(price=price):
                self.assert_rejected("INVALID_PRICE_FORMAT", price)

    def test_dimensions_must_be_positive_int32_and_not_boolean(self) -> None:
        for dimension in (0, -1, 2**31, True, 1.0, "1"):
            with self.subTest(dimension=dimension):
                self.assert_rejected("INVALID_GPU_COUNT", "1", dimension)
                self.assert_rejected("INVALID_DURATION", "1", 1, dimension)
                self.assert_rejected("INVALID_LISTING_TOTAL", "1", 1, 1, total_gpu_count=dimension)
        self.assert_rejected("GPU_COUNT_EXCEEDS_LISTING_TOTAL", "1", 3, 1, total_gpu_count=2)

    def test_manifest_cap_is_canonical_and_checked_without_rounding(self) -> None:
        for cap in ("0", "01", "1.0", " 1", 1, True, None, str(2**256)):
            with self.subTest(cap=cap):
                self.assert_rejected("INVALID_TOKEN_CAP", "1", token_supply_cap_base_units=cap)
        self.assertEqual(self.calculate("1", 2, 3, token_supply_cap_base_units="6"), "6")
        self.assert_rejected("AMOUNT_ABOVE_CAP", "1", 2, 4, token_supply_cap_base_units="6")


if __name__ == "__main__":
    unittest.main()
