"""使用已取得的 SOL 市场快照估值和判断阈值。"""

from decimal import Context, Decimal, DecimalException, Inexact, MAX_EMAX, MIN_EMIN, localcontext
from time import time


DEFAULT_MAX_PRICE_AGE_SECONDS = 300
LAMPORTS_PER_SOL_EXPONENT = -9


def _positive_decimal(value):
    if type(value) not in (Decimal, int, float, str):
        return None
    try:
        number = Decimal(str(value))
    except DecimalException:
        return None
    return number if number.is_finite() and number > 0 else None


def _unix_seconds(value):
    return value if type(value) is int and value > 0 else None


def _usd_value(lamports, price):
    digits = str(lamports)
    sol = Decimal(f"{digits}e{LAMPORTS_PER_SOL_EXPONENT}")
    # 乘积最多占两个系数的位数之和，保留阈值两侧的细微差别。
    precision = len(digits) + len(price.as_tuple().digits)
    with localcontext(Context(prec=precision, Emax=MAX_EMAX, Emin=MIN_EMIN, traps=[Inexact])):
        return sol * price


def value_transfer(
    event,
    market_data,
    threshold_usd,
    *,
    max_price_age_seconds=DEFAULT_MAX_PRICE_AGE_SECONDS,
    now=None,
    market_data_error=None,
):
    """返回事件副本及估值结果。now 为 UTC Unix 秒，可用于固定同一批的判断时间。"""
    threshold = _positive_decimal(threshold_usd)
    if threshold is None:
        raise ValueError("threshold_usd 必须是有限正数")
    if type(max_price_age_seconds) is not int or max_price_age_seconds < 0:
        raise ValueError("max_price_age_seconds 必须是非负整数")
    now = int(time()) if now is None else now
    if _unix_seconds(now) is None:
        raise ValueError("now 必须是正整数 UTC Unix 秒")

    amount = event.get("amount_lamports")
    if type(amount) is not int or not 0 <= amount < 2**64:
        raise ValueError("amount_lamports 必须是有效的非负整数")
    direction = event.get("direction")
    if direction not in ("in", "out", "self"):
        raise ValueError("direction 必须是 in、out 或 self")

    snapshot = market_data if isinstance(market_data, dict) else {}
    price = _positive_decimal(snapshot.get("price_usd"))
    updated_at = _unix_seconds(snapshot.get("price_updated_at"))
    fetched_at = _unix_seconds(snapshot.get("fetched_at"))

    error = market_data_error
    amount_usd = None
    if error is None:
        if market_data is None:
            error = "市场数据不可用"
        elif price is None:
            error = "SOL 美元价格缺失或无效"
        elif updated_at is None or updated_at > now or (
            fetched_at is not None and updated_at > fetched_at
        ):
            error = "价格更新时间缺失或无效"
        elif now - updated_at > max_price_age_seconds:
            error = "SOL 美元价格已过期"
        else:
            try:
                amount_usd = _usd_value(amount, price)
            except DecimalException:
                error = "美元估值超出可表示范围"

    if direction == "self":
        status = "excluded_self"
    elif amount_usd is None:
        status = "unknown"
    elif amount_usd >= threshold:
        status = "matched"
    else:
        status = "not_matched"

    return {
        **event,
        "amount_usd": amount_usd,
        "price_usd": price,
        "price_updated_at": updated_at,
        "price_fetched_at": fetched_at,
        "valuation_basis": "market_price_at_fetch",
        "market_data_source": snapshot.get("source"),
        "threshold_usd": threshold,
        "threshold_status": status,
        "valuation_error": error,
    }
