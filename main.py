"""Long Tail 钱包手动检查的命令行入口。"""

import argparse
import json
import os
import sys
from pathlib import Path

from backend.monitor_service import MonitorInputError, check_wallet


def load_coingecko_key(path=None):
    """只从项目 .env 读取 CoinGecko 配置，环境变量优先。"""
    name = "COINGECKO_API_KEY"
    if name in os.environ:
        return
    path = Path(path) if path is not None else Path(__file__).resolve().parent / ".env"
    value = None
    try:
        with path.open(encoding="utf-8-sig") as config:
            for line in config:
                key, separator, text = line.partition("=")
                if separator and key.strip() == name:
                    value = text.strip()
    except (OSError, UnicodeError):
        return
    if value is not None:
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        os.environ.setdefault(name, value)


def main(argv=None):
    parser = argparse.ArgumentParser(description="手动检查 Solana 钱包近期的原生 SOL 转账。")
    parser.add_argument("--wallet", required=True, help="待检查的 Solana 钱包地址")
    parser.add_argument("--threshold-usd", required=True, help="演示或监控用的正数美元阈值")
    parser.add_argument("--limit", type=int, default=10, help="查询交易笔数，默认 10，最多 20")
    parser.add_argument("--ai-report", action="store_true", help="为最近的触发事件生成一份研报")
    args = parser.parse_args(argv)

    load_coingecko_key()
    try:
        result = check_wallet(args.wallet, args.threshold_usd, args.limit,
                              generate_ai_report=args.ai_report)
    except MonitorInputError as error:
        parser.error(str(error))

    print(json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False))
    return 1 if result["coverage"]["status"] == "failed" else 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
