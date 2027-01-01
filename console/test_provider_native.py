#!/usr/bin/env python3
"""第三方API的進一步設定：原生Messages協定（請求與串流換成跟OpenAI一樣的格式）、勾選要用哪些模型與顯示名稱、
輸出上限跟著供應商、快取命中率、用量統計。
跑法：python3 test_provider_native.py（隔離的主控台與假的供應商，不連外）
"""
import json
import os
import sys
import tempfile
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TMP = tempfile.mkdtemp(prefix="xc-pnat-")
os.environ["HOME"] = TMP
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import providers as P  # noqa: E402
import xconsole_server as x  # noqa: E402

OK = True
KEY = "sk" + "-test-native-0123456789PLAIN"
SEEN = []
FLAGS = {"no_think": False, "error": False, "rename": False}
USAGE = {"input_tokens": 100, "cache_read_input_tokens": 300, "cache_creation_input_tokens": 0, "output_tokens": 1}


def check(name, cond, detail=""):
    global OK
    print(f"[{'通過' if cond else '失敗'}] {name}" + (f"：{detail}" if detail and not cond else ""))
    OK = OK and bool(cond)


EVENTS = [
    {"type": "message_start", "message": {"id": "msg_1", "role": "assistant", "content": [], "usage": USAGE}},
    {"type": "ping"},
    {"type": "content_block_start", "index": 0, "content_block": {"type": "thinking", "thinking": ""}},
    {"type": "content_block_delta", "index": 0, "delta": {"type": "thinking_delta", "thinking": "先想一下"}},
    {"type": "content_block_delta", "index": 0, "delta": {"type": "signature_delta", "signature": "abc"}},
    {"type": "content_block_stop", "index": 0},
    {"type": "content_block_start", "index": 1, "content_block": {"type": "text", "text": ""}},
    {"type": "content_block_delta", "index": 1, "delta": {"type": "text_delta", "text": "你好"}},
    {"type": "content_block_stop", "index": 1},
    {"type": "content_block_start", "index": 2, "content_block": {"type": "tool_use", "id": "toolu_1", "name": "read_file", "input": {}}},
    {"type": "content_block_delta", "index": 2, "delta": {"type": "input_json_delta", "partial_json": '{"path":'}},
    {"type": "content_block_delta", "index": 2, "delta": {"type": "input_json_delta", "partial_json": '"a.txt"}'}},
    {"type": "content_block_stop", "index": 2},
    {"type": "message_delta", "delta": {"stop_reason": "tool_use"}, "usage": {"output_tokens": 42}},
    {"type": "message_stop"}]


class Fake(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _out(self, code, obj):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):  # noqa: N802
        SEEN.append(("GET", self.path, dict(self.headers), None))
        if self.headers.get("x-api-key") == KEY:
            return self._out(200, {"data": [{"type": "model", "id": "claude-opus-5-6", "display_name": "Claude Opus 5.6",
                                             "max_input_tokens": 1000000, "max_tokens": 128000},
                                            {"type": "model", "id": "claude-haiku-5-5", "display_name": "Claude Haiku 5.5",
                                             "max_input_tokens": 1000000, "max_tokens": 128000}], "has_more": False})
        self._out(200, {"data": [{"id": "big-model", "context_length": 131072, "top_provider": {"max_completion_tokens": 4096}},
                                 {"id": "plain"}]})

    def do_POST(self):  # noqa: N802
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        SEEN.append(("POST", self.path, dict(self.headers), body))
        if self.path.endswith("/messages"):
            if FLAGS["no_think"] and ("thinking" in body or "output_config" in body):
                return self._out(400, {"type": "error", "error": {"type": "invalid_request_error", "message": "adaptive thinking is not supported on this model"}})
            if not body.get("stream"):
                return self._out(200, {"id": "m", "role": "assistant", "stop_reason": "end_turn", "content": [
                    {"type": "thinking", "thinking": "想"}, {"type": "text", "text": "回答"}], "usage": {**USAGE, "output_tokens": 7}})
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            evs = EVENTS[:3] + [{"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded"}}] if FLAGS["error"] else EVENTS
            for e in evs:
                self.wfile.write(f"event: {e['type']}\ndata: {json.dumps(e, ensure_ascii=False)}\n\n".encode())
            return None
        if FLAGS["rename"] and "max_tokens" in body:
            return self._out(400, {"error": {"message": "Unsupported parameter: 'max_tokens' is not supported with this model. Use 'max_completion_tokens' instead."}})
        self._out(200, {"choices": [{"message": {"role": "assistant", "content": "好"}}],
                        "usage": {"prompt_tokens": 200, "completion_tokens": 5, "prompt_tokens_details": {"cached_tokens": 150}}})


fake = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
threading.Thread(target=fake.serve_forever, daemon=True).start()
FAKE = f"http://127.0.0.1:{fake.server_address[1]}/v1"
x.set_credentials("admin", "pnat-test-pw")
x.set_credentials("amy@cloudinfo.com.tw", "pnat-user-pw", role="user")
srv = ThreadingHTTPServer(("127.0.0.1", 0), x.Handler)
threading.Thread(target=srv.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{srv.server_address[1]}"


class Who:
    def __init__(self, user=None, pw=None):
        self.cookie = ""
        if user:
            self.req("POST", "/api/login", {"username": user, "password": pw})

    def req(self, method, path, body=None, raw=False):
        r = urllib.request.Request(BASE + path, data=None if body is None else json.dumps(body).encode(), method=method,
                                   headers={"Content-Type": "application/json", "Cookie": self.cookie})
        try:
            resp = urllib.request.urlopen(r, timeout=20)
        except urllib.error.HTTPError as e:
            resp = e
        sc = resp.headers.get("Set-Cookie") or ""
        if sc.startswith("xconsole="):
            self.cookie = sc.split(";")[0]
        data = resp.read()
        return resp.status, (data if raw else json.loads(data or b"{}")), resp.headers


a, amy = Who("admin", "pnat-test-pw"), Who("amy@cloudinfo.com.tw", "pnat-user-pw")

# ---- 1. 預設項目
pre = {p["key"]: p for p in a.req("GET", "/api/providers")[1]["presets"]}
c = pre["anthropic"]
check("1. Claude預設項目：原生協定、預設模型與常用模型都帶好", c["protocol"] == "anthropic" and c["default_model"] == "claude-opus-5-6"
      and [m["id"] for m in c["models"]] == ["claude-opus-5-6", "claude-sonnet-5-6", "claude-haiku-5-5"]
      and all(m["label"] and m["out"] == 128000 for m in c["models"]), c)
check("   其他預設項目照舊用OpenAI相容格式", all(p.get("protocol", "openai") == "openai" for k, p in pre.items() if k != "anthropic"))

# ---- 2. 存檔檢查
base = {"name": "原生", "base_url": FAKE, "api_key": KEY, "default_model": "claude-opus-5-6", "protocol": "anthropic"}
for bad, why in (({"protocol": "evil"}, "協定亂填"), ({"models": "x"}, "模型清單不是清單"), ({"models": [{"id": "a b"}]}, "模型名稱有空白"),
                 ({"models": [{"id": "a", "label": "<b>"}]}, "顯示名稱有尖括號"), ({"models": [{"id": "a", "out": -1}]}, "輸出上限是負的"),
                 ({"models": [{"id": "a"}] * 201}, "超過200個")):
    check(f"2. 擋下：{why}", a.req("POST", "/api/providers/save", {**base, **bad})[0] == 400)
check("   一般使用者不能存、不能取模型清單", amy.req("POST", "/api/providers/save", base)[0] == 403 and Who().req("POST", "/api/providers/save", base)[0] == 401)
st, out, _ = a.req("POST", "/api/providers/save", base)
pid = out["provider"]["id"]
check("   存得起來，協定有記住", st == 200 and out["provider"]["protocol"] == "anthropic", out)

# ---- 3. 模型清單
st, out, _ = a.req("POST", f"/api/providers/{pid}/models", {})
m0 = out["models"][1]
check("3. 抓模型清單：帶顯示名稱、上下文與輸出上限", st == 200 and m0["id"] == "claude-opus-5-6" and m0["label"] == "Claude Opus 5.6"
      and m0["ctx"] == 1000000 and m0["out"] == 128000, out)
h = {k.lower(): v for k, v in SEEN[-1][2].items()}
check("   金鑰走標頭、帶協定版本、不進網址", h.get("x-api-key") == KEY and h.get("anthropic-version") == "2023-06-01" and KEY not in SEEN[-1][1])
pick = [{"id": "claude-opus-5-6", "label": "寫程式用", "ctx": 1000000, "out": 2000}]
st, out, _ = a.req("POST", "/api/providers/save", {"id": pid, "name": "原生", "base_url": FAKE, "models": pick})
check("   勾選與自訂名稱存得起來；沒帶協定就沿用", st == 200 and out["provider"]["models"] == pick and out["provider"]["protocol"] == "anthropic", out)
st, out, _ = a.req("POST", "/api/providers/save", {"id": pid, "name": "原生", "base_url": FAKE, "default_model": "claude-opus-5-6"})
check("   沒帶模型清單就沿用原本勾的", out["provider"]["models"] == pick, out)
st, out, _ = a.req("POST", f"/api/providers/{pid}/chat", {"messages": [{"role": "user", "content": "嗨"}], "model": "claude-haiku-5-5", "stream": False})
check("   沒勾的模型：不給用，講原因", st == 400 and "沒有勾選" in out["error"], out)

# ---- 4. 原生協定的請求
IMG = "data:image/png;base64,iVBORw0KGgo="
msgs = [{"role": "system", "content": "你是助理"}, {"role": "user", "content": [{"type": "text", "text": "看圖"}, {"type": "image_url", "image_url": {"url": IMG}}]}]
st, raw, hh = a.req("POST", f"/api/providers/{pid}/chat", {"messages": msgs, "stream": True, "temperature": 0.3, "max_tokens": 9000, "think_level": "high"}, raw=True)
sent = SEEN[-1][3]
check("4. 走/messages，系統提示詞拉到外層", SEEN[-1][1] == "/v1/messages" and sent["system"][0]["text"] == "你是助理" and [m["role"] for m in sent["messages"]] == ["user"], sent)
check("   圖片換成對方的格式", sent["messages"][0]["content"][1]["source"] == {"type": "base64", "media_type": "image/png", "data": "iVBORw0KGgo="}, sent)
check("   不送對方不收的取樣設定與stream_options", not {"temperature", "top_p", "stream_options", "seed"} & set(sent))
check("   輸出上限夾在設定的上限內", sent["max_tokens"] == 2000, sent["max_tokens"])
check("   思考強度用對方現在的寫法", sent["thinking"]["type"] == "adaptive" and sent["output_config"] == {"effort": "high"}, sent)
check("   標了快取位置，重複的前文不必重新計費", sent["system"][-1].get("cache_control") and sent["messages"][-1]["content"][-1].get("cache_control"))
check("   金鑰不在請求內文", KEY not in json.dumps(sent))

# ---- 5. 串流換成跟其他服務一樣的格式
msg = x.sse_assemble(raw.splitlines(keepends=True))
check("5. 串流：內容、思考、工具呼叫都接得起來", msg["content"] == "你好" and msg.get("reasoning_content") == "先想一下"
      and msg["tool_calls"][0]["id"] == "toolu_1" and json.loads(msg["tool_calls"][0]["function"]["arguments"]) == {"path": "a.txt"}, msg)
check("   結束原因與用量（含快取）", msg["finish_reason"] == "tool_calls" and msg["usage"]["prompt_tokens"] == 400
      and msg["usage"]["prompt_tokens_details"]["cached_tokens"] == 300 and msg["usage"]["completion_tokens"] == 42, msg)
check("   結尾有 [DONE]", raw.rstrip().endswith(b"data: [DONE]") and hh.get("Content-Type", "").startswith("text/event-stream"))
FLAGS["error"] = True
st, raw, _ = a.req("POST", f"/api/providers/{pid}/chat", {"messages": msgs, "stream": True}, raw=True)
FLAGS["error"] = False
check("   對方中途出錯：畫面收得到原因", b'"error"' in raw and b"Overloaded" in raw, raw[-200:])
st, out, _ = a.req("POST", f"/api/providers/{pid}/chat", {"messages": msgs, "stream": False})
check("   不串流也換好格式", out["choices"][0]["message"]["content"] == "回答" and out["choices"][0]["finish_reason"] == "stop"
      and out["usage"]["completion_tokens"] == 7, out)
FLAGS["no_think"] = True
st, raw, hh = a.req("POST", f"/api/providers/{pid}/chat", {"messages": msgs, "stream": True, "think_level": "low"}, raw=True)
FLAGS["no_think"] = False
check("   這個模型不收思考強度：拿掉重送，並告訴畫面", st == 200 and hh.get("X-Think-Ignored") == "1" and "thinking" not in SEEN[-1][3] and "output_config" not in SEEN[-1][3])

code, out, lines, close = x.agent_chat_open({"kind": "provider", "id": pid}, {"messages": [{"role": "user", "content": "嗨"}], "stream": True, "max_tokens": 500})
msg = x.sse_assemble(lines)
close()
check("   Agent走同一條路，長度放寬到這個模型的上限", code == 200 and msg["tool_calls"][0]["function"]["name"] == "read_file" and SEEN[-1][3]["max_tokens"] == 2000, SEEN[-1][3])
check("   Agent用沒勾的模型：擋下並講原因", x.agent_chat_open({"kind": "provider", "id": pid, "model": "other"}, {"messages": []})[0] == 400)

# ---- 6. 帶工具的對話紀錄
conv = [{"role": "user", "content": "讀檔"},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "call:1", "type": "function", "function": {"name": "read_file", "arguments": "{\"path\":\"a\"}"}},
                                                            {"id": "call:2", "type": "function", "function": {"name": "read_file", "arguments": "壞掉"}}]},
        {"role": "tool", "tool_call_id": "call:1", "content": "甲"}, {"role": "tool", "tool_call_id": "call:2", "content": "乙"},
        {"role": "assistant", "content": "寫到一半"}]
r = P.to_native({"model": "m", "messages": conv, "stream": True, "tools": [{"type": "function", "function": {
    "name": "read_file", "description": "讀", "parameters": {"type": "object", "properties": {}}}}]}, None, 64000)
check("6. 工具呼叫與結果換成對方的格式，結果放在同一則", [m["role"] for m in r["messages"]] == ["user", "assistant", "user", "assistant", "user"]
      and [b["type"] for b in r["messages"][2]["content"]] == ["tool_result", "tool_result"], r["messages"])
ids = [b["id"] for b in r["messages"][1]["content"]]
check("   編號只留對方收的字元，前後對得上", ids == [b["tool_use_id"] for b in r["messages"][2]["content"]] and ":" not in "".join(ids), ids)
check("   壞掉的參數不會整包送不出去", r["messages"][1]["content"][1]["input"] == {})
check("   工具定義換好格式", r["tools"][0]["name"] == "read_file" and r["tools"][0]["input_schema"]["type"] == "object")
check("   沒指定長度就用這個模型的上限", r["max_tokens"] == 64000)

# ---- 7. OpenAI相容：上限、改名、快取
st, out, _ = a.req("POST", "/api/providers/save", {"name": "相容", "base_url": FAKE, "default_model": "big-model"})
oid = out["provider"]["id"]
st, out, _ = a.req("POST", f"/api/providers/{oid}/models", {})
check("7. 相容格式：對方有給的上限照樣讀得到", out["models"][0]["out"] == 4096 and out["models"][0]["ctx"] == 131072 and out["models"][1]["out"] is None, out)
a.req("POST", "/api/providers/save", {"id": oid, "name": "相容", "base_url": FAKE, "models": [{"id": "big-model", "out": 4096}]})
st, out, _ = a.req("POST", f"/api/providers/{oid}/chat", {"messages": [{"role": "user", "content": "嗨"}], "stream": False, "max_tokens": 30000})
check("   超過上限的長度先夾住", SEEN[-1][3]["max_tokens"] == 4096, SEEN[-1][3])
FLAGS["rename"] = True
st, out, _ = a.req("POST", f"/api/providers/{oid}/chat", {"messages": [{"role": "user", "content": "嗨"}], "stream": False, "max_tokens": 100})
FLAGS["rename"] = False
check("   對方改用新的長度欄位：換過去重送", st == 200 and SEEN[-1][3].get("max_completion_tokens") == 100 and "max_tokens" not in SEEN[-1][3], SEEN[-1][3])

# ---- 8. 用量與快取命中率
it = {p["id"]: p for p in a.req("GET", "/api/providers")[1]["items"]}
u = it[pid]["usage"]
check("8. 用量：次數、讀入、快取、輸出", u["requests"] >= 4 and u["input"] >= 800 and 0 < u["cached"] < u["input"] and u["output"] > 0, u)
check("   相容格式的快取也算", it[oid]["usage"]["cached"] == 300 and it[oid]["usage"]["input"] == 400, it[oid]["usage"])
rows = amy.req("GET", "/api/providers")[1]
check("   一般使用者看不到用量", all("usage" not in p for p in rows["items"]), rows["items"][:1])
check("   任何回應都沒有金鑰", KEY not in json.dumps([rows, it]))
a.req("POST", f"/api/providers/{pid}/delete", {})
check("   刪掉服務時用量一起刪", x.STORE.provider_usage().get(pid) is None)
srv.shutdown()
fake.shutdown()
print("\n全部通過" if OK else "\n有項目失敗")
sys.exit(0 if OK else 1)
