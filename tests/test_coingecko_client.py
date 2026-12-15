"""模拟密钥、时钟与 HTTP 响应的离线测试。"""

import json
import unittest
from decimal import Decimal
from io import BytesIO
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

from backend import coingecko_client as client


NOW = 1_800_000_000
MOCK_KEY = "offline-placeholder"


class TestCoinGeckoClient(unittest.TestCase):
    def setUp(self):
        for name, value in (("getenv", MOCK_KEY), ("time", NOW)):
            patcher = patch.object(client, name, return_value=value)
            setattr(self, name, patcher.start())
            self.addCleanup(patcher.stop)
        patcher = patch.object(client, "urlopen")
        self.urlopen = patcher.start()
        self.addCleanup(patcher.stop)

    def reply(self, **fields):
        response = self.urlopen.return_value.__enter__.return_value
        response.read.return_value = json.dumps({"solana": fields}).encode("utf-8")

    def test_get_request_and_normalized_market_data(self):
        self.reply(usd=165.125, usd_market_cap=80_000_000_000, usd_24h_vol=125_000.50,
                   usd_24h_change=-3.19, last_updated_at=NOW - 4)

        self.assertEqual(client.get_sol_market_data(), {
            "coin_id": "solana",
            "price_usd": Decimal("165.125"),
            "market_cap_usd": Decimal("80000000000"),
            "volume_24h_usd": Decimal("125000.50"),
            "price_change_24h_pct": Decimal("-3.19"),
            "price_updated_at": NOW - 4,
            "fetched_at": NOW,
            "source": "coingecko",
        })
        self.getenv.assert_called_once_with("COINGECKO_API_KEY")
        self.urlopen.assert_called_once()
        request, = self.urlopen.call_args.args
        url = urlsplit(request.full_url)
        self.assertEqual((url.scheme, url.netloc, url.path),
                         ("https", "pro-api.coingecko.com", "/api/v3/simple/price"))
        self.assertEqual(parse_qs(url.query), {
            "ids": ["solana"], "vs_currencies": ["usd"],
            "include_24hr_change": ["true"], "include_24hr_vol": ["true"],
            "include_market_cap": ["true"], "include_last_updated_at": ["true"],
        })
        self.assertEqual(request.get_method(), "GET")
        self.assertIsNone(request.data)
        self.assertEqual(self.urlopen.call_args.kwargs["timeout"], 10)
        self.assertTrue(request.get_header("X-cg-pro-api-key") == MOCK_KEY)
        self.assertFalse(any(name.lower() == "x-cg-pro-api-key" for name in request.headers))
        self.assertNotIn(MOCK_KEY, request.full_url)

    def test_missing_or_blank_key_stops_before_request(self):
        for key in (None, "", "   "):
            with self.subTest(configured=bool(key)):
                self.getenv.return_value = key
                with self.assertRaises(client.CoinGeckoKeyError):
                    client.get_sol_market_data()
        self.urlopen.assert_not_called()

    def test_invalid_key_configuration_does_not_reveal_value(self):
        self.getenv.return_value = MOCK_KEY + "\n"
        with self.assertRaises(client.CoinGeckoKeyError) as caught:
            client.get_sol_market_data()
        self.assertFalse(MOCK_KEY in str(caught.exception))
        self.urlopen.assert_not_called()

    def test_timeout_is_classified_and_original_error_is_discarded(self):
        self.urlopen.side_effect = TimeoutError(MOCK_KEY)
        with self.assertRaises(client.CoinGeckoNetworkError) as caught:
            client.get_sol_market_data()
        self.assertFalse(MOCK_KEY in str(caught.exception))
        self.assertIsNone(caught.exception.__context__)
        self.urlopen.assert_called_once()

    def test_http_error_preserves_status_only(self):
        body = BytesIO(MOCK_KEY.encode("utf-8"))
        self.urlopen.side_effect = HTTPError(client.PRICE_URL, 429, MOCK_KEY, {}, body)
        with self.assertRaises(client.CoinGeckoHTTPError) as caught:
            client.get_sol_market_data()
        self.assertEqual(caught.exception.status_code, 429)
        self.assertFalse(MOCK_KEY in str(caught.exception))
        self.assertIsNone(caught.exception.__context__)
        self.assertTrue(body.closed)
        self.urlopen.assert_called_once()

    def test_invalid_json_does_not_expose_response_body(self):
        self.urlopen.return_value.__enter__.return_value.read.return_value = MOCK_KEY.encode()
        with self.assertRaisesRegex(client.CoinGeckoResponseError, "JSON") as caught:
            client.get_sol_market_data()
        self.assertFalse(MOCK_KEY in str(caught.exception))
        self.assertIsNone(caught.exception.__context__)

    def test_invalid_response_shape_raises(self):
        for body in (b"[]", b"{}", b'{"solana":null}'):
            with self.subTest(body=body):
                self.urlopen.return_value.__enter__.return_value.read.return_value = body
                with self.assertRaises(client.CoinGeckoResponseError):
                    client.get_sol_market_data()

    def test_missing_and_invalid_prices_raise(self):
        self.reply(last_updated_at=NOW)
        with self.assertRaisesRegex(client.CoinGeckoResponseError, "价格"):
            client.get_sol_market_data()
        for price in (None, 0, -1, float("inf"), float("nan"), True, "100.01"):
            with self.subTest(price=price):
                self.reply(usd=price, last_updated_at=NOW)
                with self.assertRaisesRegex(client.CoinGeckoResponseError, "价格"):
                    client.get_sol_market_data()

    def test_missing_and_invalid_timestamps_raise(self):
        self.reply(usd=10)
        with self.assertRaisesRegex(client.CoinGeckoResponseError, "更新时间"):
            client.get_sol_market_data()
        for timestamp in (None, 0, -1, True, NOW + 1, NOW * 1000, str(NOW)):
            with self.subTest(timestamp=timestamp):
                self.reply(usd=10, last_updated_at=timestamp)
                with self.assertRaisesRegex(client.CoinGeckoResponseError, "更新时间"):
                    client.get_sol_market_data()

    def test_optional_fields_absent_or_null_stay_none(self):
        self.reply(usd=10, last_updated_at=NOW, usd_24h_change=None)
        market = client.get_sol_market_data()
        self.assertIsNone(market["market_cap_usd"])
        self.assertIsNone(market["volume_24h_usd"])
        self.assertIsNone(market["price_change_24h_pct"])

    def test_price_is_read_from_json_without_a_binary_float(self):
        response = self.urlopen.return_value.__enter__.return_value
        response.read.return_value = (
            b'{"solana":{"usd":100.00000000000000000000000007,"last_updated_at":1800000000}}'
        )
        market = client.get_sol_market_data()
        self.assertEqual(market["price_usd"], Decimal("100.00000000000000000000000007"))
