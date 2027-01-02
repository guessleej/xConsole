"""Magnitude 與 MLX：支援判斷、固定版本、閘口（金鑰、路徑白名單、模型鎖定、網址圖片）、上下文階梯、MLX 模型下載，
以及用假的引擎（test/fixtures/magnitude_fake、mlx_fake）走一遍「安裝 → 放進新欄位 → 問一句 → 換上下文 → 起不來自動還原 → 換引擎 → 移除」。
閘口是真的另一個行程；引擎只有程式是假的。不用 systemd，三個作業系統都能跑。

跑法：python3 test_gate_engines.py
"""
import hashlib
import json
import os
import signal
import socket
import struct
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
FIX = os.path.join(ROOT, "test", "fixtures")
TMP = tempfile.mkdtemp()
os.environ["XCONSOLE_SUPERVISOR"] = "1"
os.environ["HF_TOKEN"] = "hf_must_not_reach_the_engine"
os.environ.setdefault("HOME", TMP)
sys.argv += ["--home", TMP]
sys.path.insert(0, HERE)

# ---- 假的 Hugging Face
REV, NEW = "a" * 40, "b" * 40
WEIGHTS = b"w" * 300000
CONFIG = {"model_type": "granite", "num_hidden_layers": 4, "num_attention_heads": 8, "num_key_value_heads": 2, "hidden_size": 512,
          "max_position_embeddings": 65536, "quantization": {"bits": 4}}
REPOS = {
    "good/Model-4bit": {"config.json": json.dumps(CONFIG).encode(), "model.safetensors": WEIGHTS, "tokenizer.json": b"{}", "chat_template.jinja": b"x",
                        "evil.py": b"import os", "sub/extra.json": b"{}", "README.md": b"#"},
    "good/Code-4bit": {"config.json": json.dumps({**CONFIG, "model_file": "evil.py"}).encode(), "model.safetensors": WEIGHTS, "evil.py": b"import os"},
    "good/Odd-4bit": {"config.json": json.dumps({**CONFIG, "model_type": "not_yet"}).encode(), "model.safetensors": WEIGHTS},
    "good/Gguf": {"m.gguf": b"GGUF"},
    "good/Tampered": {"config.json": json.dumps(CONFIG).encode(), "model.safetensors": WEIGHTS},
}
ASKED = []


class HF(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):  # noqa: N802
        path = self.path.split("?")[0]
        ASKED.append(path)
        for repo, files in REPOS.items():
            if path == f"/api/models/{repo}":
                return self._send(json.dumps({"sha": REV, "cardData": {"license": "apache-2.0"}}).encode())
            if path == f"/api/models/{repo}/tree/{REV}":
                sha = {f: hashlib.sha256(b"other" if repo == "good/Tampered" else d).hexdigest() for f, d in files.items()}
                return self._send(json.dumps([{"type": "file", "path": f, "size": len(d), **({"lfs": {"oid": sha[f], "size": len(d)}} if f.endswith(".safetensors") else {})}
                                              for f, d in files.items()]).encode())
            head = f"/{repo}/resolve/{REV}/"
            if path.startswith(head) and path[len(head):] in files:
                return self._send(files[path[len(head):]])
        self.send_error(404)
        return None

    def _send(self, data):
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


hf = ThreadingHTTPServer(("127.0.0.1", 0), HF)
threading.Thread(target=hf.serve_forever, daemon=True).start()
os.environ["XCONSOLE_HF_BASE"] = f"http://127.0.0.1:{hf.server_address[1]}"
import xconsole_agent as A  # noqa: E402

# 同一台CI機器上幾個工作同時跑這支測試：各用自己的一段埠，避開系統給臨時連線用的範圍（Linux從32768起）
def usable(port):
    with socket.socket() as s:
        try:
            s.bind(("127.0.0.1", port))
            return True
        except OSError:                          # 有人在用，或Windows保留了這一段
            return False


_base = next(b for b in range(20000 + os.getpid() % 250 * 40, 32000, 40) if usable(b) and usable(b + 39))
A.MODEL_PORTS = (_base, _base + 40)
FAILS = []
GB = 1 << 30


def case(name, got, want=True):
    ok = got == want
    print(f"[{'通過' if ok else '失敗'}] {name}" + ("" if ok else f"（得到 {got!r}，預期 {want!r}）"), flush=True)
    if not ok:
        FAILS.append(name)


# ---- 看到「完成」就能接著裝下一個：結果寫好的那一刻不能還算在安裝中，也不能被看成中斷
_save, job = A.save_json, os.path.join(tempfile.mkdtemp(), "job.json")
A.save_json(job, {"state": "running"})
A._BUILD.update(thread_alive=True, kind="mlx")
wrote = threading.Event()


def slow_save(path, obj):
    _save(path, obj)
    wrote.set()
    time.sleep(0.3)


A.save_json = slow_save
t = threading.Thread(target=A._job_end, args=(job, {"state": "done"}))
t.start()
wrote.wait(5)
with A._BUILD_LOCK:                              # 開始安裝要先拿到這把鎖
    case("結果寫好時已經不算在安裝中", (A.load_json(job, {})["state"], A._BUILD["thread_alive"]), ("done", False))
t.join()
A.save_json = _save
A.save_json(job, {"state": "running"})
case("代理重啟過才算中斷", A._job_read(job, "mlx"), ({"state": "running"}, False))
with A._BUILD_LOCK:
    got = []
    t = threading.Thread(target=lambda: got.append(A._job_read(job, "mlx")))
    t.start()
    time.sleep(0.2)
    A._BUILD["thread_alive"] = True
t.join()
case("正要開始的那一刻不會被看成中斷", got, [({"state": "running"}, True)])
A._BUILD["thread_alive"] = False

# ---- 這台能不能用
def sup(kind, plat, mac=(), libc=(2, 39)):
    return A.gate_support(kind, plat, mac, libc)


case("蘋果晶片的Mac可以用MLX", sup("mlx", "darwin-aarch64", (14, 0))["ok"])
case("Intel的Mac不能用MLX，說原因也給能走的路", ("蘋果晶片" in sup("mlx", "darwin-x86_64", (15, 0))["reason"], "llama.cpp" in sup("mlx", "darwin-x86_64", (15, 0))["alternative"]), (True, True))
case("Windows、Linux不能用MLX", (sup("mlx", "windows-x86_64")["ok"], sup("mlx", "linux-aarch64")["ok"]), (False, False))
case("macOS 13講要更新到哪一版", "macOS 14" in sup("mlx", "darwin-aarch64", (13, 6))["reason"])
case("Magnitude六個平台都能用", [sup("magnitude", p, (15, 1))["ok"] for p in A.MAG_PLATS], [True] * 6)
case("Magnitude在macOS 14講要更新", "macOS 15" in sup("magnitude", "darwin-aarch64", (14, 7))["reason"])
case("Magnitude在太舊的Linux講Ubuntu版本", "22.04" in sup("magnitude", "linux-x86_64", libc=(2, 31))["reason"])

# ---- 固定版本
PINS = {k: A.bundled_pins()["strata"]["more"][k] for k in A.GATE_KINDS}
case("隨附的固定版本格式正確", [A.check_gate_pin(k, PINS[k]) for k in A.GATE_KINDS], [True, True])
case("Magnitude每個平台都有檔", set(PINS["magnitude"]["assets"]), set(A.MAG_PLATS))
with open(os.path.join(ROOT, "requirements-mlx.txt"), encoding="utf-8") as fh:
    reqs = [x.strip() for x in fh if "==" in x]
case("requirements-mlx.txt跟固定版本一致（CI拿它跑pip-audit）", reqs, [f"{n}=={v}" for n, (v, _) in PINS["mlx"]["wheels"].items()])
case("改過雜湊長度就不收", A.check_gate_pin("mlx", {**PINS["mlx"], "wheels": {"mlx-lm": ["0.1.0", ["ab"]]}}), False)
case("套件名稱不能夾帶參數", A.check_gate_pin("mlx", {**PINS["mlx"], "wheels": {"mlx-lm": ["0.1.0", ["0" * 64]], "x --index-url=http://evil": ["1", ["0" * 64]]}}), False)
case("Magnitude只認官方的版本名稱", A.check_gate_pin("magnitude", {**PINS["magnitude"], "tag": "../evil"}), False)
case("官方網址的版本名稱有編碼", A.magnitude_url(PINS["magnitude"], "x.tar.gz").startswith("https://github.com/magnitudedev/magnitude/releases/download/%40magnitudedev%2Fcli%40"))
case("對口型與Basalt的uv沒有被改到", set(A.LIP_UV) & set(A.UV_MORE), set())

# ---- 上下文階梯、模型判斷、記憶體
case("上下文取不超過的那一階", [A.magnitude_ctx(262144, x) for x in (5000, 12000, 32768, 40000, 999999)], [4096, 8192, 32768, 32768, 262144])
case("短上下文的模型用它自己的上限", A.magnitude_ctx(2048, 32768), 2048)
case("沒支援的架構說明原因與替代", (A.magnitude_model_check({"arch": "phi3"})["ok"], "llama.cpp" in A.magnitude_model_check({"arch": "phi3"})["reason"]), (False, True))
case("共用權重的Llama先擋下來，不讓人等到載入才失敗；別的架構共用權重沒關係",
     (A.magnitude_model_check({"arch": "llama", "tied": True})["ok"], A.magnitude_model_check({"arch": "llama", "tied": False})["ok"], A.magnitude_model_check({"arch": "lfm3", "tied": True})["ok"]), (False, True, True))
case("嵌入模型不會對話，不列給Magnitude", (A.magnitude_model_check({"arch": "lfm3", "embedding": True})["ok"], A.magnitude_model_check({"arch": "lfm3"})["ok"]), (False, True))
mix = A.mlx_profile({**CONFIG, "num_hidden_layers": 4, "layer_types": ["mamba", "attention", "sliding_attention", "attention"], "sliding_window": 1024})
case("KV只算注意力層，滑動視窗分開算", (mix["kv_full_bpt"], mix["kv_swa_bpt"], mix["swa_window"]), (2 * 512, 512, 1024))
case("多模態的設定讀裡面那一層", A.mlx_profile({"model_type": "gemma4", "text_config": CONFIG})["kv_full_bpt"], 4 * 512)
case("config.json亂寫也不會壞", A.mlx_profile({"num_hidden_layers": "x", "layer_types": 3 and None})["ctx_train"], 32768)
case("清單第一顆不是中國來源、能商用", (A.MLX_MODELS[0][4], A.MLX_MODELS[0][5]), ("美國・IBM", "Apache-2.0"))
case("每顆都標國家・廠商與鎖定的版本", all("・" in r[4] and len(r[1]) == 40 for r in A.MLX_MODELS))
case("中國來源排在最後", [r[4].startswith("中國") for r in A.MLX_MODELS], sorted(r[4].startswith("中國") for r in A.MLX_MODELS))
case("閘口帶起來的引擎算進記憶體用量，別人的不算", A.tree_rss_kb(10, [[10, 1, 10, 5], [11, 10, 11, 100], [12, 11, 11, 1000], [20, 1, 20, 9999]]), 1105)

# ---- 請求內容
RAW = {"alias": "m", "reasoning": "off", "max_tokens": 777}
body = A.gate_body("mlx", "/v1/chat/completions", RAW, "default_model", {"model": "evil/repo", "adapters": "/etc", "draft_model": "evil/x", "messages": [{"role": "user", "content": "hi"}]})
case("模型名稱、外掛與草稿模型都由閘口決定", (body["model"], "adapters" in body, "draft_model" in body), ("default_model", False, False))
case("沒指定就照欄位的思考與輸出上限", (body["chat_template_kwargs"], body["max_tokens"]), ({"enable_thinking": False}, 777))
case("使用者自己指定的不改", "chat_template_kwargs" in A.gate_body("magnitude", "/v1/chat/completions", RAW, "x", {"messages": [], "reasoning_effort": "high", "max_tokens": 5}), False)


def refused(kind, b, path="/v1/chat/completions"):
    try:
        A.gate_body(kind, path, {}, "x", b)
        return None
    except A.GateRefuse as ex:
        return ex.code


def img(url):
    return {"messages": [{"role": "user", "content": [{"type": "text", "text": "看"}, {"type": "image_url", "image_url": {"url": url}}]}]}


case("網址圖片一律不收（引擎會自己去抓）", [refused(k, img("http://169.254.169.254/x")) for k in A.GATE_KINDS], [400, 400])
case("file://與本機路徑也不收", [refused("magnitude", img(u)) for u in ("file:///etc/passwd", "/etc/passwd", "HTTP://x")], [400] * 3)
case("直接附在請求裡的圖：Magnitude收、MLX說要用llama.cpp", [refused(k, img("data:image/png;base64,AA")) for k in A.GATE_KINDS], [None, 400])
case("Responses與Anthropic格式的網址圖片也擋", [
    refused("magnitude", {"input": [{"role": "user", "content": [{"type": "input_image", "image_url": "https://x/y"}]}]}, "/v1/responses"),
    refused("magnitude", {"messages": [{"role": "user", "content": [{"type": "tool_result", "content": [{"type": "image", "source": {"type": "url", "url": "https://x"}}]}]}]}, "/v1/messages"),
    refused("magnitude", {"messages": [{"role": "user", "content": [{"type": "image", "source": {"type": "base64", "data": "AA"}}]}]}, "/v1/messages")], [400, 400, None])
IN = "http://127.0.0.1/x"


def tool_result(*blocks):
    return [{"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t", "content": list(blocks)}]}]


NESTED = {
    "Responses工具輸出裡的圖": ("input", [{"type": "function_call_output", "call_id": "c", "output": [{"type": "input_image", "image_url": IN}]}]),
    "Responses工具輸出裡的檔案": ("input", [{"type": "function_call_output", "call_id": "c", "output": [{"type": "input_file", "file_url": IN}]}]),
    "Responses自訂工具的輸出": ("input", [{"type": "custom_tool_call_output", "call_id": "c", "output": [{"type": "input_image", "image_url": IN}]}]),
    "Responses操作電腦的截圖": ("input", [{"type": "computer_call_output", "call_id": "c", "output": {"type": "computer_screenshot", "image_url": IN}}]),
    "Responses直接放在最外層": ("input", [{"type": "input_image", "image_url": IN}]),
    "Responses的input_file": ("input", [{"role": "user", "content": [{"type": "input_file", "file_url": IN}]}]),
    "把網址寫在file_data": ("input", [{"role": "user", "content": [{"type": "input_file", "file_data": IN}]}]),
    "OpenAI工具訊息裡的圖": ("messages", [{"role": "tool", "tool_call_id": "c", "content": [{"type": "image_url", "image_url": {"url": IN}}]}]),
    "OpenAI的file": ("messages", [{"role": "user", "content": [{"type": "file", "file": {"file_data": IN}}]}]),
    "OpenAI的聲音": ("messages", [{"role": "user", "content": [{"type": "input_audio", "input_audio": {"data": IN}}]}]),
    "OpenAI的影片": ("messages", [{"role": "user", "content": [{"type": "video_url", "video_url": {"url": IN}}]}]),
    "Anthropic工具結果裡的圖": ("messages", tool_result({"type": "image", "source": {"type": "url", "url": IN}})),
    "Anthropic工具結果裡的文件": ("messages", tool_result({"type": "document", "source": {"type": "url", "url": IN}})),
    "Anthropic文件裡再包一張圖": ("messages", [{"role": "user", "content": [
        {"type": "document", "source": {"type": "content", "content": [{"type": "image", "source": {"type": "url", "url": IN}}]}}]}]),
    "Anthropic文件在工具結果裡再包一張圖": ("messages", tool_result(
        {"type": "document", "source": {"type": "content", "content": [{"type": "image", "source": {"type": "url", "url": IN}}]}})),
    "Anthropic的系統提示": ("system", [{"type": "image", "source": {"type": "url", "url": IN}}]),
    "Responses提示範本的變數": ("prompt", {"id": "p", "variables": {"圖": {"type": "input_image", "image_url": IN}}}),
    "沒見過的外層欄位": ("messages", [{"role": "user", "content": [{"type": "later", "parts": {"deep": [{"type": "image_url", "image_url": IN}]}}]}]),
}
for name, (key, talk) in NESTED.items():
    case(f"網址藏在{name}也擋", refused("magnitude", {key: talk}), 400)
OWN = [{"type": "function_call_output", "output": [{"type": "input_image", "image_url": "data:image/png;base64,AA"}]},
       {"type": "function_call_output", "output": f"查到 {IN}"}, {"role": "user", "content": [{"type": "input_file", "filename": "a.pdf", "file_data": "data:application/pdf;base64,AA"}]}]
case("同樣的位置放圖片本身或純文字照收", refused("magnitude", {"input": OWN}, "/v1/responses"), None)
case("文字裡提到網址、工具的引數與引用出處不算圖片", [refused("magnitude", {"messages": m}) for m in (
    [{"role": "user", "content": [{"type": "text", "text": IN}, {"type": "document", "source": {"type": "text", "media_type": "text/plain", "data": IN}}]}],
    [{"role": "assistant", "content": [{"type": "tool_use", "id": "t", "name": "看圖", "input": {"type": "image", "image_url": IN}}]}],
    [{"role": "assistant", "tool_calls": [{"type": "function", "function": {"name": "f", "arguments": {"image_url": IN}}}]}],
    [{"role": "assistant", "content": [{"type": "text", "text": "a", "citations": [{"type": "web_search_result_location", "url": IN}]}]}],
    tool_result({"type": "search_result", "source": IN, "title": "a", "content": [{"type": "text", "text": "b"}]}))], [None] * 5)
case("MLX只收文字：藏在工具結果裡的圖與檔案也說不收", [refused("mlx", {"messages": m}) for m in (
    tool_result({"type": "image", "source": {"type": "base64", "data": "AA"}}),
    [{"role": "user", "content": [{"type": "file", "file": {"file_data": "data:application/pdf;base64,AA"}}]}],
    [{"role": "user", "content": "hi"}])], [400, 400, None])
deep = [{"type": "image_url", "image_url": IN}]
for _ in range(5000):
    deep = [{"content": deep}]
case("包很多層也照樣找得到，不會當掉", refused("magnitude", {"messages": deep}), 400)
case("叫引擎連到別的工具服務（MCP）也擋", [refused("magnitude", x) for x in (
    {"messages": [], "mcp_servers": [{"type": "url", "url": IN}]}, {"input": "a", "tools": [{"type": "mcp", "server_url": IN}]},
    {"input": "a", "tools": [{"type": "function", "name": "f", "parameters": {"properties": {"image_url": {"type": "string"}, "server_url": {"type": "string"}}}}]})],
    [400, 400, None])
case("Magnitude說太長的那句也翻成人話", "18,010個字詞（token），超過上下文長度8,192" in A.Gate.error_text({"error": {"message": "prompt is too long: 18010 tokens leave no generation capacity in a 8192-token context"}}))
case("請求不是物件", refused("mlx", []), 400)
case("金鑰不出現在引擎的環境裡，也不帶使用者的權杖", [k for k in A.magnitude_env(os.path.join(TMP, "a", "b", "c")) if k in ("HF_TOKEN", "PYTHONPATH")], [])

# ---- 假引擎與完整流程
RUNNER = os.path.join(TMP, "runner.py")
PATCH = '''
def patch(A):
    A.magnitude_cmd = lambda d: [sys.executable, "-u", os.path.join(d, "bin", "magnitude.py")]
    A.mlx_cmd = lambda d: [sys.executable, "-u", os.path.join(d, "py.py")]
'''
with open(RUNNER, "w", encoding="utf-8") as fh:
    fh.write(f"import os, sys\nsys.path.insert(0, {HERE!r})\nimport xconsole_agent as A\n{PATCH}\npatch(A)\nA.run_gate(sys.argv[2])\n")
exec(PATCH)
patch(A)  # noqa: F821
_launch = A.gate_launch
A.gate_launch = lambda cfg: ([_launch(cfg)[0][0], "-u", RUNNER, *_launch(cfg)[0][3:]], *_launch(cfg)[1:])
os.environ["XCONSOLE_MAGNITUDE_SRC"], os.environ["XCONSOLE_MLX_SRC"] = (os.path.join(FIX, x) for x in ("magnitude_fake", "mlx_fake"))
A.gate_support = lambda *a: {"ok": True, "reason": "", "alternative": ""}
A._lip_plat = lambda: "linux-x86_64"
A.engine_pins = lambda: (None, None)
A.disk_free = lambda p: (10000.0, 20000.0)
RAM = {"total_gib": 64.0, "used_gib": 8.0, "free_gib": 56.0}
A.ram_pool = lambda: dict(RAM)
A.has_nvidia = lambda: False
A.hardware = lambda *a, **k: {"gpu": {}}
store = os.path.join(TMP, "models", "gguf")


def gguf(name, arch):
    def text(v):
        return struct.pack("<Q", len(v)) + v.encode()
    kv = [("general.architecture", 8, text(arch)), ("general.name", 8, text(name))] + [
        (f"{arch}.{k}", 4, struct.pack("<I", v)) for k, v in (("block_count", 2), ("context_length", 65536), ("embedding_length", 256),
                                                              ("attention.head_count", 4), ("attention.head_count_kv", 2))]
    d = os.path.join(store, name)
    os.makedirs(d)
    with open(os.path.join(d, name + "-Q4_K_M.gguf"), "wb") as fh:
        fh.write(b"GGUF" + struct.pack("<IQQ", 3, 0, len(kv)) + b"".join(text(k) + struct.pack("<I", t) + v for k, t, v in kv) + b"\0" * 4096)
    return f"{name}/{name}-Q4_K_M"


GOOD, REFUSED, ODD = gguf("Good", "lfm3"), gguf("Refused", "llama"), gguf("Odd", "phi3")
reg = A.registry()
reg["machine"].update(memory_model="unified_single", gguf_root=store)
reg["slots"] = [{"id": "s1", "role": "主模型"}, {"id": "s2", "role": "備用"}]
A.save_json(A.REGISTRY, reg)


def wait_install(kind, limit=60):
    end = time.time() + limit
    while time.time() < end and A.install_state(kind).get("state") == "running":
        time.sleep(0.2)
    return A.install_state(kind)


def slot(sid="s1"):
    return A._slot(sid) or {}


def call(path, b=None, key=None, sid="s1", headers=None, raw=None, method=None):
    """直接打欄位的埠：(狀態碼, 內容文字)。"""
    cfg = A.load_json(slot(sid)["config"], {})
    data = raw if raw is not None else json.dumps(b).encode() if b is not None else None
    h = {"Content-Type": "application/json", **({"Authorization": f"Bearer {A.llama_key(cfg) if key is None else key}"} if key != "" else {}), **(headers or {})}
    try:
        with A.LOCAL.open(urllib.request.Request(f"http://127.0.0.1:{cfg['port']}{path}", data=data, headers=h, method=method), timeout=20) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as ex:
        return ex.code, ex.read().decode()


def seen(b, path="/v1/chat/completions", sid="s1"):
    """假引擎把收到的東西原樣放在回答裡。"""
    return json.loads(json.loads(call(path, b, sid=sid)[1])["choices"][0]["message"]["content"])


HI = {"messages": [{"role": "user", "content": "hi"}]}
for k in A.GATE_KINDS:
    case(f"{k} 還沒安裝就換模型會說先安裝", "安裝" in A.set_gate_model("s1", k, GOOD)[1]["error"])
    case(f"{k} 開始安裝", A.start_gate_install(k)[0], 200)
    case(f"{k} 同時再按一次會說正在安裝", A.start_gate_install(k)[0], 409)
    st = wait_install(k)
    case(f"{k} 裝好", (st["state"], (A.gate_installed(k) or {}).get("tag")), ("done", PINS[k]["tag"].rsplit("@", 1)[-1].lstrip("v")))
case("裝好後狀態頁有版本、不必更新", [(A.gate_status(k)[1]["installed"]["tag"] == A.gate_status(k)[1]["latest"], A.gate_status(k)[1]["update"]) for k in A.GATE_KINDS], [(True, False)] * 2)
case("沒有在安裝時按取消", A.cancel_engine_install("mlx")[0], 409)
bad = tempfile.mkdtemp()
A.shutil.copytree(os.environ["XCONSOLE_MAGNITUDE_SRC"], bad, dirs_exist_ok=True)
with open(os.path.join(bad, "broken"), "w"):
    pass
keep, os.environ["XCONSOLE_MAGNITUDE_SRC"] = os.environ["XCONSOLE_MAGNITUDE_SRC"], bad
A.start_gate_install("magnitude")
st = wait_install("magnitude")
case("引擎自己的檢查沒過就不算裝好，原因留著", (st["state"], "bad install" in st["error"], A.gate_installed("magnitude")), ("failed", True, None))
os.environ["XCONSOLE_MAGNITUDE_SRC"] = keep
A.start_gate_install("magnitude")
case("再裝一次就好了", wait_install("magnitude")["state"], "done")

lib = {m["id"]: m for m in A.library()["gguf"]}
case("模型庫標出哪些能交給Magnitude", {i: lib[i]["magnitude"]["ok"] for i in (GOOD, REFUSED, ODD)}, {GOOD: True, REFUSED: True, ODD: False})
case("沒支援的架構不給啟動，說原因", (A.set_gate_model("s1", "magnitude", ODD)[0], "phi3" in A.set_gate_model("s1", "magnitude", ODD)[1]["error"]), (400, True))
case("清單外的模型不給啟動", A.set_gate_model("s1", "magnitude", "../../etc/passwd")[0], 400)
case("上下文要是正整數", [A.set_gate_model("s1", "magnitude", GOOD, x)[0] for x in ("8192", -1, True)], [400] * 3)

box = []
t = threading.Thread(target=lambda: box.append(A.set_gate_model("s1", "magnitude", GOOD, 12000)))
t.start()
msgs = set()
while t.is_alive():
    p = A.slot_progress("s1")[1]
    msgs.add((p.get("message"), p.get("pct"), p["state"]))
    time.sleep(0.2)
code, out = box[0]
case("Magnitude放進空欄位並啟動，上下文取得到的那一階", (code, out.get("engine"), out.get("ctx")), (200, "magnitude", 8192))
if code != 200:
    print(out)
case("載入中說得出在做什麼、幾成", any("編譯" in (m or "") and p == 40.0 for m, p, _ in msgs))
case("載入中不會提早說好了", any(s == "ready" and p != 100.0 for _, p, s in msgs), False)
case("欄位記成Magnitude", (slot()["kind"], slot()["unit"], A.unit_state(slot()["unit"])), ("magnitude", "xc-s1-magnitude.service", "active"))
cfg = A.load_json(slot()["config"], {})
case("對區網開放時自動配金鑰，只回一次、不寫進設定檔", (out["api_key"].startswith("xc-"), A.llama_key(cfg) == out["api_key"], out["api_key"] in json.dumps(cfg)), (True, True, False))
case("沿用原本的檔，沒有複製", (cfg["model"], [f for f in os.listdir(os.path.join(TMP, "models", "magnitude")) if f.endswith(".gguf")]), (lib[GOOD]["path"], []))
got = seen({**HI, "model": "someone/else"})
case("模型名稱改成這一顆、上下文固定、連不出去", (got["body"]["model"], got["ctx"], got["proxy"]), ("local:Good-Q4_K_M.gguf", 8192, "http://127.0.0.1:9"))
case("回應裡的模型名稱是欄位的名稱", json.loads(call("/v1/chat/completions", HI)[1])["model"], out["api_model_name"])
case("沒帶金鑰、帶錯金鑰都打不進去", (call("/v1/chat/completions", HI, key="")[0], call("/v1/chat/completions", HI, key="xc-wrong")[0], call("/v1/models", key="")[0]), (401, 401, 401))
case("大的請求沒帶金鑰：每次都收得到原因，不是連線中斷", {call("/v1/chat/completions", raw=b"x" * (n << 20), key="")[0] for n in (1, 2, 8, 24) for _ in range(3)}, {401})
case("x-api-key也收（Anthropic的用戶端）", call("/v1/messages", HI, key="", headers={"x-api-key": A.llama_key(cfg)})[0], 200)
case("Anthropic格式轉到引擎自己的路徑", json.loads(json.loads(call("/v1/messages", HI)[1])["choices"][0]["message"]["content"])["path"], "/anthropic/v1/messages")
case("管理與下載的API不對外", [call(p, {}, method=m)[0] for p, m in (("/api/v1/instances", "POST"), ("/api/v1/local-models", "GET"), ("/v1/chat/completions/../../api/v1/instances", "POST"),
                                                         ("//api/v1/instances", "POST"), ("/v1/embeddings", "POST"))], [404] * 5)
case("不是JSON、少了長度都擋", (call("/v1/chat/completions", raw=b"{oops")[0], call("/v1/chat/completions", raw=b"[" * 200000)[0], call("/v1/chat/completions", HI, headers={"Content-Type": "text/plain"})[0]), (400, 400, 415))
case("模型清單報得出名稱與上下文", json.loads(call("/v1/models")[1])["data"][0]["meta"], {"n_ctx": 8192})
used = A.counters()["slots"]["s1"]["generated"]
text = call("/v1/chat/completions", {**HI, "stream": True})[1]
case("串流一段一段轉、名稱改好、內容不動", ("[DONE]" in text, f'"model": "{out["api_model_name"]}"' in text, "local:" in text, "不要改到內容" in text), (True, True, False, True))
time.sleep(0.5)
case("用量計數算到這一個請求", A.counters()["slots"]["s1"]["generated"] - used, 40)
case("速度從記錄讀出來", (A.harvest_measurements(slot(), A.registry()) or {}).get("decode_max"), 88.5)
info = A.api_info("s1")[1]
case("API頁講三種格式、可以改設定", (info["dialects"], info["editable"], info["online"]), (["openai", "anthropic", "responses"], True, True))
case("使用中的GGUF不能刪", A.delete_model(GOOD)[0], 409)
code, _ = A.api_settings("s1", {"max_context": 65536, "model_name": "my-model", "max_tokens": 2000})
got = seen(HI)
case("API頁改上下文、名稱、輸出上限", (code, got["ctx"], got["body"].get("max_tokens"), json.loads(call("/v1/models")[1])["data"][0]["id"]), (200, 65536, 2000, "my-model"))
case("開放給區網時不能拿掉金鑰", A.api_settings("s1", {"key": "none"})[0], 400)

factor = A.registry()["machine"].get("speed_factor")
for _ in range(2):
    A.record_speed("s1", 88.5, 400)
row = next(m for m in A.library()["gguf"] if m["id"] == GOOD)
case("同一個檔的實測速度跟llama.cpp分開記，也不拿去校正llama.cpp的估算",
     (row["magnitude"]["measured_tok_s"], row["measured_tok_s"], row["load_sec"], row["magnitude"]["load_sec"] is not None, A.registry()["machine"].get("speed_factor") == factor),
     (88.5, None, None, True, True))
case("每種上下文都有試算", [x["ctx"] for x in row["magnitude"]["plans"]["f16"]][:3], [4096, 8192, 16384])

before = json.dumps(slot(), sort_keys=True)
code, out = A.set_gate_model("s1", "magnitude", REFUSED, 8192)
case("引擎不收這顆就換回原本的，說出引擎給的原因", (code, out.get("restored_ok"), "outside the admitted set" in out.get("error", ""), "引擎自己結束了" in out.get("error", "")), (500, True, True, False))
case("  欄位與服務都跟原本一樣", (json.dumps(slot(), sort_keys=True) == before, seen(HI)["body"]["model"]), (True, "local:Good-Q4_K_M.gguf"))
RAM["free_gib"] = 3.0
A.sysctl(slot()["unit"], "stop")
code, out = A.set_gate_model("s1", "magnitude", GOOD, 65536)
case("記憶體不夠時擋下來，不硬載", (code, out.get("admit", {}).get("allow")), (409, False))
RAM["free_gib"] = 56.0

# ---- MLX 模型下載
case("名稱格式不對就不查", A.mlx_repo("http://evil/x")[0], 400)
code, info = A.mlx_repo("good/Model-4bit")
case("查得到大小、授權、能不能跑", (code, info["license"], info["check"]["ok"], info["revision"]), (200, "apache-2.0", True, REV))
case("要執行附帶程式的不支援", ("安全" in A.start_mlx_download("good/Code-4bit")[1]["error"]))
case("這一版還不認得的架構先講", "not_yet" in A.start_mlx_download("good/Odd-4bit")[1]["error"])
case("GGUF的repo指路", "GGUF" in A.mlx_repo("good/Gguf")[1]["error"])
case("找不到的repo", A.mlx_repo("good/Nope")[0], 400)


def fetch(repo):
    code, out = A.start_mlx_download(repo)
    while any(j["state"] in ("queued", "running") for j in A._DL.values()):
        time.sleep(0.1)
    return A._DL[out["id"]] if code == 200 else out


ASKED.clear()
j = fetch("good/Model-4bit")
mid = A.mlx_folder("good/Model-4bit")
mpath = os.path.join(A.mlx_dir(), mid)
case("下載完成，只抓資料檔、不抓程式", (j["state"], sorted(os.listdir(mpath))), ("done", [".xc-model.json", "chat_template.jinja", "config.json", "model.safetensors", "tokenizer.json"]))
case("每個檔都鎖在查到的那一版", all(REV in p or p == "/api/models/good/Model-4bit" for p in ASKED))
case("config.json最後才抓", [p for p in ASKED if "/resolve/" in p][-1].endswith("config.json"))
case("下載過的不重抓", A.start_mlx_download("good/Model-4bit")[0], 400)
j = fetch("good/Tampered")
case("權重內容跟公布的不同就刪掉、不算下載完成", (j["state"], "SHA-256" in j["error"], next(m for m in A.mlx_models() if "tampered" in m["id"])["complete"]), ("failed", True, False))
case("沒下載完的不給啟動", A.set_gate_model("s2", "mlx", A.mlx_folder("good/Tampered"))[0], 400)
case("沒下載完的刪得掉", A.delete_mlx_model(A.mlx_folder("good/Tampered"))[0], 200)
real, A.mirror_base = A.mirror_base, lambda: "http://127.0.0.1:9/mirror"
case("指定版本的檔不走只放最新版的內部鏡像", (len(A.hf_bases()), [n for n, _ in A.hf_bases("main")]), (2, ["Hugging Face官方"]))
A.mirror_base = real
case("刪除的名稱跳不出資料夾", [A.delete_mlx_model(x)[0] for x in ("../gguf", "", ".")], [404] * 3)

code, out = A.set_gate_model("s1", "mlx", mid, 4096)
case("同一格換成MLX", (code, out.get("engine"), out.get("switched_engine"), out.get("api_model_name")), (200, "mlx", True, "my-model"))
if code != 200:
    print(out)
case("  金鑰沿用，舊引擎的服務停了", ("api_key" in out, A.unit_state("xc-s1-magnitude.service")), (False, "inactive"))
got = seen({**HI, "model": "evil/repo", "adapters": "x", "max_tokens": 100000})
o = got["opts"]
case("MLX只聽本機、離線、不拿使用者的權杖", (o[o.index("--host") + 1], got["offline"], got["token"]), ("127.0.0.1", "1", None))
case("  不執行模型附帶的程式", "--trust-remote-code" in o, False)
case("  別的模型名稱載不進來", (got["body"]["model"], "adapters" in got["body"]), ("default_model", False))
case("  輸出不會超過上下文", got["n"], 4096 - 2)
code, text = call("/v1/chat/completions", {"messages": [{"role": "user", "content": "字" * 5000}]})
case("  超過上下文講人話，不是404", (code, "超過上下文長度4,096" in text), (400, True))
case("  沒有的格式回404", call("/v1/messages", HI)[0], 404)
used = A.counters()["slots"]["s1"]["generated"]
call("/v1/chat/completions", {**HI, "max_tokens": 7})
time.sleep(0.5)
case("  用量從引擎那一層算，只算一次", A.counters()["slots"]["s1"]["generated"] - used, 7)
case("MLX的API頁只講OpenAI格式", A.api_info("s1", True)[1]["dialects"], ["openai"])
case("加密入口：MLX沒有Anthropic那一條", A.relay_target("s1", "messages", "POST")[2][0], 404)
case("使用中的MLX模型不能刪", A.delete_mlx_model(mid)[0], 409)
case("模型庫列出MLX模型與誰在用", [(m["id"], m["in_use"]) for m in A.library()["mlx"]], [(mid, "s1")])

snap = A._slot_snapshot(slot())
A.sysctl(slot()["unit"], "stop")
case("多欄套用失敗時換得回MLX", (A._slot_restore("s1", snap), A.unit_state("xc-s1-mlx.service")), (True, "active"))

# 閘口被強制結束時，引擎不能留著
if A.OS != "windows":
    gate = A.SUP._pid(slot()["unit"])
    kids = [int(x) for x in A.sh(["pgrep", "-P", str(gate)])[1].split()]
    with A.SUP.lock:
        A.SUP.st[slot()["unit"]]["want"] = False
    os.kill(gate, signal.SIGKILL)
    time.sleep(2)
    case("閘口被強制結束，引擎跟著結束", (len(kids), [k for k in kids if A.pid_alive(k, None)]), (1, []))

# 只給這台用、沒有金鑰
code, out = A.set_gate_model("s2", "mlx", mid, 4096, lan=False)
case("只給這台用的不配金鑰", (code, out.get("error"), "api_key" in out, out.get("lan")), (200, None, False, False))
case("  本機打得進去", call("/v1/chat/completions", HI, key="", sid="s2")[0], 200)
case("  別的網域指過來的不收", call("/v1/chat/completions", HI, key="", sid="s2", headers={"Host": "evil.example"})[0], 403)
cfg2 = A.load_json(slot("s2")["config"], {})
with open(os.path.join(TMP, "x-mlx.json"), "w", encoding="utf-8") as fh:
    json.dump({**cfg2, "host": "0.0.0.0", "api_key_file": None, "port": 1}, fh)
p = A.subprocess.run([sys.executable, RUNNER, "--launch-mlx", os.path.join(TMP, "x-mlx.json"), "--home", TMP], capture_output=True, text=True, encoding="utf-8", timeout=60)
case("設定檔被改成對區網開放又沒有金鑰：閘口自己不肯起來", (p.returncode, "一定要有金鑰" in p.stdout), (78, True))
open(os.path.join(mpath, "broken"), "w").close()
code, out = A.api_settings("s2", {"max_context": 8192})
case("結束碼78不會一直重開", (code, "Received 2 parameters" in out["error"]), (500, True))
os.remove(os.path.join(mpath, "broken"))

for sid in ("s1", "s2"):
    if slot(sid).get("unit"):
        A.sysctl(slot(sid)["unit"], "stop")
    case(f"移除欄位{sid}", A.delete_slot(sid)[0], 200)
case("  設定、金鑰與記錄一起刪掉", [f for f in os.listdir(A.ENGINE_DIR) if f.startswith(("s1", "s2"))], [])
code, out = A.delete_mlx_model(mid)
case("沒人用就能刪模型：整個資料夾進資源回收筒", (code, os.path.exists(mpath), mid in [m["id"] for m in A.mlx_models()], [x["id"] for x in A.trash_list()["items"]]), (200, False, False, [out["trash"]]))
case("  還原之後照樣能用", (A.trash_restore(out["trash"])[0], next(m["complete"] for m in A.mlx_models() if m["id"] == mid)), (200, True))
A.trash_days_set({"days": 0})
case("  回收筒關掉時直接刪", (A.delete_mlx_model(mid)[1]["trash"], os.path.exists(mpath)), (None, False))
case("  下載紀錄跟著寫檔案已刪除", next(j.get("gone") for j in A.downloads_list() if j["repo"] == "good/Model-4bit"), "all")

print(f"\n{'全部通過' if not FAILS else '失敗：' + '、'.join(FAILS)}")
A.SUP.stop_all()
sys.exit(1 if FAILS else 0)
