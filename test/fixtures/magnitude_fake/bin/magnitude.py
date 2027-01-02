"""測試用的假 Magnitude 推理服務：version、doctor、serve。管理 API 只做代理用得到的那幾條，
載入分兩段回報進度；對話把收到的請求原樣放進回答，測試才看得出閘口改了什麼。檔名有 Refused 的模型一律拒絕。"""
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

a = sys.argv[1:]
if a[0] == "version":
    print(json.dumps({"version": "0.1.0", "native_build": "0.1.0+fake"}))
    sys.exit(0)
if a[0] == "doctor":
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    sys.exit("error: bad install" if os.path.exists(os.path.join(here, "broken")) else 0)


def opt(name):
    return a[a.index(name) + 1]


TOKEN = os.environ["MAGNITUDE_ICN_AUTH_TOKEN"]
PROXY = os.environ.get("HTTPS_PROXY", "")
with open(opt("--local-models-config"), encoding="utf-8") as fh:
    ROOT = json.load(fh)["roots"][0]["path"]
with open(opt("--installation"), encoding="utf-8") as fh:
    assert json.load(fh) == {"schemaVersion": 1, "nativeBuild": "0.1.0+fake"}
HOST, PORT = opt("--bind").rsplit(":", 1)
STATE = {"ctx": None, "life": None}


def parent_gone():
    while sys.stdin.buffer.read(4096):
        pass
    os._exit(0)


threading.Thread(target=parent_gone, daemon=True).start()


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

    def _body(self):
        return json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"null")

    def _ok(self):
        return self.headers.get("Authorization") == f"Bearer {TOKEN}"

    def do_GET(self):  # noqa: N802
        if self.path == "/health":
            self._send(200, {"status": "ok"})
        elif not self._ok():
            self._send(401, {"error": {"message": "bad token"}})
        elif self.path == "/api/v1/local-models":
            self._send(200, {"reconciliationComplete": True, "models": [
                {"id": f"local:{f}", "files": [{"path": os.path.join(ROOT, f)}]} for f in sorted(os.listdir(ROOT)) if f.endswith(".gguf")]})
        else:
            self._send(200, {"instances": [STATE["life"]] if STATE["life"] else []})

    def do_PUT(self):  # noqa: N802
        STATE["ctx"] = self._body()["contexts"][0]["context"]["tokens"]
        self._send(200, {})

    def do_POST(self):  # noqa: N802
        body = self._body()
        if not self._ok():
            return self._send(401, {"error": {"message": "bad token"}})
        if self.path == "/api/v1/instances":
            if "Refused" in body["modelId"]:
                return self._send(422, {"error": {"code": "model_unsupported", "message": "llama features outside the admitted set"}})
            STATE["life"] = {"modelId": body["modelId"], "lifecycle": {"_tag": "Loading", "stage": "compiling", "fraction": 0.4}}
            time.sleep(2.5)
            STATE["life"] = {"modelId": body["modelId"], "lifecycle": {"_tag": "Ready"}}
            return self._send(200, STATE["life"])
        seen = json.dumps({"path": self.path, "ctx": STATE["ctx"], "proxy": PROXY, "body": body}, ensure_ascii=False)
        usage = {"prompt_tokens": 120, "completion_tokens": 40, "prompt_tokens_details": {"cached_tokens": 20}}
        timings = {"prompt_per_second": 2000.0, "predicted_per_second": 88.5}
        if not body.get("stream"):
            return self._send(200, {"model": body["model"], "choices": [{"message": {"role": "assistant", "content": seen}}], "usage": usage, "timings": timings})
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for d in ({"model": body["model"], "choices": [{"delta": {"content": '{"model": "不要改到內容"}'}}]},
                  {"model": body["model"], "choices": [], "usage": usage, "timings": timings}):
            self.wfile.write(b"data: " + json.dumps(d, ensure_ascii=False).encode() + b"\n\n")
            self.wfile.flush()
        self.wfile.write(b"data: [DONE]\n\n")


ThreadingHTTPServer((HOST, int(PORT)), H).serve_forever()
