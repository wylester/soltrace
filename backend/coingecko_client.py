"""读取 CoinGecko Pro 的 SOL 美元市场数据。"""

import json
from decimal import Decimal, DecimalException
from http.client import HTTPException
from os import getenv
from time import time
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


PRICE_URL = "https://pro-api.coingecko.com/api/v3/simple/price"
TIMEOUT_SECONDS = 10


class CoinGeckoError(RuntimeError):
    """无法取得可用的 CoinGecko 市场数据。"""


class CoinGeckoKeyError(CoinGeckoError):
    """API 密钥缺失或不能用作请求头。"""


class CoinGeckoNetworkError(CoinGeckoError):
    """连接或读取响应失败。"""


class CoinGeckoHTTPError(CoinGeckoError):
    """服务器返回 HTTP 错误状态。"""

    def __init__(self, status_code):
        self.status_code = status_code
        super().__init__(f"CoinGecko HTTP {status_code}")


class CoinGeckoResponseError(CoinGeckoError):
    """响应格式无效，或缺少可用的价格和更新时间。"""


def _market_number(value):
    if type(value) not in (int, Decimal):
        return None
    number = Decimal(value)
    return number if number.is_finite() else None


def get_sol_market_data():
    """读取一次 SOL 市场快照。金额用 Decimal，时间用 UTC Unix 秒。"""
    key = getenv("COINGECKO_API_KEY")
    if not key or not key.strip():
        raise CoinGeckoKeyError("缺少 COINGECKO_API_KEY")
    if any(not 33 <= ord(character) <= 126 for character in key):
        del key
        raise CoinGeckoKeyError("COINGECKO_API_KEY 的请求头格式无效")

    query = urlencode({
        "ids": "solana",
        "vs_currencies": "usd",
        "include_24hr_change": "true",
        "include_24hr_vol": "true",
        "include_market_cap": "true",
        "include_last_updated_at": "true",
    })
    request = Request(f"{PRICE_URL}?{query}", method="GET")
    # urllib 跟随重定向时不会复制此认证头。
    request.add_unredirected_header("x-cg-pro-api-key", key)
    del key
    try:
        with urlopen(request, timeout=TIMEOUT_SECONDS) as response:
            body = response.read()
    except HTTPError as exc:
        error = CoinGeckoHTTPError(exc.code)
        exc.close()
    except (OSError, HTTPException, ValueError):
        error = CoinGeckoNetworkError("CoinGecko 请求或响应读取失败")
    else:
        error = None
    del request
    # 在 except 外抛出，异常链也不保留请求或响应的原始内容。
    if error is not None:
        raise error

    fetched_at = int(time())
    try:
        payload = json.loads(body, parse_float=Decimal)
    except (ValueError, DecimalException):
        invalid_json = True
    else:
        invalid_json = False
    if invalid_json:
        raise CoinGeckoResponseError("CoinGecko 响应不是有效的 JSON")
    coin = payload.get("solana") if isinstance(payload, dict) else None
    if not isinstance(coin, dict):
        raise CoinGeckoResponseError("CoinGecko 响应缺少 SOL 市场数据")

    price = _market_number(coin.get("usd"))
    if price is None or price <= 0:
        raise CoinGeckoResponseError("SOL 美元价格缺失或无效")
    updated_at = coin.get("last_updated_at")
    if type(updated_at) is not int or not 0 < updated_at <= fetched_at:
        raise CoinGeckoResponseError("SOL 价格更新时间缺失或不是有效的 UTC Unix 秒")

    return {
        "coin_id": "solana",
        "price_usd": price,
        "market_cap_usd": _market_number(coin.get("usd_market_cap")),
        "volume_24h_usd": _market_number(coin.get("usd_24h_vol")),
        "price_change_24h_pct": _market_number(coin.get("usd_24h_change")),
        "price_updated_at": updated_at,
        "fetched_at": fetched_at,
        "source": "coingecko",
    }
