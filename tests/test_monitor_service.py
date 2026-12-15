"""使用模拟上游和固定时间验证钱包扫描的完整编排。"""

import io
import json
import unittest
from decimal import Decimal
from unittest.mock import patch

import main
from backend import monitor_service as monitor
from backend.coingecko_client import CoinGeckoHTTPError
from backend.openrouter_client import PRIMARY_MODEL
from backend.rpc_client import RPCHTTPError, RPCNetworkError


WALLET = "EMeWnq5NMc5c5TZVqmdghSBGc7x8rMMzMss5rP8i1hgj"
PEER = "AgmLJBMDCqWynYnQiPCuj9ewsNNsBJXyzoUhD9LJzN51"
SYSTEM = "11111111111111111111111111111111"
NOW = 1_800_000_000
SIGNATURES = ["2" * 88, "3" * 88, "4" * 88]
PRIVATE_MARKER = "DO_NOT_OUTPUT_OFFLINE_TEST_MARKER"


def mock_transaction(signature=SIGNATURES[0], *, slot=120, transfers=(2_000_000_000,)):
    return {
        "slot": slot, "blockTime": NOW - 20,
        "meta": {"err": None, "fee": 5000,
                 "preBalances": [3_000_000_000, 1_000_000_000],
                 "postBalances": [1_000_000_000, 3_000_000_000]},
        "transaction": {"signatures": [signature], "message": {
            "accountKeys": [{"pubkey": WALLET}, {"pubkey": PEER}],
            "instructions": [
                {"programId": SYSTEM, "parsed": {"type": "transfer", "info": {
                    "source": WALLET, "destination": PEER, "lamports": amount,
                }}} for amount in transfers
            ],
        }},
    }


def mock_market():
    return {
        "coin_id": "solana", "source": "coingecko", "price_usd": Decimal("57.52"),
        "market_cap_usd": None, "price_change_24h_pct": Decimal("-0.12"), "volume_24h_usd": None,
        "price_updated_at": NOW - 22, "fetched_at": NOW - 2,
    }


class TestMonitorService(unittest.TestCase):
    def setUp(self):
        common = {
            "get_signatures_for_address": [{"signature": SIGNATURES[0]}],
            "get_transaction": mock_transaction(),
            "get_sol_market_data": mock_market(),
            "generate_report": {"status": "generated", "report": {
                "facts": [], "inferences": [], "unknowns": [],
            }, "attempts": [{"model": PRIMARY_MODEL, "requested_model": PRIMARY_MODEL,
                             "format": "prompt_json", "usage": {"total_tokens": 8}, "error": None}]},
            "time": NOW,
        }
        for name, reply in common.items():
            patcher = patch.object(monitor, name, return_value=reply)
            setattr(self, name, patcher.start())
            self.addCleanup(patcher.stop)

    def check(self, threshold="100", **kwargs):
        return monitor.check_wallet(WALLET, threshold, **kwargs)

    def test_complete_flow_defaults_and_json(self):
        result = self.check()
        self.get_signatures_for_address.assert_called_once_with(WALLET, limit=10)
        self.get_sol_market_data.assert_called_once_with()
        self.generate_report.assert_not_called()
        self.assertEqual(result["outcome"], "matched")
        self.assertEqual(result["coverage"]["transactions_parsed"], 1)
        self.assertEqual(result["market"]["age_seconds"], 22)
        event, = result["events"]
        self.assertEqual(event["amount_usd"], "115.04000000000")
        self.assertEqual(event["evidence"]["E1"]["amount_lamports"], 2_000_000_000)
        self.assertEqual(event["report_status"], "disabled")
        self.assertEqual(json.loads(json.dumps(result, allow_nan=False)), result)

    def test_one_snapshot_and_report_for_newest_event(self):
        self.get_signatures_for_address.return_value = [{"signature": sig} for sig in SIGNATURES[:2]]
        self.get_transaction.side_effect = [
            mock_transaction(slot=119),
            mock_transaction(SIGNATURES[1], slot=120, transfers=(2_000_000_000, 2_000_000_000)),
        ]
        result = self.check(generate_ai_report=True)

        self.get_sol_market_data.assert_called_once()
        self.generate_report.assert_called_once()
        selected = self.generate_report.call_args.args[0]
        self.assertEqual(selected["E1"]["signature"], SIGNATURES[1])
        self.assertEqual(selected["E1"]["instruction_index"], 0)
        self.assertEqual(self.generate_report.call_args.kwargs, {"max_requests": 3})
        self.assertEqual([event["report_status"] for event in result["events"]],
                         ["not_selected", "generated", "not_selected"])
        self.assertEqual(result["threshold_counts"]["matched"], 3)
        self.assertEqual(result["ai_report"]["status"], "generated")
        self.assertEqual(result["ai_report"]["attempts"][0]["usage"], {"total_tokens": 8})

    def test_no_transfer_is_distinct_from_no_threshold_match(self):
        self.get_transaction.return_value = mock_transaction(transfers=())
        no_transfers = self.check(generate_ai_report=True)
        self.assertEqual(no_transfers["outcome"], "no_transfers")
        self.assertEqual(no_transfers["coverage"]["status"], "complete")
        self.assertEqual(no_transfers["events"], [])
        self.get_sol_market_data.assert_not_called()

        self.get_transaction.return_value = mock_transaction()
        no_match = self.check("116", generate_ai_report=True)
        self.assertEqual(no_match["outcome"], "no_matches")
        self.assertEqual(no_match["events"][0]["threshold_status"], "not_matched")
        self.assertIsNone(no_match["events"][0]["evidence"])
        self.generate_report.assert_not_called()

    def test_partial_rpc_and_parse_failure_keep_other_events(self):
        self.get_signatures_for_address.return_value = [{"signature": sig} for sig in SIGNATURES]
        broken = mock_transaction(SIGNATURES[1])
        del broken["meta"]["err"]
        self.get_transaction.side_effect = [RPCNetworkError(PRIVATE_MARKER), broken, mock_transaction(SIGNATURES[2])]
        result = self.check()
        self.assertEqual(result["outcome"], "scan_incomplete")
        self.assertEqual(result["coverage"]["status"], "partial")
        self.assertEqual(result["coverage"]["failed"], 2)
        self.assertEqual(result["coverage"]["details_fetched"], 2)
        self.assertEqual(result["coverage"]["parse_failures"], 1)
        self.assertEqual(result["events"][0]["signature"], SIGNATURES[2])
        self.assertEqual([error["code"] for error in result["errors"]],
                         ["rpc_transaction_failed", "transaction_parse_failed"])
        self.assertNotIn(PRIVATE_MARKER, json.dumps(result))

    def test_signature_request_failure_does_not_report_no_transfer(self):
        self.get_signatures_for_address.side_effect = RPCNetworkError(PRIVATE_MARKER)
        result = self.check(generate_ai_report=True)
        self.assertEqual(result["outcome"], "scan_failed")
        self.assertEqual(result["coverage"]["status"], "failed")
        self.assertIsNone(result["coverage"]["signatures_returned"])
        self.assertEqual(result["errors"][0]["code"], "rpc_signatures_failed")
        self.get_transaction.assert_not_called()
        self.get_sol_market_data.assert_not_called()
        self.generate_report.assert_not_called()
        self.assertNotIn(PRIVATE_MARKER, json.dumps(result))

    def test_explicit_rpc_limit_stops_with_unattempted_details(self):
        self.get_signatures_for_address.return_value = [{"signature": sig} for sig in SIGNATURES]
        self.get_transaction.side_effect = RPCHTTPError(429, PRIVATE_MARKER)
        result = self.check()
        self.get_transaction.assert_called_once()
        self.assertEqual(result["outcome"], "scan_failed")
        self.assertEqual(result["coverage"]["details_not_attempted"], 2)
        self.assertEqual(result["coverage"]["failed"], 3)
        self.assertEqual(result["errors"][0]["code"], "rpc_rate_limited")
        self.assertNotIn(PRIVATE_MARKER, json.dumps(result))

    def test_transaction_null_counts_as_missing_detail(self):
        self.get_transaction.return_value = None
        result = self.check()
        self.assertEqual(result["outcome"], "scan_failed")
        self.assertEqual(result["coverage"]["details_fetched"], 0)
        self.assertEqual(result["errors"][0]["code"], "transaction_not_found")

    def test_coin_gecko_failure_preserves_sol_event_safely(self):
        self.get_sol_market_data.side_effect = CoinGeckoHTTPError(401)
        result = self.check(generate_ai_report=True)
        self.generate_report.assert_not_called()
        self.assertEqual(result["outcome"], "valuation_incomplete")
        self.assertEqual(result["market"]["status"], "unavailable")
        event, = result["events"]
        self.assertEqual(event["amount_lamports"], 2_000_000_000)
        self.assertEqual(event["threshold_status"], "unknown")
        self.assertIsNone(event["amount_usd"])
        self.assertEqual(event["valuation_error"], result["errors"][0]["message"])

    def test_stale_price_leaves_valuation_unknown(self):
        self.get_sol_market_data.return_value["price_updated_at"] = NOW - 301
        result = self.check(generate_ai_report=True)
        self.assertEqual(result["market"]["status"], "stale")
        self.assertEqual(result["market"]["age_seconds"], 301)
        self.assertEqual(result["events"][0]["threshold_status"], "unknown")
        self.assertIsNone(result["events"][0]["amount_usd"])
        self.generate_report.assert_not_called()

    def test_ai_failure_retains_evidence_and_discards_raw_errors(self):
        self.get_sol_market_data.return_value["api_key"] = PRIVATE_MARKER
        self.generate_report.return_value = {
            "status": "failed", "report": None, "attempts": [
                {"requested_model": PRIMARY_MODEL, "error": "auth", "message": PRIVATE_MARKER},
            ], "error": {"code": "auth", "message": PRIVATE_MARKER},
        }
        result = self.check(generate_ai_report=True)
        event, = result["events"]
        self.assertEqual(event["amount_usd"], "115.04000000000")
        self.assertEqual(event["threshold_status"], "matched")
        self.assertIsNotNone(event["evidence"])
        self.assertEqual(event["report_status"], "failed")
        self.assertEqual(result["ai_report"]["error"]["code"], "auth")
        self.assertEqual(result["ai_report"]["attempts"][0]["error_code"], "auth")
        self.assertNotIn(PRIVATE_MARKER, json.dumps(result))

    def test_invalid_arguments_stop_before_network(self):
        for address, threshold, limit in (("1" * 31, "1", 1), ("1" * 44, "1", 1),
                                           (WALLET, "NaN", 1), (WALLET, "0", 1), (WALLET, "1", 21)):
            with self.subTest(address=address, threshold=threshold, limit=limit):
                with self.assertRaises(monitor.MonitorInputError):
                    monitor.check_wallet(address, threshold, limit)
        self.get_signatures_for_address.assert_not_called()


class TestCommandLine(unittest.TestCase):
    def test_only_coin_gecko_key_is_loaded_and_env_beats_file(self):
        with patch.dict(main.os.environ, {}, clear=True), patch.object(main.Path, "open", return_value=io.StringIO(
            'OPENROUTER_API_KEY=offline-ignore\nCOINGECKO_API_KEY="offline-market"\n'
        )) as opener:
            main.load_coingecko_key()
            self.assertEqual(dict(main.os.environ), {"COINGECKO_API_KEY": "offline-market"})
            opener.reset_mock()
            main.load_coingecko_key()
            opener.assert_not_called()

    def test_cli_flags_and_default_no_report(self):
        for arguments, enabled in (([], False), (["--limit", "3", "--ai-report"], True)):
            with self.subTest(arguments=arguments), patch.object(main, "load_coingecko_key"), patch.object(
                main, "check_wallet", return_value={"coverage": {"status": "complete"}}
            ) as check, patch("sys.stdout", new_callable=io.StringIO) as stdout:
                code = main.main(["--wallet", WALLET, "--threshold-usd", "0.08", *arguments])
                check.assert_called_once_with(WALLET, "0.08", 3 if enabled else 10, generate_ai_report=enabled)
                self.assertEqual(json.loads(stdout.getvalue())["coverage"]["status"], "complete")
                self.assertEqual(code, 0)
