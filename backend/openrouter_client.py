"""OpenRouter Chat Completions 的标准库客户端。"""

import json
from dataclasses import dataclass, field
from http.client import HTTPException
from os import environ
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener


BASE_URL = "https://openrouter.ai/api/v1"
PRIMARY_MODEL = "nvidia/nemotron-3-ultra-550b-a55b:free"
FALLBACK_MODEL = "google/gemma-4-31b-it:free"
APPROVED_MODELS = frozenset((PRIMARY_MODEL, FALLBACK_MODEL))
TIMEOUT_SECONDS = 60
MAX_TOKENS = 1600
_MAX_RESPONSE_BYTES = 1_000_000
_DEFAULTS = {
    "OPENROUTER_API_KEY": "",
    "OPENROUTER_BASE_URL": BASE_URL,
    "OPENROUTER_MODEL": PRIMARY_MODEL,
    "OPENROUTER_FALLBACK_MODEL": FALLBACK_MODEL,
}
_ERROR_MESSAGES = {
    "missing_key": "缺少 OpenRouter API 密钥。",
    "invalid_key": "OpenRouter 密钥格式无效。",
    "invalid_config": "OpenRouter 配置无法读取或格式无效。",
    "invalid_endpoint": "仅允许 OpenRouter 官方 HTTPS API 地址。",
    "unapproved_model": "OpenRouter 模型配置不符合已批准的免费模型名单。",
    "auth": "OpenRouter 认证失败。",
    "permission": "OpenRouter 拒绝访问，或请求需要付费。",
    "rate_limited": "OpenRouter 请求受到限流。",
    "network": "OpenRouter 网络请求或读取失败。",
    "redirect": "已拒绝 OpenRouter 重定向。",
    "format_unavailable": "请求的严格输出格式未能使用。",
    "provider": "OpenRouter 服务或模型暂不可用。",
    "http": "OpenRouter 拒绝了请求。",
    "invalid_response": "OpenRouter 返回的响应无效。",
    "empty": "OpenRouter 未返回可用文本。",
    "truncated": "OpenRouter 输出被截断。",
    "invalid_request": "OpenRouter 请求参数无效。",
}


class OpenRouterError(RuntimeError):
    """安全的客户端异常，消息来自固定表。"""

    def __init__(self, code, status_code=None, usage=None):
        self.code = code
        self.status_code = status_code if type(status_code) is int else None
        self.usage = usage
        super().__init__(_ERROR_MESSAGES[code])


@dataclass(frozen=True)
class OpenRouterConfig:
    api_key: str = field(repr=False)
    base_url: str = BASE_URL
    model: str = PRIMARY_MODEL
    fallback_model: str = FALLBACK_MODEL


def _validate_config(config):
    if config.base_url not in (BASE_URL, BASE_URL + "/"):
        raise OpenRouterError("invalid_endpoint")
    if (config.model not in APPROVED_MODELS or config.fallback_model not in APPROVED_MODELS
            or config.model == config.fallback_model):
        raise OpenRouterError("unapproved_model")
    if not config.api_key or not config.api_key.strip():
        raise OpenRouterError("missing_key")
    if any(not 33 <= ord(char) <= 126 for char in config.api_key):
        raise OpenRouterError("invalid_key")


def load_openrouter_config(path=None, *, environment=None):
    """加载指定键，优先使用环境变量，配置文件只按文本读取。"""
    path = Path(path) if path is not None else Path(__file__).resolve().parents[1] / ".env"
    environment = environ if environment is None else environment
    values = _DEFAULTS.copy()
    config_read_failed = False
    try:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    except FileNotFoundError:
        lines = []
    except (OSError, UnicodeError):
        config_read_failed = True
    if config_read_failed:
        raise OpenRouterError("invalid_config")
    for line in lines:
        if line.lstrip().startswith("#"):
            continue
        name, separator, value = line.partition("=")
        name = name.strip()
        if separator and name in values:
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            values[name] = value
    for name in values:
        if name in environment:
            values[name] = environment[name]
    config = OpenRouterConfig(values["OPENROUTER_API_KEY"], values["OPENROUTER_BASE_URL"],
                              values["OPENROUTER_MODEL"], values["OPENROUTER_FALLBACK_MODEL"])
    _validate_config(config)
    return config


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _status_error(status, structured):
    if status == 401:
        return "auth"
    if status in (402, 403):
        return "permission"
    if status == 429:
        return "rate_limited"
    if type(status) is int and 300 <= status < 400:
        return "redirect"
    if structured and status in (400, 404, 422):
        return "format_unavailable"
    if status in (404, 408) or (type(status) is int and status >= 500):
        return "provider"
    return "http"


def _token_usage(data):
    usage = data.get("usage")
    if not isinstance(usage, dict):
        return None
    tokens = {key: usage[key] for key in ("prompt_tokens", "completion_tokens", "total_tokens")
              if type(usage.get(key)) is int and usage[key] >= 0}
    return tokens or None


def _decode_response(raw, model, structured):
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        data = None
    if not isinstance(data, dict):
        raise OpenRouterError("invalid_response")
    usage = _token_usage(data)
    if "error" in data:
        error = data["error"]
        status = error.get("code") if isinstance(error, dict) else None
        raise OpenRouterError(_status_error(status, structured), status, usage)

    actual_model = data.get("model")
    if actual_model is not None and actual_model != model:
        raise OpenRouterError("invalid_response", usage=usage)
    choices = data.get("choices")
    choice = choices[0] if isinstance(choices, list) and choices else None
    if not isinstance(choice, dict):
        raise OpenRouterError("empty", usage=usage)
    if choice.get("finish_reason") == "length":
        raise OpenRouterError("truncated", usage=usage)
    if choice.get("finish_reason") != "stop":
        raise OpenRouterError("invalid_response", usage=usage)
    message = choice.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if not isinstance(content, str) or not content.strip():
        raise OpenRouterError("empty", usage=usage)
    return {"content": content, "model": actual_model, "usage": usage}


def chat_completion(messages, config, *, model=None, response_format=None, max_tokens=MAX_TOKENS):
    """向指定免费模型发出一次请求，返回文本、模型和可用 Token 计数。"""
    _validate_config(config)
    model = config.model if model is None else model
    if model not in APPROVED_MODELS:
        raise OpenRouterError("unapproved_model")
    if type(max_tokens) is not int or not 1 <= max_tokens <= MAX_TOKENS:
        raise OpenRouterError("invalid_request")
    payload = {"model": model, "messages": messages, "max_tokens": max_tokens, "stream": False,
               "provider": {"allow_fallbacks": False}}
    structured = response_format is not None
    if structured:
        payload["response_format"] = response_format
        payload["provider"]["require_parameters"] = True
    request = Request(config.base_url.rstrip("/") + "/chat/completions",
                      data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                      headers={"Content-Type": "application/json"}, method="POST")
    request.add_unredirected_header("Authorization", "Bearer " + config.api_key)
    error = None
    try:
        with build_opener(_NoRedirect()).open(request, timeout=TIMEOUT_SECONDS) as response:
            raw = response.read(_MAX_RESPONSE_BYTES + 1)
    except HTTPError as caught:
        error = OpenRouterError(_status_error(caught.code, structured), caught.code)
        caught.close()
    except (OSError, HTTPException, ValueError):
        error = OpenRouterError("network")
    del request
    if error is not None:
        raise error
    if len(raw) > _MAX_RESPONSE_BYTES:
        raise OpenRouterError("invalid_response")
    result = _decode_response(raw, model, structured)
    if config.api_key in result["content"]:
        raise OpenRouterError("invalid_response", usage=result["usage"])
    return result
