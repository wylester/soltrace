"""OpenRouter 配置和 HTTP 请求的纯离线测试。"""

import json
import traceback
import unittest
from io import BytesIO
from unittest.mock import patch
from urllib.error import HTTPError

from backend import openrouter_client as client


MOCK_KEY = "offline-placeholder-token"
MESSAGES = [{"role": "user", "content": "你好"}]


def completion_body(**overrides):
    return json.dumps({
        "model": client.PRIMARY_MODEL,
        "choices": [{"finish_reason": "stop", "message": {"content": "你好"}}],
        "usage": {"prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 10},
        **overrides,
    }).encode()


class TestOpenRouterClient(unittest.TestCase):
    def setUp(self):
        self.config = client.OpenRouterConfig(MOCK_KEY)
        patcher = patch.object(client, "build_opener")
        self.opener = patcher.start()
        self.addCleanup(patcher.stop)
        self.open = self.opener.return_value.open

    def test_dotenv_is_literal_and_environment_has_priority(self):
        contents = ('# comment\nOPENROUTER_API_KEY="mock-dotenv-key"\n'
                    'OPENROUTER_BASE_URL=https://openrouter.ai/api/v1/\n'
                    'IGNORED=$(command)\n')
        with patch.object(client.Path, "read_text", return_value=contents):
            local = client.load_openrouter_config(".env", environment={})
            override = client.load_openrouter_config(".env", environment={"OPENROUTER_API_KEY": MOCK_KEY})
            with self.assertRaises(client.OpenRouterError) as caught:
                client.load_openrouter_config(".env", environment={"OPENROUTER_API_KEY": ""})
        self.assertTrue(local.api_key == "mock-dotenv-key")
        self.assertTrue(override.api_key == MOCK_KEY)
        self.assertFalse(MOCK_KEY in repr(override))
        self.assertEqual(caught.exception.code, "missing_key")

    def test_missing_key_stops_before_http(self):
        with patch.object(client.Path, "read_text", side_effect=FileNotFoundError):
            with self.assertRaises(client.OpenRouterError) as caught:
                client.load_openrouter_config(".env", environment={})
        self.assertEqual(caught.exception.code, "missing_key")
        self.opener.assert_not_called()

    def test_unapproved_models_and_nonofficial_urls_are_rejected(self):
        for model in ("openrouter/free", "openrouter/auto", "google/gemma-4-31b-it"):
            with self.subTest(model=model):
                with self.assertRaises(client.OpenRouterError) as caught:
                    client.chat_completion(MESSAGES, self.config, model=model)
                self.assertEqual(caught.exception.code, "unapproved_model")
        for url in ("http://openrouter.ai/api/v1", "https://openrouter.ai.example/api/v1",
                    "https://openrouter.ai@other.example/api/v1", "https://openrouter.ai/api/v1?x=y"):
            with self.subTest(url=url):
                with self.assertRaises(client.OpenRouterError) as caught:
                    client.chat_completion(MESSAGES, client.OpenRouterConfig(MOCK_KEY, url))
                self.assertEqual(caught.exception.code, "invalid_endpoint")
        self.opener.assert_not_called()

    def test_request_and_public_response(self):
        self.open.return_value = BytesIO(completion_body())
        schema = {"type": "json_schema", "json_schema": {"strict": True}}
        result = client.chat_completion(MESSAGES, self.config, response_format=schema)
        self.assertEqual(result, {"content": "你好", "model": client.PRIMARY_MODEL,
                                  "usage": {"prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 10}})
        request, = self.open.call_args.args
        self.assertEqual(request.full_url, "https://openrouter.ai/api/v1/chat/completions")
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(request.get_header("Content-type"), "application/json")
        self.assertTrue(request.get_header("Authorization") == "Bearer " + MOCK_KEY)
        self.assertFalse("Authorization" in request.headers)
        self.assertEqual(self.open.call_args.kwargs, {"timeout": 60})
        self.assertEqual(json.loads(request.data), {
            "model": client.PRIMARY_MODEL, "messages": MESSAGES, "max_tokens": 1600, "stream": False,
            "provider": {"allow_fallbacks": False, "require_parameters": True}, "response_format": schema,
        })

    def test_redirection_is_blocked_and_error_is_sanitized(self):
        body = BytesIO(MOCK_KEY.encode())
        self.open.side_effect = HTTPError(client.BASE_URL, 307, MOCK_KEY, {}, body)
        with self.assertRaises(client.OpenRouterError) as caught:
            client.chat_completion(MESSAGES, self.config)
        self.assertEqual(caught.exception.code, "redirect")
        handler, = self.opener.call_args.args
        self.assertIsNone(handler.redirect_request(None, None, 307, "", {}, "https://example.invalid/"))
        self.assertTrue(body.closed)
        self.open.assert_called_once()

    def test_http_and_network_errors_are_classified_without_details(self):
        failures = [(HTTPError(client.BASE_URL, code, MOCK_KEY, {}, BytesIO()), expected)
                    for code, expected in ((401, "auth"), (403, "permission"), (429, "rate_limited"))]
        failures.append((TimeoutError(MOCK_KEY), "network"))
        for error, expected in failures:
            with self.subTest(code=expected):
                self.open.side_effect = error
                with self.assertRaises(client.OpenRouterError) as caught:
                    client.chat_completion(MESSAGES, self.config)
                self.assertEqual(caught.exception.code, expected)
                self.assertIsNone(caught.exception.__context__)
                self.assertFalse(MOCK_KEY in "".join(traceback.format_exception(caught.exception)))

    def test_invalid_empty_truncated_and_unapproved_response(self):
        for raw, code in (
            (b"{", "invalid_response"),
            (completion_body(choices=[]), "empty"),
            (completion_body(choices=[{"finish_reason": "length"}]), "truncated"),
            (completion_body(model="openrouter/auto"), "invalid_response"),
            (completion_body(choices=[{"finish_reason": "stop", "message": {"content": MOCK_KEY}}]),
             "invalid_response"),
        ):
            with self.subTest(code=code):
                self.open.return_value = BytesIO(raw)
                with self.assertRaises(client.OpenRouterError) as caught:
                    client.chat_completion(MESSAGES, self.config)
                self.assertEqual(caught.exception.code, code)
                self.assertFalse(MOCK_KEY in str(caught.exception))

    def test_rate_limit_in_json_envelope_is_not_a_success(self):
        self.open.return_value = BytesIO(completion_body(error={"code": 429, "message": MOCK_KEY}))
        with self.assertRaises(client.OpenRouterError) as caught:
            client.chat_completion(MESSAGES, self.config)
        self.assertEqual(caught.exception.code, "rate_limited")
