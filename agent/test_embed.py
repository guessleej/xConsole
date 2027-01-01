#!/usr/bin/env python3
"""嵌入模型與思考強度：代理怎麼認、怎麼啟動、怎麼把強度換成每種模型聽得懂的寫法。
跑法：python3 test_embed.py（隔離HOME，不連外）
"""
import json
import os
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

os.environ["HOME"] = tempfile.mkdtemp(prefix="xc-embed-")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import xconsole_agent as A  # noqa: E402

OK = True


def check(name, cond, detail=""):
    global OK
    print(f"[{'通過' if cond else '失敗'}] {name}" + (f"：{detail}" if detail and not cond else ""))
    OK = OK and bool(cond)


class Fake(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):  # noqa: N802
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        ok = self.path == "/v1/embeddings"
        b = json.dumps({"data": [{"index": 0, "embedding": [0.1, 0.2, 0.3]}]} if ok else {"error": {"message": "不會聊天"}}).encode()
        self.send_response(200 if ok else 501)
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)


srv = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
threading.Thread(target=srv.serve_forever, daemon=True).start()
PORT = srv.server_address[1]


def prof(arch, **kw):
    return A.gguf_profile({"general.architecture": arch, **{k.replace("__", "."): v for k, v in kw.items()}})


print("== 認得嵌入模型 ==")
check("檔頭寫了取向量的方式就是嵌入模型", prof("qwen3", qwen3__pooling_type=3)["embedding"])
check("編碼器架構沒寫也算", prof("gemma-embedding")["embedding"] and prof("nomic-bert")["embedding"])
check("一般聊天模型不算", not prof("gemma3")["embedding"])
check("重排序模型不算（用法不同）", not prof("bert", bert__pooling_type=4)["embedding"])
check("嵌入模型的能力只有「嵌入」", A.model_caps({"caps": ["文字", "看圖"]}, {"embedding": True, "vision": True}) == ["嵌入"])
check("換回聊天模型，「嵌入」拿掉", A.model_caps({"caps": ["嵌入"]}, {}) == ["文字"])

print("== 啟動參數 ==")
exe = "/bin/echo"
raw = {"exe": exe, "model": "/x/m.gguf", "port": 1, "alias": "e", "ctx": 2048, "parallel": 4, "embedding": True}
argv = A.llama_argv(raw)
check("帶 --embeddings，批次跟上下文一樣大", "--embeddings" in argv and argv[argv.index("-ub") + 1] == "2048" and argv[argv.index("-b") + 1] == "2048", argv)
check("聊天模型不帶", "--embeddings" not in A.llama_argv({**raw, "embedding": False}))

print("== 探測與對話 ==")
slot = {"id": "s1", "kind": "service", "unit": "u", "role": "嵌入", "port": PORT, "caps": ["嵌入"]}
check("探測打 /v1/embeddings，不打聊天", A.gen_probe(slot) == (True, ""), A.gen_probe(slot))
check("聊天欄位照舊打聊天端點", A.gen_probe({**slot, "caps": ["文字"]})[0] is False)
reg = A.registry()
reg["slots"] = [slot]
A.save_json(A.REGISTRY, reg)
r = A.chat_request("s1", {"messages": [{"role": "user", "content": "嗨"}]})
check("拿嵌入模型聊天：講清楚為什麼不行", r[0] == 400 and "嵌入模型" in r[1], r)

print("== 思考強度 ==")
tp = A.think_control
check("樣板認得 reasoning_effort → 分級", tp("{{ reasoning_effort }}{{ enable_thinking }}") == "level")
check("只有開關 → 用長度上限", tp("{% if enable_thinking %}") == "budget")
check("都沒有 → 不會思考", tp("hi") == "" and tp(None) == "")
T = A.think_args
check("分級：送 reasoning_effort", T("high", "level", False, "llama") == {"chat_template_kwargs": {"reasoning_effort": "high"}})
check("只有開關：開＋思考長度上限，低比高短", T("low", "budget", True, "llama")["reasoning_budget_tokens"]
      < T("high", "budget", True, "llama")["reasoning_budget_tokens"])
check("關：有開關就關開關", T("off", "level", True, "llama") == {"chat_template_kwargs": {"enable_thinking": False}})
check("關：沒有開關的用上限0", T("off", "level", False, "llama") == {"reasoning_budget_tokens": 0})
check("不會思考的模型什麼都不送", T("high", "", False, "llama") == {} and T("off", "", False, "llama") == {})
check("Basalt四種等級，關是none", T("off", "", False, "basalt") == {"reasoning_effort": "none"} and T("high", "", False, "basalt") == {"reasoning_effort": "high"})
check("Strata只有開關", T("medium", "", False, "strata") == {"chat_template_kwargs": {"enable_thinking": True}})
reg["slots"] = [{**slot, "caps": ["文字"]}]
A.save_json(A.REGISTRY, reg)
r = A.chat_request("s1", {"messages": [{"role": "user", "content": "嗨"}], "think_level": "max"})
check("強度只收固定四種", r[0] == 400 and "思考強度" in r[1], r)

print("全部通過" if OK else "有項目失敗")
sys.exit(0 if OK else 1)
