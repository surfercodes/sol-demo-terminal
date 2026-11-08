import unittest
from decimal import Decimal

from market_utils import (
    human_amount,
    normalize_candles,
    parse_sse_block,
    raw_amount,
    simulated_fill_price,
    validate_jupiter_quote,
)


class PrecisionTests(unittest.TestCase):
    def test_raw_amount_uses_token_decimals_without_float_rounding(self):
        self.assertEqual(raw_amount("0.123456789", 9), 123456789)
        self.assertEqual(str(human_amount("123456789", 9)), "0.123456789")

    def test_raw_amount_rejects_excessive_decimals_and_non_positive_values(self):
        with self.assertRaises(ValueError):
            raw_amount("0", 9)
        with self.assertRaises(ValueError):
            raw_amount("1", 19)

    def test_buy_fill_price_uses_decimals_for_both_sides(self):
        # 0.5 SOL (9 decimals) buys 2.5 tokens (6 decimals): 0.2 SOL/token.
        self.assertEqual(
            simulated_fill_price("500000000", "2500000", 9, 6),
            Decimal("0.2"),
        )


class ProviderValidationTests(unittest.TestCase):
    def test_jupiter_quote_accepts_negative_price_impact(self):
        # Jupiter documents adverse impact as a negative fraction.
        quote = {"inputMint": "SOL", "outputMint": "TOKEN", "inAmount": "1000000000",
                 "outAmount": "2500000", "priceImpactPct": "-0.0001311599520149334"}
        validate_jupiter_quote(quote, "SOL", "TOKEN", "1000000000", 100, 105)
        quote["priceImpactPct"] = "-0.4"
        validate_jupiter_quote(quote, "SOL", "TOKEN", "1000000000", 100, 105)

    def test_jupiter_quote_rejects_extreme_or_garbage_price_impact(self):
        base = {"inputMint": "SOL", "outputMint": "TOKEN", "inAmount": "1000000000", "outAmount": "2500000"}
        for bad in ("-1.5", "2", "abc", "NaN"):
            with self.assertRaises(ValueError):
                validate_jupiter_quote(dict(base, priceImpactPct=bad), "SOL", "TOKEN", "1000000000", 100, 105)
        validate_jupiter_quote(dict(base), "SOL", "TOKEN", "1000000000", 100, 105)  # absent is allowed

    def test_jupiter_quote_requires_matching_mints_and_amount(self):
        quote = {"inputMint": "SOL", "outputMint": "TOKEN", "inAmount": "1000000000",
                 "outAmount": "2500000", "priceImpactPct": "0.01"}
        validate_jupiter_quote(quote, "SOL", "TOKEN", "1000000000", 100, 105)
        with self.assertRaises(ValueError):
            validate_jupiter_quote(quote, "SOL", "OTHER", "1000000000", 100, 105)
        with self.assertRaises(ValueError):
            validate_jupiter_quote(quote, "SOL", "TOKEN", "2000000000", 100, 105)

    def test_jupiter_quote_rejects_missing_output_and_expired_quote(self):
        quote = {"inputMint": "SOL", "outputMint": "TOKEN", "inAmount": "1", "outAmount": "0"}
        with self.assertRaises(ValueError):
            validate_jupiter_quote(quote, "SOL", "TOKEN", "1", 100, 101)
        quote["outAmount"] = "2"
        with self.assertRaises(ValueError):
            validate_jupiter_quote(quote, "SOL", "TOKEN", "1", 100, 116)

    def test_sse_parser_accepts_event_and_data_in_either_order(self):
        for block in (
            'event: pool_reserves\ndata: {"pool_id":"pool"}',
            'data: {"pool_id":"pool"}\nevent: pool_reserves',
        ):
            event, data = parse_sse_block(block)
            self.assertEqual(event, "pool_reserves")
            self.assertEqual(data["pool_id"], "pool")


class CandleTests(unittest.TestCase):
    def test_candles_are_sorted_and_duplicate_timestamps_replaced(self):
        rows = [
            {"t": 20, "o": 2, "h": 4, "l": 1, "c": 3},
            {"t": 10, "o": 1, "h": 2, "l": 0.5, "c": 1.5},
            {"t": 20, "o": 3, "h": 5, "l": 2, "c": 4},
        ]
        result = normalize_candles(rows)
        self.assertEqual([c["t"] for c in result], [10, 20])
        self.assertEqual(result[-1]["o"], 3)

    def test_candles_reject_invalid_ohlc(self):
        rows = [{"t": 1, "o": 4, "h": 2, "l": 1, "c": 3},
                {"t": 2, "o": 2, "h": 3, "l": 1, "c": 2}]
        self.assertEqual([c["t"] for c in normalize_candles(rows)], [2])


if __name__ == "__main__":
    unittest.main()
