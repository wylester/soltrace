"""Long Tail 本地网页服务。"""

import argparse
import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Lock

from backend.monitor_service import MonitorInputError, check_wallet
from main import load_coingecko_key


FRONTEND = Path(__file__).resolve().parent / "frontend"
_STATIC = {
    "/": ("index.html", "text/html"),
    "/index.html": ("index.html", "text/html"),
    "/style.css": ("style.css", "text/css"),
    "/app.js": ("app.js", "text/javascript"),
}
_MAX_BODY = 4096
_CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
        "base-uri 'none'; frame-ancestors 'none'; form-action 'self'")


class MonitorHTTPServer(ThreadingHTTPServer):
    """本地服务，同一进程同一时刻只运行一轮扫描。"""

    def __init__(self, port=8000):
        self.scan_lock = Lock()
        super().__init__(("127.0.0.1", port), MonitorRequestHandler)


class MonitorRequestHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        # 不记录请求行、头部、上游响应或局部变量。
        pass

    def _send(self, status, mime, body, *, head=False):
        self.send_response(status)
        self.send_header("Content-Type", mime + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", _CSP)
        self.end_headers()
        if not head:
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError, TimeoutError):
                pass

    def _json(self, status, data):
        body = json.dumps(data, ensure_ascii=False, allow_nan=False).encode("utf-8")
        self._send(status, "application/json", body, head=self.command == "HEAD")

    def _error(self, status, code, message):
        self._json(status, {"error": {"code": code, "message": message}})

    def _local_request(self):
        host = f"127.0.0.1:{self.server.server_port}"
        origin = self.headers.get("Origin")
        if self.headers.get("Host") != host or (origin is not None and origin != f"http://{host}"):
            self._error(403, "origin_denied", "仅接受本机网页发起的请求。")
            return False
        return True

    def do_GET(self):
        if not self._local_request():
            return
        asset = _STATIC.get(self.path)
        if asset is None:
            self._error(404, "not_found", "资源不存在。")
            return
        filename, mime = asset
        try:
            body = (FRONTEND / filename).read_bytes()
        except OSError:
            self._error(500, "asset_unavailable", "网页资源暂不可用。")
            return
        self._send(200, mime, body, head=self.command == "HEAD")

    do_HEAD = do_GET

    def do_POST(self):
        if not self._local_request():
            return
        if self.path != "/api/check":
            self._error(404, "not_found", "接口不存在。")
            return
        if self.headers.get_content_type() != "application/json":
            self._error(415, "invalid_content_type", "请提交 JSON 数据。")
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            size = 0
        if size > _MAX_BODY:
            self._error(413, "body_too_large", "请求内容超过限制。")
            return
        if size <= 0:
            self._error(400, "invalid_body", "缺少有效的 JSON 请求。")
            return
        self.connection.settimeout(10)
        try:
            payload = json.loads(self.rfile.read(size))
        except (ValueError, RecursionError, OSError):
            self._error(400, "invalid_body", "缺少有效的 JSON 请求。")
            return
        if not isinstance(payload, dict) or set(payload) != {"wallet", "threshold_usd", "limit", "ai_report"}:
            self._error(400, "invalid_fields", "请求须包含钱包、美元阈值、扫描笔数和研报设置。")
            return
        if not self.server.scan_lock.acquire(blocking=False):
            self._error(409, "scan_in_progress", "已有扫描正在执行，请等待完成。")
            return
        try:
            result = check_wallet(payload["wallet"], payload["threshold_usd"], payload["limit"],
                                  generate_ai_report=payload["ai_report"])
            # JSON 中保留后端原值，并补充浏览器可精确显示的 SOL 数量字符串。
            for event in result["events"]:
                whole, fraction = divmod(event["amount_lamports"], 1_000_000_000)
                event["amount_sol"] = f"{whole}.{fraction:09d}"
            self._json(200, result)
        except MonitorInputError:
            self._error(400, "invalid_input", "请检查钱包地址、正数美元阈值和 1 到 20 的扫描笔数。")
        except Exception:
            print("本地扫描未能完成。", file=sys.stderr)
            self._error(500, "scan_error", "扫描暂未完成，请稍后手动重试。")
        finally:
            self.server.scan_lock.release()


def main():
    parser = argparse.ArgumentParser(description="在本机打开 Long Tail 网页。")
    parser.add_argument("--port", type=int, default=8000, help="本机监听端口，默认 8000")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("端口须为 1 到 65535。")
    load_coingecko_key()
    with MonitorHTTPServer(args.port) as server:
        print(f"Long Tail · http://127.0.0.1:{server.server_port}", file=sys.stderr, flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
