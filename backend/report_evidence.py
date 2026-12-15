"""构建可以交给模型的公开研报证据。"""

import re
from decimal import Decimal, InvalidOperation


class EvidenceError(ValueError):
    """证据缺失或不一致。"""


LIMITATIONS = (
    "当前证据无法确认发送方、接收方或监控钱包的实际归属。",
    "当前证据无法确认转账目的、是否发生卖出或是否涉及交易所。",
    "当前估值依据查询时取得的价格，交易发生时的美元价值未知。",
)
_ADDRESS = re.compile(r"[1-9A-HJ-NP-Za-km-z]{32,44}")
_SIGNATURE = re.compile(r"[1-9A-HJ-NP-Za-km-z]{64,88}")
_MARKET_FIELDS = ("market_cap_usd", "volume_24h_usd", "price_change_24h_pct")


def _public_id(value, pattern, field):
    if type(value) is not str or not pattern.fullmatch(value):
        raise EvidenceError(f"{field} 缺失或格式无效")
    return value


def _integer(value, field, minimum=0):
    if type(value) is not int or value < minimum:
        raise EvidenceError(f"{field} 缺失或不是有效整数")
    return value


def _number(value, field, optional=False):
    if value is None and optional:
        return None
    if type(value) not in (Decimal, int, str):
        raise EvidenceError(f"{field} 缺失或不是十进制数")
    try:
        number = Decimal(value)
    except InvalidOperation:
        raise EvidenceError(f"{field} 不是有效十进制数") from None
    if not number.is_finite():
        raise EvidenceError(f"{field} 不是有限数")
    return number


def build_report_evidence(event, market_data, wallet_address, *, mode):
    """用已估值事件和对应快照构建证据。非 matched 返回 None。"""
    if not isinstance(event, dict):
        raise EvidenceError("转账事件无效")
    status = event.get("threshold_status")
    if status in ("not_matched", "unknown", "excluded_self"):
        return None
    if status != "matched":
        raise EvidenceError("转账事件缺少有效触发状态")
    if mode not in ("live", "replay"):
        raise EvidenceError("mode 应为 live 或 replay")
    if not isinstance(market_data, dict) or market_data.get("coin_id") != "solana":
        raise EvidenceError("缺少 SOL 行情快照")

    wallet = _public_id(wallet_address, _ADDRESS, "wallet_address")
    sender = _public_id(event.get("source"), _ADDRESS, "source")
    receiver = _public_id(event.get("destination"), _ADDRESS, "destination")
    direction = event.get("direction")
    if sender == receiver or not (
        (direction == "out" and sender == wallet) or (direction == "in" and receiver == wallet)
    ):
        raise EvidenceError("转账方向与监控钱包不一致")

    price = _number(market_data.get("price_usd"), "price_usd")
    updated = _integer(market_data.get("price_updated_at"), "price_updated_at", 1)
    fetched = _integer(market_data.get("fetched_at"), "fetched_at", 1)
    if (
        price <= 0 or updated > fetched
        or _number(event.get("price_usd"), "事件价格") != price
        or event.get("price_updated_at") != updated or event.get("price_fetched_at") != fetched
        or market_data.get("source") != "coingecko" or event.get("market_data_source") != "coingecko"
        or event.get("valuation_basis") != "market_price_at_fetch"
        or event.get("valuation_error") is not None
    ):
        raise EvidenceError("市场行情与事件估值不一致")

    lamports = _integer(event.get("amount_lamports"), "amount_lamports")
    if lamports >= 2**64:
        raise EvidenceError("amount_lamports 超出范围")
    whole, fractional = divmod(lamports, 1_000_000_000)
    amount = _number(event.get("amount_usd"), "amount_usd")
    threshold = _number(event.get("threshold_usd"), "threshold_usd")
    if amount < 0 or threshold <= 0:
        raise EvidenceError("估值或阈值无效")
    block_time = event.get("block_time")
    if block_time is not None:
        _integer(block_time, "block_time")
    optional = {}
    for field in _MARKET_FIELDS:
        number = _number(market_data.get(field), field, optional=True)
        optional[field] = None if number is None else str(number)

    return {
        "mode": mode,
        "E1": {
            "data_source": "Solana RPC",
            "signature": _public_id(event.get("signature"), _SIGNATURE, "signature"),
            "instruction_index": _integer(event.get("instruction_index"), "instruction_index"),
            "block_time": block_time,
            "source": sender,
            "destination": receiver,
            "wallet_address": wallet,
            "direction": direction,
            "amount_lamports": lamports,
            "amount_sol": f"{whole}.{fractional:09d}",
        },
        "E2": {
            "coin_id": "solana", "source": "coingecko",
            "price_usd": str(price), "price_updated_at": updated, "fetched_at": fetched,
            **optional,
        },
        "E3": {
            "data_source": "local_deterministic_calculation",
            "amount_usd": str(amount), "threshold_usd": str(threshold),
            "threshold_status": status, "valuation_basis": "market_price_at_fetch",
            "price_usd": str(price), "price_updated_at": updated, "price_fetched_at": fetched,
            "market_data_source": "coingecko",
        },
        "E4": {"limitations": list(LIMITATIONS)},
    }


def normalize_report_evidence(evidence):
    """在模型请求前重建白名单，忽略后来附加的字段。"""
    if evidence is None:
        return None
    if not isinstance(evidence, dict) or any(
        not isinstance(evidence.get(key), dict) for key in ("E1", "E2", "E3")
    ):
        raise EvidenceError("证据包结构无效")
    chain = evidence["E1"]
    # E3 中的估值元数据生效，链上关键字段只从 E1 读取。
    event = {**evidence["E3"], **{key: chain.get(key) for key in (
        "signature", "instruction_index", "block_time", "source", "destination",
        "direction", "amount_lamports",
    )}}
    return build_report_evidence(event, evidence["E2"], chain.get("wallet_address"),
                                 mode=evidence.get("mode"))
