"""离线研报结构、内容和请求次数测试。"""

import json
import unittest
from copy import deepcopy
from unittest.mock import patch

from backend import openrouter_client as client
from backend import report_generator as generator
from backend.report_evidence import build_report_evidence
from tests.test_report_evidence import WALLET, sample_input


def approved_reply(messages, config, *, model, response_format):
    payload = json.loads(messages[1]["content"])
    report = payload["approved_report_entries"]
    report["inferences"] = report["inferences"][:1]
    return {"content": json.dumps(report, ensure_ascii=False), "model": model,
            "usage": {"total_tokens": 23}}


class TestReportGenerator(unittest.TestCase):
    def setUp(self):
        event, market = sample_input()
        self.evidence = build_report_evidence(event, market, WALLET, mode="replay")
        self.config = client.OpenRouterConfig("offline-placeholder-token")
        patcher = patch.object(generator, "chat_completion", side_effect=approved_reply)
        self.chat = patcher.start()
        self.addCleanup(patcher.stop)

    def test_valid_report_with_local_facts_and_evidence_references(self):
        result = generator.generate_report(self.evidence, config=self.config)
        self.assertEqual(result["status"], "generated")
        self.assertEqual(result["report"].keys(), {"facts", "inferences", "unknowns"})
        self.assertEqual(result["report"]["facts"][0]["evidence_ids"], ["E1"])
        self.assertIn("24.69135780246913578", result["report"]["facts"][2]["text"])
        self.assertIn("历史快照回放", result["report"]["facts"][1]["text"])
        self.assertEqual(result["attempts"][0]["usage"], {"total_tokens": 23})
        self.assertTrue(self.chat.call_args.kwargs["response_format"]["json_schema"]["strict"])

    def test_non_trigger_never_loads_config_or_calls_model(self):
        with patch.object(generator, "load_openrouter_config") as load:
            for status in ("not_matched", "unknown", "excluded_self"):
                evidence = deepcopy(self.evidence)
                evidence["E3"]["threshold_status"] = status
                self.assertEqual(generator.generate_report(evidence)["status"], "skipped")
            self.assertEqual(generator.generate_report(None)["status"], "skipped")
        load.assert_not_called()
        self.chat.assert_not_called()

    def test_added_sensitive_fields_never_enter_model_prompt(self):
        for obj in (self.evidence, self.evidence["E1"], self.evidence["E2"], self.evidence["E3"]):
            obj["memo"] = "OFFLINE_PRIVATE_MARKER"
            obj["market_data_error"] = "OFFLINE_PRIVATE_MARKER"
        result = generator.generate_report(self.evidence, config=self.config)
        messages, _ = self.chat.call_args.args
        self.assertNotIn("OFFLINE_PRIVATE_MARKER", json.dumps(messages))
        self.assertNotIn("OFFLINE_PRIVATE_MARKER", json.dumps(result))

    def test_invalid_json_missing_fields_wrong_types_forged_refs_conflicts_are_rejected(self):
        allowed = generator._approved_entries(self.evidence)
        bad_reports = ["{", '{"facts":[],"facts":[]}', json.dumps({"facts": [], "inferences": []})]
        for kind in ("type", "reference", "fact", "inference", "missing_item"):
            invalid = deepcopy(allowed)
            if kind == "type":
                invalid["unknowns"] = "unknown"
            elif kind == "reference":
                invalid["facts"][0]["evidence_ids"] = ["E99"]
            elif kind == "fact":
                invalid["facts"][0]["text"] += " 金额为 900 SOL。"
            elif kind == "inference":
                invalid["inferences"][0]["text"] = "已确认巨鲸抛售。"
            else:
                invalid["facts"].pop()
            bad_reports.append(json.dumps(invalid))
        for text in bad_reports:
            self.chat.side_effect = None
            self.chat.return_value = {"content": text, "model": client.PRIMARY_MODEL, "usage": None}
            result = generator.generate_report(self.evidence, config=self.config, max_requests=1)
            self.assertEqual(result["status"], "failed")
            self.assertEqual(result["error"]["code"], "report_validation")
            self.assertIsNone(result["report"])
            self.assertEqual(result["evidence"], self.evidence)

    def test_retry_prompt_on_unsupported_schema_then_use_backup(self):
        self.chat.side_effect = [
            client.OpenRouterError("format_unavailable", 404),
            client.OpenRouterError("network"),
            {"content": json.dumps(generator._approved_entries(self.evidence)),
             "model": client.FALLBACK_MODEL, "usage": None},
        ]
        result = generator.generate_report(self.evidence, config=self.config)
        self.assertEqual(result["status"], "generated")
        self.assertEqual([row["requested_model"] for row in result["attempts"]],
                         [client.PRIMARY_MODEL, client.PRIMARY_MODEL, client.FALLBACK_MODEL])
        self.assertEqual([row["format"] for row in result["attempts"]],
                         ["json_schema", "prompt_json", "json_schema"])
        self.assertEqual(self.chat.call_count, 3)

    def test_auth_permission_or_rate_limit_stops_immediately(self):
        for code in ("auth", "permission", "rate_limited"):
            with self.subTest(code=code):
                self.chat.reset_mock()
                self.chat.side_effect = client.OpenRouterError(code)
                result = generator.generate_report(self.evidence, config=self.config)
                self.assertEqual(result["status"], "failed")
                self.assertEqual(result["error"]["code"], code)
                self.assertEqual(result["evidence"], self.evidence)
                self.chat.assert_called_once()

    def test_final_failure_retains_evidence_with_safe_error_and_no_report(self):
        self.chat.side_effect = client.OpenRouterError("provider")
        result = generator.generate_report(self.evidence, config=self.config)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["evidence"], self.evidence)
        self.assertIsNone(result["report"])
        self.assertEqual(result["error"]["code"], "provider")
        self.assertEqual(self.chat.call_count, 2)
