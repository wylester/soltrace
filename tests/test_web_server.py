"""使用回环 HTTP 服务和模拟上游测试网页入口。"""

import io
import json
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from http.client import HTTPConnection
from unittest.mock import patch

import main
import web_server
from backend.monitor_service import MonitorInputError


WALLET = "EMeWnq5NMc5c5TZVqmdghSBGc7x8rMMzMss5rP8i1hgj"
PAYLOAD = dict(wallet=WALLET, threshold_usd="0.01", limit=10, ai_report=False)
MARKER = "OFFLINE_NOT_A_CREDENTIAL"


class TestWebServer(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = web_server.MonitorHTTPServer(0)
        cls.worker = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.worker.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.worker.join(timeout=3)
        cls.server.server_close()

    def request(self, method, path, payload=None, headers=None):
        connection = HTTPConnection("127.0.0.1", self.server.server_port, timeout=4)
        try:
            connection.request(method, path, body=None if payload is None else json.dumps(payload),
                               headers=headers or {})
            response = connection.getresponse()
            return response.status, dict(response.getheaders()), response.read().decode("utf-8")
        finally:
            connection.close()

    def post(self, payload=PAYLOAD, **headers):
        status, _, body = self.request("POST", "/api/check", payload,
                                       {"Content-Type": "application/json", **headers})
        return status, json.loads(body)

    def test_page_and_allowed_assets_load(self):
        for path, mime, sample in (
            ("/", "text/html", "钱包转账监控"), ("/style.css", "text/css", ".dashboard"),
            ("/app.js", "text/javascript", 'fetch("/api/check"'),
        ):
            with self.subTest(path=path):
                status, headers, body = self.request("GET", path)
                self.assertEqual(status, 200)
                self.assertTrue(headers["Content-Type"].startswith(mime))
                self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
                self.assertIn(sample, body)

    def test_only_allowlisted_files_and_same_origin_are_accessible(self):
        for path in ("/.env", "/.env.example", "/frontend/../.env", "/%2eenv", "/backend/openrouter_client.py"):
            with self.subTest(path=path):
                status, _, body = self.request("GET", path)
                self.assertEqual(status, 404)
                self.assertEqual(json.loads(body)["error"]["code"], "not_found")
        with patch.object(web_server, "check_wallet") as check:
            status, _ = self.post(Origin="https://unrelated.invalid")
            self.assertEqual(status, 403)
            status, _ = self.post(Host="unrelated.invalid")
            self.assertEqual(status, 403)
            check.assert_not_called()

    def test_http_rejects_invalid_wallet_threshold_scan_count_and_flag(self):
        for key, value in (("wallet", "INVALID"), ("threshold_usd", "-1"),
                           ("limit", 21), ("limit", True), ("ai_report", "false")):
            with self.subTest(key=key, value=value):
                status, data = self.post(dict(PAYLOAD, **{key: value}))
                self.assertEqual(status, 400)
                self.assertEqual(data["error"]["code"], "invalid_input")

    def test_success_and_large_sol_amount_are_json_readable(self):
        result = {
            "outcome": "matched", "coverage": {"status": "complete"},
            "events": [{"amount_lamports": 18446744073709551615, "amount_usd": "12.34567890123456789",
                        "threshold_status": "matched"}],
            "ai_report": {"status": "generated", "report": {"facts": [], "inferences": [], "unknowns": []}},
        }
        with patch.object(web_server, "check_wallet", return_value=result) as check:
            status, output = self.post(dict(PAYLOAD, ai_report=True))
        check.assert_called_once_with(WALLET, "0.01", 10, generate_ai_report=True)
        self.assertEqual(status, 200)
        self.assertEqual(output["events"][0]["amount_sol"], "18446744073.709551615")
        self.assertEqual(output["events"][0]["amount_usd"], "12.34567890123456789")
        self.assertEqual(output["ai_report"]["status"], "generated")

    def test_rpc_market_and_ai_failures_still_return_structured_states(self):
        for outcome, coverage, market, ai in (
            ("scan_failed", "failed", "not_requested", "not_applicable"),
            ("valuation_incomplete", "partial", "unavailable", "not_applicable"),
            ("matched", "complete", "fresh", "failed"),
        ):
            with self.subTest(outcome=outcome, ai=ai):
                result = {"outcome": outcome, "coverage": {"status": coverage}, "events": [],
                          "market": {"status": market}, "ai_report": {"status": ai}, "errors": []}
                with patch.object(web_server, "check_wallet", return_value=result):
                    status, output = self.post()
                self.assertEqual(status, 200)
                self.assertEqual(output, result)

    def test_repeated_post_during_scan_is_rejected(self):
        started, release = threading.Event(), threading.Event()

        def slow_scan(*args, **kwargs):
            started.set()
            release.wait(timeout=3)
            return {"events": []}

        results = []
        with patch.object(web_server, "check_wallet", side_effect=slow_scan) as check:
            job = threading.Thread(target=lambda: results.append(self.post()), daemon=True)
            job.start()
            try:
                self.assertTrue(started.wait(timeout=2))
                status, body = self.post()
                self.assertEqual(status, 409)
                self.assertEqual(body["error"]["code"], "scan_in_progress")
                check.assert_called_once()
            finally:
                release.set()
                job.join(timeout=3)
        self.assertEqual(results, [(200, {"events": []})])

    def test_http_does_not_expose_unclean_errors(self):
        for exc, expected in ((MonitorInputError(MARKER), 400), (RuntimeError(MARKER), 500)):
            with patch.object(web_server, "check_wallet", side_effect=exc), redirect_stderr(io.StringIO()) as log:
                status, result = self.post()
            self.assertEqual(status, expected)
            self.assertNotIn(MARKER, json.dumps(result))
            self.assertNotIn(MARKER, log.getvalue())

    def test_model_markup_is_json_data_and_page_uses_only_safe_text_sinks(self):
        markup = '<img src=x onerror=alert(1)><script>alert(2)</script>'
        result = {"events": [], "ai_report": {"report": {"facts": [{"text": markup}]}}}
        with patch.object(web_server, "check_wallet", return_value=result):
            status, headers, body = self.request("POST", "/api/check", PAYLOAD,
                                                  {"Content-Type": "application/json"})
        self.assertEqual(status, 200)
        self.assertTrue(headers["Content-Type"].startswith("application/json"))
        self.assertEqual(json.loads(body)["ai_report"]["report"]["facts"][0]["text"], markup)
        self.assertIn("script-src 'self'", headers["Content-Security-Policy"])
        _, _, script = self.request("GET", "/app.js")
        self.assertIn("node.textContent = String(value)", script)
        self.assertIn('element("li", text)', script)
        for sink in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function"):
            self.assertNotIn(sink, script)


class TestCliOutput(unittest.TestCase):
    def test_ai_final_json_is_separate_from_diagnostics(self):
        result = {"coverage": {"status": "complete"}, "events": [],
                  "ai_report": {"status": "generated", "report": {"facts": [], "inferences": [], "unknowns": []}}}

        def scan(*args, **kwargs):
            import sys
            print("模拟模型进度", file=sys.stderr)
            return result

        with patch.object(main, "load_coingecko_key"), patch.object(main, "check_wallet", side_effect=scan),              redirect_stdout(io.StringIO()) as stdout, redirect_stderr(io.StringIO()) as stderr:
            code = main.main(["--wallet", WALLET, "--threshold-usd", "0.01", "--ai-report"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(stdout.getvalue()), result)
        self.assertEqual(stderr.getvalue().strip(), "模拟模型进度")
