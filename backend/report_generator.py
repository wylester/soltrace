"""从公开证据生成并核验中文 JSON 研报。"""

import json

from backend.openrouter_client import OpenRouterError, chat_completion, load_openrouter_config
from backend.report_evidence import normalize_report_evidence


class ReportValidationError(ValueError):
    """模型内容未通过本地结构或证据校验。"""


def _entry(text, *evidence_ids):
    return {"text": text, "evidence_ids": list(evidence_ids)}


def _approved_entries(evidence):
    chain, market, value = (evidence[key] for key in ("E1", "E2", "E3"))
    direction = {"in": "转入", "out": "转出"}[chain["direction"]]
    mode = {"live": "实时查询", "replay": "历史快照回放"}[evidence["mode"]]
    block_time = chain["block_time"]
    block_time = str(block_time) if block_time is not None else "未知"
    return {
        "facts": [
            _entry(f"交易 {chain['signature']} 的顶层指令索引 {chain['instruction_index']} "
                   f"为监控钱包{direction} {chain['amount_sol']} SOL，"
                   f"即 {chain['amount_lamports']} lamports。交易时间（UTC Unix 秒）为 {block_time}。", "E1"),
            _entry(f"{mode}使用 CoinGecko 的每 SOL {market['price_usd']} 美元行情。"
                   f"价格更新时间为 {market['price_updated_at']}，行情查询时间为 {market['fetched_at']}"
                   "（均为 UTC Unix 秒）。", "E2"),
            _entry(f"按查询时取得的行情，转账估值为 {value['amount_usd']} 美元，"
                   f"阈值为 {value['threshold_usd']} 美元，已达到阈值（matched）。", "E2", "E3"),
        ],
        "inferences": [
            _entry("按本次监控条件，这笔转账值得纳入观察记录。", "E1", "E3"),
            _entry("在同一价格快照下，此估值可用于比较不同原生 SOL 转账的规模。", "E1", "E2", "E3"),
            _entry("现有证据只支持资金流向判断，交易动机仍需其他证据。", "E1", "E4"),
        ],
        "unknowns": evidence["E4"]["limitations"],
    }


def _strict_schema(approved):
    fields = {}
    for section in ("facts", "inferences"):
        fields[section] = {"type": "array", "items": {
            "type": "object", "additionalProperties": False,
            "required": ["text", "evidence_ids"],
            "properties": {
                "text": {"type": "string", "enum": [row["text"] for row in approved[section]]},
                "evidence_ids": {"type": "array", "items": {
                    "type": "string", "enum": ["E1", "E2", "E3", "E4"],
                }},
            },
        }}
    fields["unknowns"] = {"type": "array", "items": {"type": "string", "enum": approved["unknowns"]}}
    return {"type": "json_schema", "json_schema": {
        "name": "sol_transfer_report", "strict": True,
        "schema": {"type": "object", "properties": fields,
                   "required": list(fields), "additionalProperties": False},
    }}


def _reject_duplicate_keys(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ReportValidationError("模型输出包含重复的 JSON 键。")
        obj[key] = value
    return obj


def _validate_report(content, approved):
    try:
        report = json.loads(content, object_pairs_hook=_reject_duplicate_keys)
    except (ValueError, RecursionError):
        raise ReportValidationError("模型输出不是有效的研报 JSON。") from None
    if not isinstance(report, dict) or report.keys() != approved.keys():
        raise ReportValidationError("研报字段缺失或包含未批准的字段。")
    for section, allowed in approved.items():
        rows = report[section]
        if not isinstance(rows, list) or not rows:
            raise ReportValidationError("研报栏目必须是非空列表。")
        seen = []
        for row in rows:
            if section == "unknowns":
                if not isinstance(row, str):
                    raise ReportValidationError("未知项必须是文本。")
            elif (
                not isinstance(row, dict) or row.keys() != {"text", "evidence_ids"}
                or not isinstance(row["text"], str)
                or not isinstance(row["evidence_ids"], list)
                or any(not isinstance(ref, str) for ref in row["evidence_ids"])
            ):
                raise ReportValidationError("事实或推断的内容或引用格式无效。")
            if row not in allowed or row in seen:
                raise ReportValidationError("研报包含不受支持、引用不符或重复的内容。")
            seen.append(row)
        if section in ("facts", "unknowns") and len(rows) != len(allowed):
            raise ReportValidationError("研报遗漏必需的事实或证据局限。")
    return report


def generate_report(evidence, *, config=None, max_requests=3):
    """仅为触发事件编排中文证据条目，限次尝试后返回结果与证据。"""
    if type(max_requests) is not int or not 1 <= max_requests <= 3:
        raise ValueError("max_requests 应为 1 到 3")
    public_evidence = normalize_report_evidence(evidence)
    result = {"status": "skipped", "evidence": public_evidence, "report": None,
              "attempts": [], "error": None}
    if public_evidence is None:
        return result
    if config is None:
        try:
            config = load_openrouter_config()
        except OpenRouterError as error:
            return dict(result, status="failed", error={"code": error.code, "message": str(error)})
    approved = _approved_entries(public_evidence)
    messages = [
        {"role": "system", "content": (
            "你为公开 SOL 转账资料编排中文研报。只输出 JSON 对象，包含 facts、inferences、unknowns。"
            "逐字复制全部 facts 和 unknowns，可按重要性排序。"
            "从候选 inferences 选至少一项并逐字复制，保留每项 evidence_ids 的原顺序。"
            "不得添加其他文本、推断或引用。不得认定卖出、交易所充值、巨鲸、市场因果关系"
            "或把查询时估值当作交易发生时价值。"
        )},
        {"role": "user", "content": json.dumps(
            {"evidence": public_evidence, "approved_report_entries": approved}, ensure_ascii=False
        )},
    ]

    model, strict = config.model, True
    retryable = {"network", "provider", "empty", "invalid_response", "truncated", "report_validation"}
    for _ in range(max_requests):
        attempt = {"requested_model": model, "format": "json_schema" if strict else "prompt_json",
                   "model": None, "usage": None, "error": None}
        try:
            completion = chat_completion(messages, config, model=model,
                                         response_format=_strict_schema(approved) if strict else None)
            attempt["model"] = completion["model"]
            attempt["usage"] = completion["usage"]
            report = _validate_report(completion["content"], approved)
        except OpenRouterError as error:
            failure = {"code": error.code, "message": str(error)}
            attempt["usage"] = error.usage
            if error.code in ("missing_key", "invalid_key", "invalid_endpoint", "unapproved_model",
                              "invalid_config", "invalid_request"):
                return dict(result, status="failed", error=failure)
        except ReportValidationError:
            failure = {"code": "report_validation", "message": "模型研报未通过本地证据校验。"}
        else:
            result["attempts"].append(attempt)
            return dict(result, status="generated", report=report)
        attempt["error"] = failure["code"]
        result["attempts"].append(attempt)
        if failure["code"] == "format_unavailable" and strict:
            strict = False
        elif failure["code"] in retryable and model == config.model:
            model, strict = config.fallback_model, True
        else:
            break
    return dict(result, status="failed", error=failure)
