"""模拟市场快照和固定时间的离线估值测试。"""

import unittest
from copy import deepcopy
from decimal import Decimal, localcontext
from unittest.mock import patch

from backend.valuation import value_transfer


NOW = 1_800_000_000


def mock_event(amount=2_500_000_000, direction="out"):
    return {
        "signature": "mock-tx",
        "block_time": NOW - 1_000,
        "amount_lamports": amount,
        "direction": direction,
        "fee_lamports": 5_000,
        "wallet_balance_change_lamports": -2_500_005_000,
    }


def mock_snapshot(price=Decimal("160"), updated_at=NOW - 20):
    return {"coin_id": "solana", "price_usd": price, "price_updated_at": updated_at,
            "fetched_at": NOW - 1, "source": "coingecko"}


class TestValuation(unittest.TestCase):
    def setUp(self):
        self.event = mock_event()
        self.snapshot = mock_snapshot()

    def value(self, threshold="400", **kwargs):
        return value_transfer(self.event, self.snapshot, threshold, now=NOW, **kwargs)

    def test_estimate_and_preserve_price_metadata(self):
        result = self.value()
        self.assertEqual(result["amount_usd"], Decimal("400"))
        self.assertEqual(result["price_usd"], Decimal("160"))
        self.assertEqual(result["price_updated_at"], NOW - 20)
        self.assertEqual(result["price_fetched_at"], NOW - 1)
        self.assertEqual(result["block_time"], NOW - 1_000)
        self.assertEqual(result["valuation_basis"], "market_price_at_fetch")
        self.assertEqual(result["market_data_source"], "coingecko")
        self.assertEqual(result["threshold_usd"], Decimal("400"))
        self.assertEqual(result["threshold_status"], "matched")
        self.assertIsNone(result["valuation_error"])

    def test_below_equal_and_above_threshold(self):
        for threshold, status in (("401", "not_matched"), ("400", "matched"), ("399", "matched")):
            with self.subTest(threshold=threshold):
                self.assertEqual(self.value(threshold)["threshold_status"], status)

    def test_near_threshold_is_not_rounded(self):
        self.event = mock_event(amount=1_000_000_000, direction="in")
        self.snapshot["price_usd"] = Decimal("99.9999999999999999999999999999999")
        with localcontext() as context:
            context.prec = 6
            result = self.value("100")
        self.assertEqual(result["amount_usd"], self.snapshot["price_usd"])
        self.assertEqual(result["threshold_status"], "not_matched")

    def test_missing_market_keeps_event_and_error_reason(self):
        self.snapshot = None
        result = self.value(market_data_error="CoinGecko HTTP 429")
        self.assertEqual(result["threshold_status"], "unknown")
        self.assertIsNone(result["amount_usd"])
        self.assertIsNone(result["price_usd"])
        self.assertEqual(result["valuation_error"], "CoinGecko HTTP 429")
        for field, value in self.event.items():
            self.assertEqual(result[field], value)
        self.assertEqual(self.value()["valuation_error"], "市场数据不可用")

    def test_missing_or_invalid_price_is_unknown(self):
        for price in (None, 0, "-10", Decimal("Infinity"), Decimal("NaN"), "bad", True):
            with self.subTest(price=price):
                self.snapshot = mock_snapshot(price)
                result = self.value()
                self.assertEqual(result["threshold_status"], "unknown")
                self.assertIsNone(result["price_usd"])
                self.assertIsNone(result["amount_usd"])
                self.assertIsNotNone(result["valuation_error"])

    def test_stale_price_uses_update_time_not_recent_fetch(self):
        self.snapshot["price_updated_at"] = NOW - 301
        self.snapshot["fetched_at"] = NOW
        with patch("backend.valuation.time", return_value=NOW):
            result = value_transfer(self.event, self.snapshot, "400")
        self.assertEqual(result["threshold_status"], "unknown")
        self.assertIsNone(result["amount_usd"])
        self.assertEqual(result["price_usd"], Decimal("160"))
        self.assertEqual(result["valuation_error"], "SOL 美元价格已过期")

    def test_price_age_limit_includes_boundary_and_can_be_configured(self):
        self.snapshot["price_updated_at"] = NOW - 300
        self.assertEqual(self.value()["threshold_status"], "matched")
        self.assertEqual(self.value(max_price_age_seconds=299)["threshold_status"], "unknown")

    def test_missing_or_impossible_update_time_is_unknown(self):
        for updated_at in (None, NOW + 1, NOW, "1800000000"):
            with self.subTest(updated_at=updated_at):
                self.snapshot["price_updated_at"] = updated_at
                result = self.value()
                self.assertEqual(result["threshold_status"], "unknown")
                self.assertIsNone(result["amount_usd"])
                self.assertEqual(result["valuation_error"], "价格更新时间缺失或无效")

    def test_self_transfer_excluded_even_if_price_unavailable(self):
        self.event = mock_event(direction="self")
        self.assertEqual(self.value()["threshold_status"], "excluded_self")
        self.snapshot = None
        result = self.value()
        self.assertEqual(result["threshold_status"], "excluded_self")
        self.assertIsNone(result["amount_usd"])
        self.assertIsNotNone(result["valuation_error"])

    def test_does_not_modify_event_or_market_snapshot(self):
        event_before, market_before = deepcopy((self.event, self.snapshot))
        result = self.value()
        self.assertIsNot(result, self.event)
        self.assertEqual(self.event, event_before)
        self.assertEqual(self.snapshot, market_before)

    def test_fee_and_wallet_balance_change_do_not_change_usd_amount(self):
        self.event["fee_lamports"] = 750_000
        self.event["wallet_balance_change_lamports"] = 83
        self.assertEqual(self.value()["amount_usd"], Decimal("400"))

    def test_batch_reuses_one_market_snapshot(self):
        events = [mock_event(1_000_000_000), mock_event(5_000_000_000)]
        results = [value_transfer(event, self.snapshot, 400, now=NOW) for event in events]
        self.assertEqual([row["amount_usd"] for row in results], [Decimal("160"), Decimal("800")])
        self.assertEqual([row["threshold_status"] for row in results], ["not_matched", "matched"])
        self.assertTrue(all(row["price_fetched_at"] == NOW - 1 for row in results))

    def test_threshold_is_required_and_positive(self):
        for threshold in (None, 0, -1, "NaN", Decimal("Infinity"), True):
            with self.subTest(threshold=threshold):
                with self.assertRaisesRegex(ValueError, "threshold_usd"):
                    self.value(threshold)

    def test_invalid_event_or_freshness_configuration_raises(self):
        with self.assertRaisesRegex(ValueError, "max_price_age_seconds"):
            self.value(max_price_age_seconds=-1)
        self.event["amount_lamports"] = -1
        with self.assertRaisesRegex(ValueError, "amount_lamports"):
            self.value()
