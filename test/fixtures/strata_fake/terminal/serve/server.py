"""測試用的假 Strata 服務：讀設定檔的 host、port、api_key、model_name，講 OpenAI 的 /v1/models 與對話，
STRATA_REQUEST_LINES=1 時每個請求印一行跟真的一樣格式的統計。啟動時把收到的參數與環境寫到設定檔旁邊。"""
import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

a = sys.argv[1:]
cfg_path = a[a.index("--config") + 1]
cfg = json.load(open(cfg_path, encoding="utf-8"))
port = int(a[a.index("--port") + 1])
if cfg.get("broken"):
    sys.exit("engine refused the model")
with open(cfg_path + ".started", "w", encoding="utf-8") as fh:
    json.dump({"argv": a, "arena": os.environ.get("MALLOC_ARENA_MAX"), "lines": os.environ.get("STRATA_REQUEST_LINES"),
               "cwd": os.getcwd(), "exe": sys.executable}, fh)
KEY = (cfg.get("api_key") or "").split(",")[0]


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
        if self.path.rstrip("/") == "/v1/models" and self._ok():
            self._send(200, {"data": [{"id": cfg.get("model_name")}]})

    def do_POST(self):  # noqa: N802
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        if not self._ok():
            return
        if os.environ.get("STRATA_REQUEST_LINES"):
            print("[strata] request prompt 120 cached 20 output 8 prompt_read 50 ms total 400 ms prefill 2000.0 tok/s "
                  "decode 22.5 tok/s", flush=True)
        self._send(200, {"choices": [{"message": {"role": "assistant", "content": "ok"}}],
                         "usage": {"prompt_tokens": 120, "completion_tokens": 8}})


ThreadingHTTPServer((cfg.get("host") or "127.0.0.1", port), H).serve_forever()
