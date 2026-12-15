"""使用 mock 响应离线验证 Solana RPC 客户端。"""

import json
import unittest
from http.client import IncompleteRead
from io import BytesIO
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from backend import rpc_client


class TestRPCClient(unittest.TestCase):
    def setUp(self):
        patcher = patch("backend.rpc_client.urlopen")
        self.urlopen = patcher.start()
        self.addCleanup(patcher.stop)

    def mock_reply(self, **fields):
        response = self.urlopen.return_value.__enter__.return_value
        response.read.return_value = json.dumps(
            {"jsonrpc": "2.0", "id": 1, **fields}
        ).encode("utf-8")

    def assert_request(self, method, params):
        args, kwargs = self.urlopen.call_args
        request = args[0]
        self.assertEqual(request.full_url, "https://api.mainnet-beta.solana.com")
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(request.get_header("Content-type"), "application/json")
        self.assertEqual(kwargs["timeout"], 10)
        self.assertEqual(
            json.loads(request.data),
            {"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
        )

    def test_get_health_returns_status(self):
        self.mock_reply(result="ok")
        self.assertEqual(rpc_client.get_health(), "ok")
        self.assert_request("getHealth", [])

    def test_get_signatures_uses_default_limit_and_finalized(self):
        signatures = [{"signature": "test-signature", "slot": 123}]
        self.mock_reply(result=signatures)

        self.assertEqual(rpc_client.get_signatures_for_address("test-address"), signatures)
        self.assert_request(
            "getSignaturesForAddress",
            ["test-address", {"limit": 5, "commitment": "finalized"}],
        )

    def test_get_signatures_returns_empty_list(self):
        self.mock_reply(result=[])
        self.assertEqual(rpc_client.get_signatures_for_address("test-address", 2), [])
        self.assert_request(
            "getSignaturesForAddress",
            ["test-address", {"limit": 2, "commitment": "finalized"}],
        )

    def test_get_signatures_rejects_non_list_results(self):
        for result in (None, {}, "test-signature", 42):
            with self.subTest(result=result):
                self.mock_reply(result=result)
                with self.assertRaisesRegex(rpc_client.RPCResponseError, "getSignaturesForAddress"):
                    rpc_client.get_signatures_for_address("test-address")

    def test_get_transaction_uses_finalized_and_json_parsed(self):
        transaction = {"slot": 123, "transaction": {"signatures": ["test-signature"]}}
        self.mock_reply(result=transaction)

        self.assertEqual(rpc_client.get_transaction("test-signature"), transaction)
        self.assert_request(
            "getTransaction",
            [
                "test-signature",
                {
                    "commitment": "finalized",
                    "encoding": "jsonParsed",
                    "maxSupportedTransactionVersion": 1,
                },
            ],
        )

    def test_get_transaction_returns_none_for_null(self):
        self.mock_reply(result=None)
        self.assertIsNone(rpc_client.get_transaction("test-signature"))

    def test_rpc_error_preserves_error_details(self):
        self.mock_reply(error={"code": -32602, "message": "Invalid params", "data": "address"})

        with self.assertRaises(rpc_client.RPCMethodError) as caught:
            rpc_client.get_signatures_for_address("test-address")

        self.assertEqual(caught.exception.code, -32602)
        self.assertEqual(caught.exception.message, "Invalid params")
        self.assertEqual(caught.exception.data, "address")

    def test_network_errors_raise(self):
        for error in (URLError("connection refused"), TimeoutError("timed out")):
            with self.subTest(error=error):
                self.urlopen.side_effect = error
                with self.assertRaises(rpc_client.RPCNetworkError):
                    rpc_client.get_transaction("test-signature")

    def test_interrupted_response_raises_network_error(self):
        response = self.urlopen.return_value.__enter__.return_value
        response.read.side_effect = IncompleteRead(b"{")
        with self.assertRaises(rpc_client.RPCNetworkError):
            rpc_client.get_transaction("test-signature")

    def test_http_error_preserves_status_code(self):
        self.urlopen.side_effect = HTTPError(
            rpc_client.RPC_URL, 429, "Too Many Requests", {}, BytesIO()
        )

        with self.assertRaises(rpc_client.RPCHTTPError) as caught:
            rpc_client.get_health()

        self.assertEqual(caught.exception.status_code, 429)

    def test_invalid_json_raises_response_error(self):
        response = self.urlopen.return_value.__enter__.return_value
        response.read.return_value = b"<html>error</html>"
        with self.assertRaises(rpc_client.RPCResponseError):
            rpc_client.get_health()

    def test_missing_result_raises_response_error(self):
        self.mock_reply()
        with self.assertRaises(rpc_client.RPCResponseError):
            rpc_client.get_transaction("test-signature")
