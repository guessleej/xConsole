"""假的 mlx_lm.server：跟真的一樣沒有金鑰、健康檢查在載入前就回正常、處理中的錯誤一律回404。一個字算一個 token。"""
import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class Args:
    def __init__(self, max_tokens):
        self.max_tokens = max_tokens


class Context:
    def __init__(self, prompt):
        self.prompt, self.prompt_cache_count = prompt, 1


class ResponseGenerator:
    def _tokenize(self, tokenizer, request, args):
        prompt = list("".join(m["content"] if isinstance(m["content"], str) else "" for m in request["messages"]))
        return prompt, [prompt], ["assistant"], "normal", None

    def generate(self, request, args, progress_callback=None):
        prompt = self._tokenize(None, request, args)[0]
        return Context(prompt), iter(["字"] * args.max_tokens)


class APIHandler(BaseHTTPRequestHandler):
    def _send(self, code, obj):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):  # noqa: N802
        self._send(200, {"status": "ok"})

    def do_POST(self):  # noqa: N802
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        opts = sys.argv
        if os.path.exists(os.path.join(opts[opts.index("--model") + 1], "broken")):
            return self._send(404, {"error": "Received 2 parameters not in model"})
        try:
            args = Args(body.get("max_tokens") or int(opts[opts.index("--max-tokens") + 1]))
            _, items = ResponseGenerator().generate(body, args)
            n = sum(1 for _ in items)
        except Exception as ex:  # noqa: BLE001
            return self._send(404, {"error": str(ex)})
        seen = json.dumps({"path": self.path, "opts": opts[1:], "body": body, "n": n, "offline": os.environ.get("HF_HUB_OFFLINE"), "token": os.environ.get("HF_TOKEN")})
        return self._send(200, {"model": body["model"], "choices": [{"message": {"role": "assistant", "content": seen}}],
                                "usage": {"prompt_tokens": 9, "completion_tokens": n}})


def main():
    host, port = sys.argv[sys.argv.index("--host") + 1], int(sys.argv[sys.argv.index("--port") + 1])
    ThreadingHTTPServer((host, port), APIHandler).serve_forever()
