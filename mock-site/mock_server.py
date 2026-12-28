"""
Mock EOC Board Server
- GET  /            → board.html（模擬災情看板）
- GET  /api/disasters → 回傳目前災情 JSON（供 A2 Scraper 使用）
- POST /api/disasters → 更新災情資料
- 其餘 GET           → 靜態檔案服務
"""

import http.server
import socketserver
import json
import os
import sys
from urllib.parse import urlparse, parse_qs

import board_data_generator

# Windows 主控台預設 cp950，無法輸出 emoji（⚡✅）等字元會讓請求處理崩潰；改用 UTF-8 輸出。
if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

PORT = 8081
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_FILE = os.path.join(SCRIPT_DIR, "disaster_data.json")

# 預設空資料（尚未開設應變中心）
DEFAULT_DATA = {"disasters": [], "generated_at": None, "event_name": ""}


def _load_data() -> dict:
    if os.path.exists(DATA_FILE):
        try:
            with open(DATA_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return DEFAULT_DATA.copy()


def _save_data(data: dict):
    with open(DATA_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


class MockBoardHandler(http.server.SimpleHTTPRequestHandler):

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=SCRIPT_DIR, **kwargs)

    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path == "/api/disasters/generate":
            self._handle_generate(parse_qs(parsed.query))
        elif parsed.path == "/api/disasters":
            self._serve_json(_load_data())
        elif parsed.path in ("/", "/board", "/board.html"):
            self._serve_file("board.html", "text/html; charset=utf-8")
        else:
            super().do_GET()

    def _handle_generate(self, query: dict):
        """一鍵產生各局處災情：?severity=high|medium|low&event=事件名 → 產生並存檔後回傳。"""
        severity = (query.get("severity", ["high"])[0] or "high").lower()
        if severity not in ("high", "medium", "low"):
            severity = "high"
        event = query.get("event", [board_data_generator.DEFAULT_EVENT_NAME])[0]
        payload = board_data_generator.generate_disaster_payload(severity=severity, event_name=event)
        _save_data(payload)
        print(f"⚡ 一鍵產生 {len(payload['disasters'])} 筆各局處災情"
              f"（severity={severity}，event={payload['event_name']}）")
        self._serve_json(payload)

    def do_POST(self):
        if self.path == "/api/disasters":
            length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(length)
            try:
                data = json.loads(body.decode("utf-8"))
                _save_data(data)
                self._send_json({"status": "ok", "count": len(data.get("disasters", []))})
                print(f"✅ 更新 {len(data.get('disasters', []))} 筆災情資料")
            except Exception as e:
                self._send_error(f"解析失敗：{e}")
        else:
            self.send_error(404)

    def do_OPTIONS(self):
        self.send_response(200)
        self._cors_headers()
        self.end_headers()

    # ── 輔助 ──────────────────────────────────────────────────

    def _serve_json(self, data: dict):
        body = json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self._cors_headers()
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, data: dict):
        self._serve_json(data)

    def _send_error(self, msg: str):
        body = json.dumps({"status": "error", "message": msg}, ensure_ascii=False).encode("utf-8")
        self.send_response(500)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self._cors_headers()
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _serve_file(self, filename: str, content_type: str):
        path = os.path.join(SCRIPT_DIR, filename)
        if not os.path.exists(path):
            self.send_error(404, f"{filename} not found")
            return
        with open(path, "rb") as f:
            body = f.read()
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self._cors_headers()
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _cors_headers(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")

    def log_message(self, format, *args):
        # 只顯示非靜態檔案請求
        if "/api/" in args[0] if args else True:
            super().log_message(format, *args)


print(f"[START] Mock EOC Board running at http://localhost:{PORT}")
print(f"   看板頁面: http://localhost:{PORT}/")
print(f"   API 端點: http://localhost:{PORT}/api/disasters")
print(f"   一鍵產生: http://localhost:{PORT}/api/disasters/generate?severity=high&event=測試演練")
print(f"            （severity=high/medium/low；產生各局處災情並寫入 disaster_data.json）")
print(f"   資料檔案: {DATA_FILE}")

with socketserver.TCPServer(("", PORT), MockBoardHandler) as httpd:
    httpd.serve_forever()
