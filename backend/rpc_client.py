"""从 Solana 主网读取 JSON-RPC 数据。"""

import json
from http.client import IncompleteRead
from urllib.error import HTTPError
from urllib.request import Request, urlopen


RPC_URL = "https://api.mainnet-beta.solana.com"
TIMEOUT_SECONDS = 10


class SolanaRPCError(RuntimeError):
    """Solana RPC 请求失败。"""


class RPCNetworkError(SolanaRPCError):
    """连接、超时或读取响应时发生网络错误。"""


class RPCHTTPError(SolanaRPCError):
    """RPC 节点返回了 HTTP 错误状态。"""

    def __init__(self, status_code, reason):
        self.status_code = status_code
        super().__init__(f"HTTP {status_code}: {reason}")


class RPCMethodError(SolanaRPCError):
    """RPC 节点返回了 JSON-RPC error。"""

    def __init__(self, error):
        self.code = error.get("code")
        self.message = error.get("message")
        self.data = error.get("data")
        super().__init__(f"RPC {self.code}: {self.message}")


class RPCResponseError(SolanaRPCError):
    """节点响应无法作为 JSON-RPC 返回值读取。"""


def _rpc_request(method, params=None):
    """发送 JSON-RPC POST 请求并返回 result，失败时抛出对应异常。"""
    payload = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": method,
        "params": [] if params is None else params,
    }
    request = Request(
        RPC_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )

    try:
        with urlopen(request, timeout=TIMEOUT_SECONDS) as response:
            body = response.read()
    except HTTPError as exc:
        error = RPCHTTPError(exc.code, exc.reason)
        exc.close()
        raise error from exc
    except (OSError, IncompleteRead) as exc:
        raise RPCNetworkError(f"{method} 网络请求失败: {exc}") from exc

    try:
        reply = json.loads(body)
    except ValueError as exc:
        raise RPCResponseError(f"{method} 返回了无效的 JSON") from exc

    if not isinstance(reply, dict):
        raise RPCResponseError(f"{method} 返回的 JSON 不是对象")
    if "error" in reply:
        if not isinstance(reply["error"], dict):
            raise RPCResponseError(f"{method} 返回了无效的 RPC error")
        raise RPCMethodError(reply["error"])
    if "result" not in reply:
        raise RPCResponseError(f"{method} 响应缺少 result")
    return reply["result"]


def get_health():
    """查询节点健康状态，返回节点报告的状态字符串。"""
    return _rpc_request("getHealth")


def get_signatures_for_address(address, limit=5):
    """按账户地址查询已最终确认的签名记录，最多返回 limit 条，无记录时返回 []。"""
    result = _rpc_request(
        "getSignaturesForAddress",
        [address, {"limit": limit, "commitment": "finalized"}],
    )
    if not isinstance(result, list):
        raise RPCResponseError("getSignaturesForAddress 的 result 应为列表")
    return result


def get_transaction(signature):
    """按交易签名查询最终确认的 jsonParsed 交易，节点返回 null 时得到 None。"""
    return _rpc_request(
        "getTransaction",
        [
            signature,
            {
                "commitment": "finalized",
                "encoding": "jsonParsed",
                "maxSupportedTransactionVersion": 1,
            },
        ],
    )
