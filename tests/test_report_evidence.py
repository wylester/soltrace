"""公开证据白名单与数值一致性测试，数据均为模拟。"""

import json
import unittest
from copy import deepcopy
from decimal import Decimal

from backend.report_evidence import EvidenceError, build_report_evidence


WALLET = "A" * 32
PEER = "B" * 32


def sample_input():
    market = {
        "coin_id": "solana", "source": "coingecko", "price_usd": Decimal("12.34567890123456789"),
        "price_updated_at": 1_800_000_000, "fetched_at": 1_800_000_022,
        "volume_24h_usd": Decimal("101.90"),
    }
    event = {
        "signature": "C" * 88, "instruction_index": 5, "block_time": 1_799_000_000,
        "source": WALLET, "destination": PEER, "direction": "out", "amount_lamports": 2_000_000_000,
        "amount_usd": Decimal("24.69135780246913578"), "threshold_usd": Decimal("20"),
        "threshold_status": "matched", "valuation_basis": "market_price_at_fetch",
        "price_usd": market["price_usd"], "price_updated_at": market["price_updated_at"],
        "price_fetched_at": market["fetched_at"], "market_data_source": "coingecko",
    }
    return event, market


class TestReportEvidence(unittest.TestCase):
    def test_matched_evidence_has_stable_fields_and_keeps_precision(self):
        event, market = sample_input()
        before = deepcopy((event, market))
        evidence = build_report_evidence(event, market, WALLET, mode="replay")

        self.assertEqual(evidence.keys(), {"mode", "E1", "E2", "E3", "E4"})
        self.assertEqual(evidence["mode"], "replay")
        self.assertEqual(evidence["E1"]["amount_sol"], "2.000000000")
        self.assertEqual(evidence["E1"]["wallet_address"], WALLET)
        self.assertEqual(evidence["E2"]["price_usd"], "12.34567890123456789")
        self.assertEqual(evidence["E2"]["volume_24h_usd"], "101.90")
        self.assertIsNone(evidence["E2"]["market_cap_usd"])
        self.assertEqual(evidence["E3"]["amount_usd"], "24.69135780246913578")
        self.assertEqual(len(evidence["E4"]["limitations"]), 3)
        self.assertEqual(json.loads(json.dumps(evidence)), evidence)
        self.assertEqual((event, market), before)

    def test_no_evidence_for_non_matching_statuses(self):
        for status in ("unknown", "not_matched", "excluded_self"):
            with self.subTest(status=status):
                event, market = sample_input()
                event["threshold_status"] = status
                self.assertIsNone(build_report_evidence(event, market, WALLET, mode="live"))

    def test_mismatched_price_times_and_sources_are_rejected(self):
        for key, value in (("price_usd", Decimal("12")), ("price_updated_at", 1_799_000_002),
                           ("fetched_at", 1_800_000_023), ("source", "unverified"),
                           ("coin_id", "bitcoin")):
            with self.subTest(field=key):
                event, market = sample_input()
                market[key] = value
                with self.assertRaises(EvidenceError):
                    build_report_evidence(event, market, WALLET, mode="replay")

    def test_fields_outside_whitelist_are_excluded(self):
        event, market = sample_input()
        for container in (event, market):
            for key in ("memo", "http_response", "rpc_response", "OPENROUTER_API_KEY", "market_data_error"):
                container[key] = "OFFLINE_PRIVATE_MARKER"
        evidence = build_report_evidence(event, market, WALLET, mode="live")
        self.assertNotIn("OFFLINE_PRIVATE_MARKER", json.dumps(evidence))
        self.assertEqual(evidence["mode"], "live")

    def test_invalid_public_fields_or_mode_raise(self):
        event, market = sample_input()
        with self.assertRaises(EvidenceError):
            build_report_evidence(event, market, PEER, mode="replay")
        with self.assertRaises(EvidenceError):
            build_report_evidence(event, market, WALLET, mode="unspecified")
        event["signature"] = "not a transaction"
        with self.assertRaises(EvidenceError):
            build_report_evidence(event, market, WALLET, mode="live")
