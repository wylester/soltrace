"""手动扫描一个 Solana 钱包，复用现有估值与研报模块。"""

import re
from decimal import Decimal, InvalidOperation
from time import time

from backend.coingecko_client import (
    CoinGeckoError, CoinGeckoHTTPError, CoinGeckoKeyError, CoinGeckoNetworkError,
    get_sol_market_data,
)
from backend.openrouter_client import APPROVED_MODELS, OpenRouterError
from backend.report_evidence import EvidenceError, build_report_evidence
from backend.report_generator import generate_report
from backend.rpc_client import (
    RPCHTTPError, RPCMethodError, SolanaRPCError, get_signatures_for_address, get_transaction,
)
from backend.transaction_parser import parse_sol_transfers
from backend.valuation import DEFAULT_MAX_PRICE_AGE_SECONDS, value_transfer


_BASE58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
_SIGNATURE = re.compile(rf"[{_BASE58}]{{64,88}}")
_EVENT_FIELDS = (
    "signature", "slot", "block_time", "instruction_index", "source", "destination",
    "direction", "amount_lamports", "fee_lamports", "fee_payer",
    "wallet_pre_balance_lamports", "wallet_post_balance_lamports",
    "wallet_balance_change_lamports",
)
_ERROR_TEXT = {
    "rpc_signatures_failed": "未能取得钱包近期的最终确认交易签名。",
    "invalid_signature_row": "签名列表中有格式不符或重复记录，已跳过。",
    "rpc_transaction_failed": "未能取得一笔交易详情。",
    "transaction_not_found": "节点未返回该签名的最终确认交易详情。",
    "rpc_rate_limited": "Solana RPC 限流，已停止剩余的详情查询。",
    "transaction_parse_failed": "交易详情无效或包含目前无法解析的指令。",
    "market_key_unavailable": "CoinGecko 密钥缺失或配置格式无效。",
    "market_network_failed": "CoinGecko 网络连接或响应读取失败。",
    "market_http_failed": "CoinGecko 拒绝了行情请求。",
    "market_invalid": "CoinGecko 未提供可用的价格数据。",
    "market_stale": "SOL 美元价格已过期。",
    "valuation_failed": "无法估算该笔 SOL 转账的美元价值。",
    "evidence_failed": "已估值事件与市场快照未通过研报证据校验。",
    "report_failed": "AI 研报未能生成或未通过校验，已保留原始证据。",
}
_AI_ERROR_TEXT = {
    "missing_key": "缺少 OpenRouter API 密钥。",
    "invalid_key": "OpenRouter API 密钥格式无效。",
    "invalid_config": "OpenRouter 配置无效。",
    "invalid_endpoint": "OpenRouter 地址未通过校验。",
    "unapproved_model": "模型未通过免费模型名单校验。",
    "auth": "OpenRouter 认证失败。",
    "permission": "OpenRouter 拒绝访问。",
    "rate_limited": "OpenRouter 已限流。",
    "network": "OpenRouter 网络请求失败。",
    "provider": "OpenRouter 服务或模型暂不可用。",
    "format_unavailable": "模型未能使用严格输出格式。",
    "report_validation": "模型研报未通过证据校验。",
    "invalid_response": "OpenRouter 响应无效。",
    "truncated": "模型输出被截断。",
    "empty": "模型未返回可用内容。",
    "redirect": "已阻止 OpenRouter 重定向。",
}


class MonitorInputError(ValueError):
    """手动扫描参数不合法。"""


def _valid_wallet(address):
    if not isinstance(address, str) or not 32 <= len(address) <= 44:
        return False
    value = 0
    for symbol in address:
        digit = _BASE58.find(symbol)
        if digit < 0:
            return False
        value = value * 58 + digit
    leading_zeroes = len(address) - len(address.lstrip("1"))
    return leading_zeroes + (value.bit_length() + 7) // 8 == 32


def _validate_input(wallet_address, threshold_usd, limit, generate_ai_report):
    if not _valid_wallet(wallet_address):
        raise MonitorInputError("钱包地址须为有效的 Solana 公钥。")
    if type(limit) is not int or not 1 <= limit <= 20:
        raise MonitorInputError("查询笔数必须是 1 到 20 的整数。")
    if type(generate_ai_report) is not bool:
        raise MonitorInputError("是否生成研报必须使用布尔值。")
    try:
        threshold = Decimal(str(threshold_usd))
    except InvalidOperation:
        threshold = Decimal(0)
    if not threshold.is_finite() or threshold <= 0:
        raise MonitorInputError("美元阈值须为有限正数。")
    return threshold


def _error(errors, code, *, signature=None):
    entry = {"code": code, "message": _ERROR_TEXT[code]}
    if signature is not None:
        entry["signature"] = signature
    errors.append(entry)
    return entry["message"]


def _is_rate_limit(error):
    return ((isinstance(error, RPCHTTPError) and error.status_code == 429)
            or (isinstance(error, RPCMethodError) and error.code in (429, -32429)))


def _scan_details(rows, wallet, coverage, errors):
    events, seen = [], set()
    for row in rows:
        signature = row.get("signature") if isinstance(row, dict) else None
        if not isinstance(signature, str) or not _SIGNATURE.fullmatch(signature) or signature in seen:
            _error(errors, "invalid_signature_row")
            continue
        seen.add(signature)
        coverage["details_attempted"] += 1
        try:
            transaction = get_transaction(signature)
        except SolanaRPCError as error:
            if _is_rate_limit(error):
                _error(errors, "rpc_rate_limited", signature=signature)
                break
            _error(errors, "rpc_transaction_failed", signature=signature)
            continue
        if transaction is None:
            _error(errors, "transaction_not_found", signature=signature)
            continue
        coverage["details_fetched"] += 1
        try:
            if transaction["transaction"]["signatures"][0] != signature:
                raise ValueError
            parsed = parse_sol_transfers(transaction, wallet)
        except (ValueError, TypeError, KeyError, IndexError):
            coverage["parse_failures"] += 1
            _error(errors, "transaction_parse_failed", signature=signature)
            continue
        coverage["transactions_parsed"] += 1
        events.extend({field: event[field] for field in _EVENT_FIELDS} for event in parsed)
    coverage["failed"] = len(rows) - coverage["transactions_parsed"]
    coverage["details_not_attempted"] = len(rows) - coverage["details_attempted"]
    if not coverage["failed"]:
        coverage["status"] = "complete"
    else:
        coverage["status"] = "partial" if coverage["transactions_parsed"] else "failed"
    return events


def _market_snapshot(market, errors):
    try:
        snapshot = get_sol_market_data()
    except CoinGeckoError as error:
        if isinstance(error, CoinGeckoKeyError):
            code = "market_key_unavailable"
        elif isinstance(error, CoinGeckoNetworkError):
            code = "market_network_failed"
        elif isinstance(error, CoinGeckoHTTPError):
            code = "market_http_failed"
        else:
            code = "market_invalid"
        market["status"] = "unavailable"
        market["valuation_at"] = int(time())
        return None, _error(errors, code)

    now = int(time())
    snapshot = {field: snapshot.get(field) for field in (
        "coin_id", "price_usd", "market_cap_usd", "volume_24h_usd", "price_change_24h_pct",
        "price_updated_at", "fetched_at", "source",
    )}
    age = now - snapshot["price_updated_at"]
    market.update(data=snapshot, age_seconds=age, valuation_at=now, status="fresh")
    if age < 0:
        market["status"] = "unavailable"
        return snapshot, _error(errors, "market_invalid")
    if age > DEFAULT_MAX_PRICE_AGE_SECONDS:
        market["status"] = "stale"
        _error(errors, "market_stale")
    return snapshot, None


def _safe_attempt(attempt):
    usage = attempt.get("usage")
    tokens = None
    if isinstance(usage, dict):
        tokens = {key: usage[key] for key in ("prompt_tokens", "completion_tokens", "total_tokens")
                  if type(usage.get(key)) is int and usage[key] >= 0} or None
    model = attempt.get("model")
    requested = attempt.get("requested_model")
    mode = attempt.get("format")
    code = attempt.get("error")
    return {
        "model": model if model in APPROVED_MODELS else None,
        "requested_model": requested if requested in APPROVED_MODELS else None,
        "format": mode if mode in ("json_schema", "prompt_json") else None,
        "usage": tokens,
        "error_code": code if code in _AI_ERROR_TEXT else ("report_failed" if code else None),
    }


def _attach_report(result, enabled):
    matched = [event for event in result["events"] if event["threshold_status"] == "matched"]
    report = result["ai_report"]
    if not enabled or not matched:
        return
    # RPC 的返回顺序用于同一 slot 的并列，单笔交易按解析器的指令顺序。
    selected = max(matched, key=lambda event: event["slot"])
    for event in matched:
        if event is not selected and event["evidence"] is not None:
            event["report_status"] = "not_selected"
    report.update(signature=selected["signature"], instruction_index=selected["instruction_index"])
    if selected["evidence"] is None:
        report.update(status="failed", error={"code": "evidence_failed", "message": _ERROR_TEXT["evidence_failed"]})
        return
    try:
        generated = generate_report(selected["evidence"], max_requests=3)
    except OpenRouterError as error:
        generated = {"status": "failed", "error": {"code": error.code}, "attempts": []}
    report["attempts"] = [_safe_attempt(attempt) for attempt in generated["attempts"]]
    if generated["status"] == "generated":
        selected["report_status"] = "generated"
        report.update(status="generated", report=generated["report"])
        return
    selected["report_status"] = "failed"
    code = (generated.get("error") or {}).get("code")
    code = code if code in _AI_ERROR_TEXT else "report_failed"
    report.update(status="failed", error={"code": code,
                                         "message": _AI_ERROR_TEXT.get(code, _ERROR_TEXT["report_failed"])})
    _error(result["errors"], "report_failed", signature=selected["signature"])


def _json_value(value):
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, dict):
        return {key: _json_value(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_json_value(item) for item in value]
    return value


def check_wallet(wallet_address, threshold_usd, limit=10, *, generate_ai_report=False):
    """顺序执行一次近期扫描；返回普通 JSON 类型的结果。"""
    threshold = _validate_input(wallet_address, threshold_usd, limit, generate_ai_report)
    coverage = {
        "status": "pending", "requested": limit, "signatures_returned": None,
        "details_attempted": 0, "details_not_attempted": None, "details_fetched": 0,
        "transactions_parsed": 0, "parse_failures": 0, "failed": None,
    }
    market = {"status": "not_requested", "data": None, "age_seconds": None,
              "valuation_at": None, "max_age_seconds": DEFAULT_MAX_PRICE_AGE_SECONDS}
    result = {
        "wallet_address": wallet_address, "threshold_usd": str(threshold),
        "queried_at": int(time()), "mode": "live", "outcome": None, "coverage": coverage,
        "market": market, "events": [], "errors": [],
        "threshold_counts": dict.fromkeys(("matched", "not_matched", "unknown", "excluded_self"), 0),
        "ai_report": {"status": "not_applicable" if generate_ai_report else "disabled",
                      "signature": None, "instruction_index": None, "report": None,
                      "attempts": [], "error": None},
        "limitations": [
            "覆盖近期最终确认的签名；详情获取或解析失败的交易无法判断。",
            "仅识别符合当前规则的顶层原生 SOL 转账。",
            "美元估值依据查询时行情；地址归属和交易目的未知。",
        ],
    }
    errors = result["errors"]
    try:
        rows = get_signatures_for_address(wallet_address, limit=limit)
    except SolanaRPCError as error:
        _error(errors, "rpc_rate_limited" if _is_rate_limit(error) else "rpc_signatures_failed")
        coverage["status"] = "failed"
        result["outcome"] = "scan_failed"
        return result
    rows = rows[:limit]
    coverage["signatures_returned"] = len(rows)
    events = _scan_details(rows, wallet_address, coverage, errors)
    if not events:
        result["outcome"] = {"complete": "no_transfers", "partial": "scan_incomplete",
                             "failed": "scan_failed"}[coverage["status"]]
        return result

    snapshot, market_error = _market_snapshot(market, errors)
    counts = result["threshold_counts"]
    for event in events:
        valued = value_transfer(event, snapshot, threshold, now=market["valuation_at"],
                                market_data_error=market_error)
        status = valued["threshold_status"]
        counts[status] += 1
        evidence = None
        report_status = "not_applicable"
        if status == "matched":
            report_status = "eligible" if generate_ai_report else "disabled"
            try:
                evidence = build_report_evidence(valued, snapshot, wallet_address, mode="live")
            except EvidenceError:
                report_status = "evidence_failed"
                _error(errors, "evidence_failed", signature=event["signature"])
        if valued["valuation_error"] is not None:
            if market_error or market["status"] == "stale":
                valued["valuation_error"] = market_error or _ERROR_TEXT["market_stale"]
            else:
                valued["valuation_error"] = _error(errors, "valuation_failed", signature=event["signature"])
        result["events"].append(dict(valued, evidence=evidence, report_status=report_status))

    if coverage["failed"]:
        result["outcome"] = "scan_incomplete"
    elif counts["unknown"]:
        result["outcome"] = "valuation_incomplete"
    else:
        result["outcome"] = "matched" if counts["matched"] else "no_matches"
    _attach_report(result, generate_ai_report)
    return _json_value(result)
