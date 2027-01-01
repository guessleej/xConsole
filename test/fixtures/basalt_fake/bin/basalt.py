"""測試用的假 Basalt：doctor 回檢查結果；serve 讀第 2 版設定檔，先回「還在載入」再回「載好了」，
每個請求印一行跟真的一樣格式的統計。設定了 XC_FAKE_FAIL 就照指定的方式失敗。"""
import json
import os
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

FAIL = os.environ.get("XC_FAKE_FAIL", "")
a = sys.argv[1:]
if a[0] == "doctor":
    bad = FAIL == "doctor"
    print(json.dumps({"schema": 1, "ok": not bad, "checks": [
        {"id": "driver", "status": "pass", "message": "driver 620.70"},
        {"id": "cublas", "status": "fail" if bad else "pass", "message": "cuBLAS 13 was not found" if bad else "cuBLAS 13"}]}))
    sys.exit(1 if bad else 0)

cfg_path = a[a.index("--config") + 1]
with open(cfg_path, encoding="utf-8") as fh:
    cfg = json.load(fh)
entry, server = cfg["models"][0], cfg["server"]
KEY = ""
if "--api-key-file" in a:
    with open(a[a.index("--api-key-file") + 1], encoding="utf-8") as fh:
        KEY = fh.readline().strip()
if server["host"] == "0.0.0.0" and not KEY:
    sys.exit("error: --host 0.0.0.0 needs --api-key")
if FAIL == "serve" or entry["max-context"] == 77824:
    print("error: the model does not fit: 31.2 GiB needed, 12.0 GiB free", flush=True)
    sys.exit(78)
T0 = time.time()


class H(BaseHTTPRequestHandler):
    def log_message(self, *x):
        pass

    def _send(self, code, obj):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def _ok(self):
        if KEY and self.headers.get("Authorization", "") != f"Bearer {KEY}":
            self._send(401, {"error": "need key"})
            return False
        return True

    def do_GET(self):  # noqa: N802
        if self.path == "/health":
            done = time.time() - T0 > 2
            self._send(200, {"status": "ok", "loaded": done, "percent": 100 if done else 40})
        elif self.path.rstrip("/") == "/v1/models" and self._ok():
            self._send(200, {"data": [{"id": entry["alias"]}]})

    def do_POST(self):  # noqa: N802
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if not self._ok():
            return
        if server.get("request-lines"):
            print("[server] request prompt 120 cached 20 output 8 prompt_read 50 ms total 400 ms prefill 2000.0 tok/s "
                  "decode 88.5 tok/s", flush=True)
        self._send(200, {"choices": [{"message": {"role": "assistant", "content": "ok"}}],
                         "usage": {"prompt_tokens": 120, "completion_tokens": 8}})


ThreadingHTTPServer((server["host"], server["port"]), H).serve_forever()
