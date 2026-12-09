#!/usr/bin/env python3
"""MCP服務。起兩支假的MCP伺服器（stdio一支、HTTP一支），驗：
- 協定：握手、分頁列工具、呼叫、服務反過來問ping、逾時後同一個行程還能用、行程掛掉後自動重啟、掛太多次就不再重啟
- HTTP：Streamable HTTP（JSON與SSE兩種回應、工作階段過期重新握手）、舊版SSE、initialize被拒時退回SSE、
  HTTPS自簽沒匯入CA就驗不過、不跟轉址、http只准內網、金鑰不准放網址
- 設定：Claude Desktop的mcpServers可直接貼上、servers與不包外層也收；機密只回「（已設定）」、存檔時沿用；資料庫裡找不到明文
- 工具名稱：mcp__服務__工具、只留[A-Za-z0-9_-]、最多64字、撞名時分得開
- 權限：設定只有管理員能用；一般使用者只看得到、只用得到開放給他的服務
- 對話：沒設不詢問就先問、「這次對話不再詢問」以服務為單位、拒絕就不執行、工具面板逐項關掉的不給模型、回傳的圖交給看得懂圖的模型
- Agent：一樣先問、「這個任務不再詢問」只記這個服務，危險指令的硬底線不受影響
- 定時任務：只拿得到設成不詢問的服務
- 稽核：每次呼叫記工具名稱、成敗、耗時，參數不進稽核
跑法：python3 test_mcp.py（隔離 HOME，不連外）
"""
import base64
import json
import os
import queue
import re
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TMP = tempfile.mkdtemp(prefix="xc-mcp-")
os.environ["XCONSOLE_HOME"] = TMP
os.environ["HOME"] = TMP
os.environ["XC_LEAK_CHECK"] = "主控台自己的環境變數"
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(os.path.dirname(HERE), "agent")]
import chats  # noqa: E402
import mcphub as M  # noqa: E402
import schedules as SC  # noqa: E402
import tls  # noqa: E402
import xconsole_server as x  # noqa: E402

OK = True
TOKEN = "fake-stdio-secret-7f3a9c"
BEARER = "http-bearer-secret-91c2e5"
PNG = base64.b64encode(bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010806000000"
    "1f15c4890000000d4944415478da63f8ffff3f0005fe02fea7d6a4c10000000049454e44ae426082")).decode()


def check(name, cond, detail=""):
    global OK
    print(f"[{'通過' if cond else '失敗'}] {name}" + (f"：{detail}" if detail != "" and not cond else ""))
    OK = OK and bool(cond)


def raises(fn, *a, **k):
    try:
        fn(*a, **k)
    except (M.McpError, M.Bad) as exc:
        return exc
    return None


def wait_for(cond, sec=20):
    end = time.time() + sec
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


# ---------------------------------------------------------------- 假的stdio伺服器
FAKE = os.path.join(TMP, "fake_stdio.py")
CALL_LOG = os.path.join(TMP, "calls.log")
with open(FAKE, "w", encoding="utf-8") as fh:
    fh.write(r'''
import json, os, sys, time
PNG = %r
LOG = os.environ.get("FAKE_LOG", "")
sys.stderr.write("fake starting, token=" + os.environ.get("FAKE_TOKEN", "") + "\n"); sys.stderr.flush()
print("這一行不是JSON，有的服務會把啟動訊息印在stdout", flush=True)

def send(m):
    sys.stdout.write(json.dumps(m, ensure_ascii=False) + "\n"); sys.stdout.flush()

def ok(mid, content, err=False):
    send({"jsonrpc": "2.0", "id": mid, "result": {"content": content, **({"isError": True} if err else {})}})

TOOLS1 = [{"name": "echo", "description": "回聲", "inputSchema": {"$schema": "x", "type": "object", "properties": {"text": {"type": "string"}}}},
          {"name": "image", "description": "回一張圖"}]
TOOLS2 = [{"name": "slow", "description": "慢慢回"}, {"name": "crash", "description": "讓行程掛掉"},
          {"name": "fail", "description": "工具回錯誤"}, {"name": "env_ok", "description": "環境變數"},
          {"name": "pid", "description": "行程編號"}]
for line in sys.stdin:
    m = json.loads(line)
    mid, meth = m.get("id"), m.get("method")
    if meth is None or mid is None:
        continue
    if meth == "initialize":
        send({"jsonrpc": "2.0", "id": mid, "result": {"protocolVersion": m["params"]["protocolVersion"],
              "capabilities": {"tools": {"listChanged": True}}, "serverInfo": {"name": "fake-stdio", "version": "1.0"}}})
    elif meth == "tools/list":
        page2 = (m.get("params") or {}).get("cursor") == "p2"
        send({"jsonrpc": "2.0", "id": mid, "result": {"tools": TOOLS2} if page2 else {"tools": TOOLS1, "nextCursor": "p2"}})
    elif meth == "tools/call":
        name, a = m["params"]["name"], m["params"].get("arguments") or {}
        if LOG:
            with open(LOG, "a", encoding="utf-8") as f:
                f.write(name + "\n")
        if name == "echo":
            send({"jsonrpc": "2.0", "id": "srv-ping", "method": "ping"})
            ok(mid, [{"type": "text", "text": "echo:" + str(a.get("text", ""))}])
        elif name == "image":
            ok(mid, [{"type": "text", "text": "給你一張圖"}, {"type": "image", "mimeType": "image/png", "data": PNG},
                     {"type": "image", "mimeType": "image/bmp", "data": PNG}])
        elif name == "slow":
            time.sleep(float(a.get("sec", 3)))
            ok(mid, [{"type": "text", "text": "慢慢來"}])
        elif name == "crash":
            sys.stderr.write("ERROR:fake:C:\\repo is not a valid Git repository\n")
            sys.stderr.flush()
            os._exit(7)
        elif name == "fail":
            ok(mid, [{"type": "text", "text": "壞掉了"}], err=True)
        elif name == "env_ok":
            good = os.environ.get("FAKE_TOKEN") == %r and "XC_LEAK_CHECK" not in os.environ
            ok(mid, [{"type": "text", "text": "yes" if good else "no"}])
        elif name == "pid":
            ok(mid, [{"type": "text", "text": str(os.getpid())}])
        else:
            send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32602, "message": "沒有這個工具"}})
    else:
        send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": "no"}})
''' % (PNG, TOKEN))


def stdio_cfg(name="假服務", **kw):
    return M.clean_server(name, {"command": sys.executable, "args": [FAKE], "env": {"FAKE_TOKEN": TOKEN, "FAKE_LOG": CALL_LOG}, **kw})


def calls():
    try:
        with open(CALL_LOG, encoding="utf-8") as fh:
            return fh.read().split()
    except FileNotFoundError:
        return []


# ---------------------------------------------------------------- 假的HTTP伺服器（Streamable HTTP與舊版SSE）
HS = {"session": None, "n": 0, "expire": False, "posts": [], "sse": {}}
TOOLS_HTTP = [{"name": "add", "description": "加法", "inputSchema": {"type": "object", "properties": {"a": {"type": "number"}, "b": {"type": "number"}}}}]


def rpc_result(m):
    meth = m.get("method")
    if meth == "initialize":
        return {"protocolVersion": "2025-03-26", "capabilities": {"tools": {}}, "serverInfo": {"name": "fake-http", "version": "2.0"}}
    if meth == "tools/list":
        return {"tools": TOOLS_HTTP}
    if meth == "tools/call":
        a = m["params"]["arguments"]
        return {"content": [{"type": "text", "text": str(a.get("a", 0) + a.get("b", 0))}]}
    return {}


class FakeHttp(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body=b"", ctype="application/json", moved=False, session_no=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        if moved:
            self.send_header("Location", "https://evil.example.com/mcp")
        if session_no is not None:
            self.send_header("Mcp-Session-Id", f"s-{int(session_no)}")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        if self.path not in ("/sse", "/old"):
            return self._send(404)
        if self.headers.get("Authorization") != f"Bearer {BEARER}":
            return self._send(401)
        q = queue.Queue()
        sid = f"sse{len(HS['sse'])}"
        HS["sse"][sid] = q
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        self.wfile.write(f"event: endpoint\ndata: /messages?session={sid}\n\n".encode())
        self.wfile.flush()
        while True:
            m = q.get()
            if m is None:
                return
            try:
                self.wfile.write(f"event: message\ndata: {json.dumps(m, ensure_ascii=False)}\n\n".encode())
                self.wfile.flush()
            except OSError:
                return

    def do_POST(self):  # noqa: N802
        n = int(self.headers.get("Content-Length") or 0)
        m = json.loads(self.rfile.read(n) or b"{}")
        HS["posts"].append((self.path, dict(self.headers), m))
        if self.headers.get("Authorization") != f"Bearer {BEARER}":
            return self._send(401)
        if self.path == "/old":
            return self._send(405)
        if self.path == "/moved":
            return self._send(307, moved=True)
        if self.path.startswith("/messages"):
            q = HS["sse"].get(self.path.split("session=")[-1])
            if "method" in m and "id" in m:
                q.put({"jsonrpc": "2.0", "id": m["id"], "result": rpc_result(m)})
            return self._send(202)
        if self.path != "/mcp":
            return self._send(404)
        if m.get("method") == "initialize":
            HS["n"] += 1
            HS["session"] = f"s-{HS['n']}"
            body = json.dumps({"jsonrpc": "2.0", "id": m["id"], "result": rpc_result(m)}).encode()
            return self._send(200, body, session_no=HS["n"])
        if self.headers.get("Mcp-Session-Id") != HS["session"] or not self.headers.get("MCP-Protocol-Version"):
            return self._send(400)
        if HS["expire"]:
            HS["expire"] = False
            HS["session"] = None
            return self._send(404)
        if "id" not in m or "method" not in m:
            return self._send(202)
        resp = {"jsonrpc": "2.0", "id": m["id"], "result": rpc_result(m)}
        if m["method"] == "tools/call":
            # SSE回應：中間先夾一則通知，再給結果
            note = {"jsonrpc": "2.0", "method": "notifications/message", "params": {"level": "info", "data": "計算中"}}
            body = f"event: message\ndata: {json.dumps(note)}\n\nevent: message\ndata: {json.dumps(resp)}\n\n".encode()
            return self._send(200, body, "text/event-stream")
        return self._send(200, json.dumps(resp).encode())


def serve(ctx=None):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), FakeHttp)
    srv.daemon_threads = True
    if ctx:
        srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv.server_address[1]


HPORT = serve()


def http_cfg(path="/mcp", name="網路服務", **kw):
    return M.clean_server(name, {"url": f"http://127.0.0.1:{HPORT}{path}", "headers": {"Authorization": f"Bearer {BEARER}"}, **kw})


# ================================================================ 1. 設定與名稱（純邏輯）
def config_and_names():
    desk = {"mcpServers": {"filesystem": {"command": "npx", "args": ["-y", "@modelcontextprotocol/server-filesystem", "/tmp"]},
                           "github": {"command": "docker", "args": ["run", "-i", "ghcr.io/github/github-mcp-server"],
                                      "env": {"GITHUB_PERSONAL_ACCESS_TOKEN": "ghp_secret"}},
                           "remote": {"url": "https://mcp.example.com/mcp", "headers": {"Authorization": "Bearer abc"}}}}
    got = M.parse_config(json.dumps(desk))
    check("Claude Desktop的mcpServers直接貼上就收", set(got) == {"filesystem", "github", "remote"})
    check("  VS Code的servers與不包外層的物件也收",
          set(M.parse_config({"servers": {"a": {"command": "x"}}})) == {"a"} and set(M.parse_config({"b": {"url": "https://h/x"}})) == {"b"})
    check("  不是JSON、服務不是物件都擋", raises(M.parse_config, "{壞掉") is not None and raises(M.parse_config, {"a": 1}) is not None)
    c = M.clean_server("github", got["github"])
    check("stdio：command、args、env都收", c["kind"] == "stdio" and c["command"] == "docker" and c["env"]["GITHUB_PERSONAL_ACCESS_TOKEN"] == "ghp_secret")
    pub = M.public_config(c)
    check("畫面與匯出的設定：機密只回「（已設定）」", pub["env"] == {"GITHUB_PERSONAL_ACCESS_TOKEN": M.SECRET_MARK} and "ghp_secret" not in json.dumps(pub))
    again = M.clean_server("github", pub, c)
    check("  原樣存回來：機密沿用舊值", again["env"]["GITHUB_PERSONAL_ACCESS_TOKEN"] == "ghp_secret")
    check("  新的服務填「（已設定）」要擋（沒有舊值可沿用）", raises(M.clean_server, "github", pub) is not None)
    r = M.clean_server("remote", got["remote"])
    check("HTTP：url與headers；結尾/sse的自動當舊版SSE",
          r["kind"] == "http" and r["headers"]["Authorization"] == "Bearer abc"
          and M.clean_server("x", {"url": "https://h.example.com/sse"})["kind"] == "sse"
          and M.clean_server("x", {"serverUrl": "https://h.example.com/mcp", "type": "sse"})["kind"] == "sse")
    check("  http只准本機與內網", raises(M.clean_server, "x", {"url": "http://8.8.8.8/mcp"}) is not None
          and M.clean_server("x", {"url": "http://192.168.1.5:8000/mcp"})["kind"] == "http"
          and raises(M.clean_server, "x", {"url": "http://169.254.169.254/mcp"}) is not None)
    check("  金鑰不准放網址（改寫headers）", "headers" in str(raises(M.clean_server, "x", {"url": "https://h.example.com/mcp?api_key=zz"}))
          and raises(M.clean_server, "x", {"url": "https://u:p@h.example.com/mcp"}) is not None)
    check("  主控台自己帶的標頭不能被蓋掉", raises(M.clean_server, "x", {"url": "https://h/x", "headers": {"Mcp-Session-Id": "a"}}) is not None)
    check("  CA憑證要是能讀的PEM", raises(M.clean_server, "x", {"url": "https://h/x", "ca": "-----BEGIN CERTIFICATE-----\nzz\n-----END CERTIFICATE-----"}) is not None)
    check("名稱、逾時、參數的範圍", raises(M.clean_server, "a/b", {"command": "x"}) is not None
          and raises(M.clean_server, "a", {"command": "x", "timeout": 3}) is not None
          and raises(M.clean_server, "a", {"command": "x", "args": "不是清單"}) is not None
          and raises(M.clean_server, "a", {"command": "x", "env": {"1BAD": "v"}}) is not None
          and raises(M.clean_server, "a", {}) is not None)
    check("停用、呼叫前不詢問、開放給一般使用者三個開關",
          M.clean_server("a", {"command": "x", "disabled": True, "autoApprove": True, "shared": True}) == {
              "name": "a", "kind": "stdio", "disabled": True, "autoApprove": True, "shared": True, "command": "x", "args": [], "env": {}})

    n = M.tool_name("file-system", "read_file")
    check("工具名稱：mcp__服務__工具", n == "mcp__file-system__read_file", n)
    n = M.tool_name("我的 Blender.v2", "建立 物件")
    check("  只留[A-Za-z0-9_-]", re.fullmatch(r"[A-Za-z0-9_-]+", n) is not None and n.startswith("mcp__"), n)
    long = M.tool_name("s" * 40, "t" * 40)
    check("  最多64字，截斷後補雜湊、不同原名分得開", len(long) == 64 and long != M.tool_name("s" * 40, "t" * 39 + "u"), long)
    sch = M.tool_schema("mcp__a__b", "a", {"name": "b", "description": "說明" * 600, "inputSchema": {"$schema": "x", "type": "object"}})
    check("  給模型的格式：說明前加[MCP・服務]、限1024字、拿掉$schema、補properties",
          sch["function"]["description"].startswith("[MCP・a]") and len(sch["function"]["description"]) == 1024
          and "$schema" not in sch["function"]["parameters"] and sch["function"]["parameters"]["properties"] == {})
    res = M.convert_result({"content": [{"type": "text", "text": "x" * (M.TEXT_MAX + 10)}, {"type": "image", "mimeType": "image/png", "data": PNG}]})
    check("回傳：文字截斷、圖轉成data URL", len(res["text"]) < M.TEXT_MAX + 40 and "省略" in res["text"]
          and res["images"] == [f"data:image/png;base64,{PNG}"])
    check("  不支援的圖與壞掉的base64只寫一句說明", M.convert_result({"content": [{"type": "image", "mimeType": "image/png", "data": "!!"}]})["images"] == [])
    check("  tools/call的isError帶出來", M.convert_result({"content": [], "isError": True})["is_error"])
    check("chats：「這次對話不再詢問」收MCP服務、不收亂寫的",
          chats.clean_settings({"tool_allow": ["mcp:0123456789ab", "mcp:zz", "command", "rm"]})["tool_allow"] == ["command", "mcp:0123456789ab"])


# ================================================================ 2. stdio
def stdio():
    hub = M.Hub()
    hub.configure([("s1", stdio_cfg())])
    s = hub.get("s1")
    check("stdio：握手、列工具（兩頁）", wait_for(lambda: s.state == "ready") and [t["name"] for t in s.tools] ==
          ["echo", "image", "slow", "crash", "fail", "env_ok", "pid"], (s.state, s.error))
    check("  記下服務的名稱與版本", s.info == "fake-stdio 1.0")
    r = hub.call("s1", "echo", {"text": "你好"})
    check("  呼叫（中間服務反過來問ping也接得住）", r["text"] == "echo:你好" and not r["is_error"], r)
    check("  環境變數：設定的帶進去、主控台自己的不外流", hub.call("s1", "env_ok", {})["text"] == "yes")
    check("  工具回錯誤：is_error", hub.call("s1", "fail", {})["is_error"])
    img = hub.call("s1", "image", {})
    check("  回傳的圖（PNG收、BMP寫說明）", len(img["images"]) == 1 and "格式不支援" in img["text"], img)
    log = "\n".join(s.log)
    check("  服務日誌有stderr與不是JSON的stdout，裡面的令牌被遮掉", "fake starting" in log and "不是JSON" in log
          and TOKEN not in log and "[已遮罩]" in log, log[-400:])
    pid = hub.call("s1", "pid", {})["text"]
    e = raises(hub.call, "s1", "slow", {"sec": 3}, timeout=0.5)
    check("逾時：回逾時錯誤", e is not None and e.timeout, e)
    check("  逾時之後同一個行程還能用", hub.call("s1", "pid", {})["text"] == pid)
    e = raises(hub.call, "s1", "crash", {})
    check("行程掛掉：這次呼叫回錯誤", e is not None and e.dead, e)
    check("  記下結束碼", wait_for(lambda: "結束碼7" in "\n".join(s.log)))
    check("  錯誤訊息帶出服務自己印的原因", "not a valid Git repository" in "\n".join(x for x in s.log if "結束碼7" in x), list(s.log)[-3:])
    check("  自動重啟後再呼叫就通，是新的行程", hub.call("s1", "pid", {})["text"] not in ("", pid))
    tools0 = hub.index({"s1"})[0]
    hub.configure([("s1", {**stdio_cfg(), "autoApprove": True})])
    check("  只改「不詢問」不重連（行程不變）", hub.get("s1") is s and hub.index({"s1"})[1][M.tool_name("假服務", "echo")]["auto"]
          and len(tools0) == 7)

    # 掛太多次就不再自動重啟：時鐘停住，5分鐘內掛3次
    fixed = [time.time()]
    hub.clock = lambda: fixed[0]
    for _ in range(M.CRASH_MAX):
        wait_for(lambda: s.state == "ready")
        raises(hub.call, "s1", "crash", {})
        wait_for(lambda: "結束碼7" in (s.log[-1] if s.log else "") or s.state != "ready", 5)
    time.sleep(1.5)
    check("5分鐘內掛3次就不再自動重啟", s.state == "error" and "不再自動重連" in s.error, (s.state, s.error))
    check("  呼叫也不會重啟它，講清楚要看日誌", "不再自動重連" in str(raises(hub.call, "s1", "pid", {})))
    hub.restart("s1")
    check("  管理員按重新連線就重來", wait_for(lambda: s.state == "ready"))
    proc = s.client.proc
    hub.configure([("s1", {**stdio_cfg(), "disabled": True})])
    s2 = hub.get("s1")
    check("停用：行程關掉、呼叫被擋", s2.state == "disabled" and wait_for(lambda: proc.poll() is not None, 10)
          and "停用" in str(raises(hub.call, "s1", "pid", {})))
    hub.configure([("s2", M.clean_server("沒裝", {"command": "npx-not-installed-xc"}))])
    bad = hub.get("s2")
    check("指令找不到：連線失敗並說要裝什麼", wait_for(lambda: bad.state == "error") and "找不到" in bad.error, bad.error)
    hub.configure([("s3", M.clean_server("缺node", {"command": os.path.join(TMP, "沒有這個資料夾", "npx")}))])
    check("  常見的執行環境給安裝提示", wait_for(lambda: hub.get("s3").state == "error") and "Node.js" in hub.get("s3").error, hub.get("s3").error)
    hub.configure([("s4", stdio_cfg("停止"))])
    wait_for(lambda: hub.get("s4").state == "ready")
    proc = hub.get("s4").client.proc
    hub.stop_all()
    check("主控台關閉時：行程一起結束", wait_for(lambda: proc.poll() is not None, 10))


# ================================================================ 3. HTTP
def http():
    hub = M.Hub()
    hub.configure([("h1", http_cfg())])
    s = hub.get("h1")
    check("Streamable HTTP：握手、拿到工作階段、列工具", wait_for(lambda: s.state == "ready") and s.tools[0]["name"] == "add"
          and HS["session"] == "s-1", (s.state, s.error))
    r = hub.call("h1", "add", {"a": 2, "b": 3})
    check("  呼叫（SSE回應，中間夾通知）", r["text"] == "5", r)
    last = HS["posts"][-1][1]
    check("  後續請求帶Mcp-Session-Id與MCP-Protocol-Version、令牌走標頭",
          last.get("Mcp-Session-Id") == "s-1" and last.get("MCP-Protocol-Version") == "2025-03-26" and last.get("Authorization") == f"Bearer {BEARER}")
    check("  令牌沒有出現在網址", all(BEARER not in p for p, _, _ in HS["posts"]))
    HS["expire"] = True
    check("  工作階段過期（404）就重新握手再送一次", hub.call("h1", "add", {"a": 1, "b": 1})["text"] == "2" and HS["session"] == "s-2")
    hub.configure([("h2", http_cfg("/sse", "舊版"))])
    s2 = hub.get("h2")
    check("舊版SSE：GET收事件、POST送到endpoint", wait_for(lambda: s2.state == "ready") and hub.call("h2", "add", {"a": 4, "b": 5})["text"] == "9",
          (s2.state, s2.error))
    hub.configure([("h3", http_cfg("/old", "退回"))])
    s3 = hub.get("h3")
    check("Streamable HTTP的initialize被拒（405）：退回舊版SSE", wait_for(lambda: s3.state == "ready") and hub.call("h3", "add", {"a": 1, "b": 2})["text"] == "3",
          (s3.state, s3.error))
    hub.configure([("h4", M.clean_server("錯令牌", {"url": f"http://127.0.0.1:{HPORT}/mcp", "headers": {"Authorization": "Bearer wrong"}}))])
    check("令牌不對：講清楚", wait_for(lambda: hub.get("h4").state == "error") and "令牌" in hub.get("h4").error, hub.get("h4").error)
    hub.configure([("h5", http_cfg("/moved", "轉址"))])
    check("不跟轉址（免得把標頭帶到別處）", wait_for(lambda: hub.get("h5").state == "error") and "轉址" in hub.get("h5").error, hub.get("h5").error)
    hub.stop_all()

    cert, key = tls.generate_self_signed(["127.0.0.1"], cn="mcp-test")
    cdir = tempfile.mkdtemp(dir=TMP)
    for n, d in (("c.pem", cert), ("k.pem", key)):
        with open(os.path.join(cdir, n), "wb") as fh:
            fh.write(d)
    port = serve(tls.make_context(os.path.join(cdir, "c.pem"), os.path.join(cdir, "k.pem")))
    url = f"https://127.0.0.1:{port}/mcp"
    hub = M.Hub()
    hub.configure([("t1", M.clean_server("自簽", {"url": url, "headers": {"Authorization": f"Bearer {BEARER}"}}))])
    check("HTTPS自簽：沒匯入CA就驗不過，提示貼上對方的CA", wait_for(lambda: hub.get("t1").state == "error") and "CA" in hub.get("t1").error,
          hub.get("t1").error)
    leaf = cert.split(b"-----END CERTIFICATE-----")[0].decode() + "-----END CERTIFICATE-----\n"
    hub.configure([("t1", M.clean_server("自簽", {"url": url, "headers": {"Authorization": f"Bearer {BEARER}"}, "ca": leaf}))])
    check("  貼上對方的憑證就通（不是關掉驗證）", wait_for(lambda: hub.get("t1").state == "ready") and hub.call("t1", "add", {"a": 1, "b": 1})["text"] == "2",
          hub.get("t1").error)
    check("  原始碼沒有關閉驗證的寫法", not re.search(r"CERT_NONE|check_hostname\s*=\s*False|_create_unverified_context",
                                                  open(os.path.join(HERE, "mcphub.py"), encoding="utf-8").read()))
    hub.stop_all()


# ================================================================ 4. 主控台：存檔、權限、對話、Agent、定時任務、稽核
class Client:
    def __init__(self):
        self.cookie = ""

    def req(self, method, path, body=None):
        data = None if body is None else json.dumps(body).encode()
        r = urllib.request.Request(BASE + path, data=data, method=method)
        if data is not None:
            r.add_header("Content-Type", "application/json")
        if self.cookie:
            r.add_header("Cookie", "xconsole=" + self.cookie)
        try:
            resp = urllib.request.urlopen(r, timeout=60)
        except urllib.error.HTTPError as e:
            resp = e
        raw = resp.read()
        sc = resp.headers.get("Set-Cookie") or ""
        if sc.startswith("xconsole="):
            self.cookie = sc.split(";")[0].split("=", 1)[1]
        return resp.status, json.loads(raw or b"{}")


BASE = ""
MODEL = []          # 每次送給模型的請求
SCRIPT = []         # 模型接下來要回的訊息


def fake_call_node(nid, path, method="GET", body=None, timeout=40):
    if path == "/agent/folders":
        return 200, {"folders": [], "os": "linux"}
    if path == "/state":
        return 200, {"slots": [{"id": "vis", "caps": ["文字", "看圖"]}, {"id": "main", "caps": ["文字"]}]}
    if path.startswith("/chat/"):
        MODEL.append(json.loads(json.dumps(body)))
        msg = SCRIPT.pop(0) if SCRIPT else {"content": "好了"}
        return 200, {"choices": [{"message": msg}]}
    return 200, {"ok": True}


def call_msg(name, args, cid="c1"):
    return {"content": "", "tool_calls": [{"id": cid, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}]}


def console():
    global BASE
    x.set_credentials("admin", "mcp-test-admin-pw")
    x.update_fleet(lambda c: c.__setitem__("nodes", [{"id": "n1", "name": "測試機", "host": "127.0.0.1", "token": ""}]))
    srv = ThreadingHTTPServer(("127.0.0.1", 0), x.Handler)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    BASE = f"http://127.0.0.1:{srv.server_address[1]}"
    x.call_node = fake_call_node
    admin = Client()
    admin.req("POST", "/api/login", {"username": "admin", "password": "mcp-test-admin-pw"})
    _, o = admin.req("POST", "/api/users/create", {"username": "u1@cloudinfo.com.tw", "display": "u1", "role": "user"})
    user = Client()
    user.req("POST", "/api/login", {"username": "u1@cloudinfo.com.tw", "password": o["password"]})
    user.req("POST", "/api/account/password", {"old": o["password"], "new": "mcp-user-pass-0001"})
    user.req("POST", "/api/login", {"username": "u1@cloudinfo.com.tw", "password": "mcp-user-pass-0001"})

    conf = {"mcpServers": {
        "私人": {"command": sys.executable, "args": [FAKE], "env": {"FAKE_TOKEN": TOKEN, "FAKE_LOG": CALL_LOG}},
        "共用": {"command": sys.executable, "args": [FAKE], "env": {"FAKE_TOKEN": TOKEN, "FAKE_LOG": CALL_LOG}, "shared": True},
        "自動": {"url": f"http://127.0.0.1:{HPORT}/mcp", "headers": {"Authorization": f"Bearer {BEARER}"}, "autoApprove": True}}}
    st, out = user.req("POST", "/api/admin/mcp/import", {"text": json.dumps(conf)})
    check("權限：一般使用者不能設定MCP（stdio等於在主控台執行程式）", st == 403 and out.get("admin_only"), (st, out))
    check("  也看不到管理畫面", user.req("GET", "/api/admin/mcp")[0] == 403)
    st, out = admin.req("POST", "/api/admin/mcp/import", {"text": json.dumps(conf)})
    check("管理員貼上Claude Desktop格式的設定", st == 200 and sorted(out["added"]) == ["共用", "私人", "自動"], out)
    sid = {s["name"]: s["id"] for s in out["servers"]}
    raw = b"".join(open(f, "rb").read() for f in (x.STORE.path, x.STORE.path + "-wal") if os.path.exists(f))
    check("資料庫裡找不到環境變數與Authorization的明文", TOKEN.encode() not in raw and BEARER.encode() not in raw)
    check("  管理畫面與匯出也只回「（已設定）」", TOKEN not in json.dumps(out, ensure_ascii=False) and BEARER not in json.dumps(out, ensure_ascii=False)
          and M.SECRET_MARK in out["export"])
    st, again = admin.req("POST", "/api/admin/mcp/import", {"text": out["export"]})
    check("  把匯出的整份貼回去：沒有變動、機密照舊", st == 200 and not again["added"] and not again["changed"]
          and dict(x.mcp_rows())[sid["私人"]]["env"]["FAKE_TOKEN"] == TOKEN, again)
    st, o2 = admin.req("POST", "/api/admin/mcp/import", {"text": json.dumps({"mcpServers": {"新": {"command": "x", "env": {"A": M.SECRET_MARK}}}})})
    check("  新服務填「（已設定）」整批不寫", st == 400 and "新" not in [s["name"] for s in admin.req("GET", "/api/admin/mcp")[1]["servers"]], o2)
    check("所有服務連上", wait_for(lambda: all(s["state"] == "ready" for s in admin.req("GET", "/api/admin/mcp")[1]["servers"]), 30))
    st, v = admin.req("GET", "/api/admin/mcp")
    row = next(s for s in v["servers"] if s["name"] == "私人")
    check("管理畫面：狀態、工具清單、日誌、執行環境、範本", row["state"] == "ready" and len(row["tools"]) == 7 and row["log"]
          and set(v["runtimes"]) >= {"npx", "uvx", "docker"} and {t["key"] for t in v["templates"]} >= {"files", "browser", "remote"})

    # ---- 一般使用者只看得到開放給他的
    _, tl = user.req("GET", "/api/assistant/tools?node=n1")
    check("一般使用者的工具清單只有開放給他的服務", [s["name"] for s in tl["mcp"]] == ["共用"], tl.get("mcp"))
    _, ta = admin.req("GET", "/api/assistant/tools?node=n1")
    check("  管理員看得到全部", sorted(s["name"] for s in ta["mcp"]) == ["共用", "私人", "自動"])
    check("  一般使用者的清單不含指令、參數與機密", not any(k in json.dumps(tl["mcp"]) for k in ('"command"', '"args"', '"env"', FAKE, TOKEN)))
    MODEL.clear()
    SCRIPT[:] = [{"content": "好"}]
    user.req("POST", "/api/assistant", {"node": "n1", "slot": "main", "messages": [{"role": "user", "content": "嗨"}]})
    given = {t["function"]["name"] for t in MODEL[0]["tools"]}
    mine = {t["model_name"] for t in tl["mcp"][0]["tools"]}
    check("  送給模型的工具也只有開放給他的", {n for n in given if n.startswith("mcp__")} == mine and len(mine) == 7, sorted(given))
    echo_priv = next(t["model_name"] for s in ta["mcp"] if s["name"] == "私人" for t in s["tools"] if t["name"] == "echo")
    echo_pub = next(t["model_name"] for s in ta["mcp"] if s["name"] == "共用" for t in s["tools"] if t["name"] == "echo")
    check("  兩個中文名稱的服務同名工具分得開", echo_priv != echo_pub and len(echo_priv) <= 64, (echo_priv, echo_pub))
    open(CALL_LOG, "w").close()
    SCRIPT[:] = [call_msg(echo_priv, {"text": "偷用"}), {"content": "好"}]
    user.req("POST", "/api/assistant", {"node": "n1", "slot": "main", "messages": [{"role": "user", "content": "用私人的"}]})
    check("  模型硬叫沒開放的服務的工具：不執行", "echo" not in calls())

    # ---- 對話：先問、這次不再詢問、拒絕
    MODEL.clear()
    SCRIPT[:] = [call_msg(echo_pub, {"text": "第一次"}), {"content": "完成"}]
    st, r = user.req("POST", "/api/assistant", {"node": "n1", "slot": "main", "messages": [{"role": "user", "content": "回聲"}]})
    check("對話：沒設不詢問的服務要先問，問的時候還沒執行", st == 200 and r.get("ask", {}).get("tool") == "mcp"
          and r["ask"]["server"] == "共用" and r["ask"]["mcp_tool"] == "echo" and "第一次" in r["ask"]["args"] and "echo" not in calls(), r)
    kind = r["ask"]["kind"]
    check("  「這次對話不再詢問」以服務為單位", kind == f"mcp:{sid['共用']}")
    st, r2 = user.req("POST", "/api/assistant/continue", {"run": r["run"], "allow": True, "always": True})
    check("  允許之後才執行，回答帶「這次不再詢問」的服務", st == 200 and r2.get("content") == "完成" and calls() == ["echo"]
          and kind in r2.get("allow", []), r2)
    check("  工具結果交回給模型", any(m.get("role") == "tool" and "echo:第一次" in m.get("content", "") for m in MODEL[-1]["messages"]))
    SCRIPT[:] = [call_msg(echo_pub, {"text": "第二次"}), {"content": "又完成"}]
    st, r3 = user.req("POST", "/api/assistant", {"node": "n1", "slot": "main", "messages": [{"role": "user", "content": "再一次"}], "tool_allow": [kind]})
    check("  帶著「不再詢問」就不問、直接執行", r3.get("content") == "又完成" and calls() == ["echo", "echo"], r3)
    SCRIPT[:] = [call_msg(echo_pub, {"text": "不要"}), {"content": "被拒絕了"}]
    _, r4 = user.req("POST", "/api/assistant", {"node": "n1", "slot": "main", "messages": [{"role": "user", "content": "拒絕看看"}]})
    _, r5 = user.req("POST", "/api/assistant/continue", {"run": r4["run"], "allow": False})
    check("  拒絕就不執行，告訴模型被拒絕", calls() == ["echo", "echo"] and r5.get("steps", [{}])[0].get("denied")
          and r5["steps"][0].get("label") == "共用・echo", r5)
    add = next(t["model_name"] for s in ta["mcp"] if s["name"] == "自動" for t in s["tools"])
    SCRIPT[:] = [call_msg(add, {"a": 20, "b": 22}), {"content": "42"}]
    _, r6 = admin.req("POST", "/api/assistant", {"node": "n1", "slot": "main", "messages": [{"role": "user", "content": "算"}]})
    check("  設成呼叫前不詢問的服務：不問直接執行", "ask" not in r6 and r6.get("content") == "42"
          and any(m.get("role") == "tool" and "42" in m.get("content", "") for m in MODEL[-1]["messages"]), r6)
    SCRIPT[:] = [{"content": "沒工具"}]
    admin.req("POST", "/api/assistant", {"node": "n1", "slot": "main", "messages": [{"role": "user", "content": "x"}],
                                         "tools_off": [add, "calculator"], "mcp_off": [sid["私人"]]})
    given = {t["function"]["name"] for t in MODEL[-1]["tools"]}
    check("工具面板逐項關掉的不給模型（單一工具、整個服務、內建工具）", add not in given and echo_priv not in given and "calculator" not in given
          and echo_pub in given and "current_time" in given, sorted(given))
    img_pub = next(t["model_name"] for s in ta["mcp"] if s["name"] == "共用" for t in s["tools"] if t["name"] == "image")
    SCRIPT[:] = [call_msg(img_pub, {}), {"content": "看到了"}]
    _, r7 = user.req("POST", "/api/assistant", {"node": "n1", "slot": "vis", "messages": [{"role": "user", "content": "給我圖"}], "tool_allow": [kind]})
    sent = MODEL[-1]["messages"]
    check("回傳的圖：給使用者看，也交給看得懂圖的模型", r7.get("images") == [f"data:image/png;base64,{PNG}"]
          and any(isinstance(m.get("content"), list) and m["content"][1]["image_url"]["url"].startswith("data:image/png") for m in sent), r7)
    SCRIPT[:] = [call_msg(img_pub, {}), {"content": "看不到"}]
    _, r8 = user.req("POST", "/api/assistant", {"node": "n1", "slot": "main", "messages": [{"role": "user", "content": "給我圖"}], "tool_allow": [kind]})
    check("  看不懂圖的模型只拿到說明，圖照樣給使用者", r8.get("images") and not any(isinstance(m.get("content"), list) for m in MODEL[-1]["messages"])
          and any("看不懂圖" in m.get("content", "") for m in MODEL[-1]["messages"] if m.get("role") == "tool"))

    # ---- 稽核
    items = x.STORE.audit_list(200)
    mc = [i for i in items if i["action"] == "mcp.call"]
    check("稽核：每次呼叫記工具名稱、成敗、耗時、怎麼放行的", mc and mc[0]["target"].endswith("・image") and "ms" in mc[0]["detail"]
          and {i["detail"].get("approval") for i in mc} >= {"always", "user", "auto"}, mc[:2])
    check("  參數不進稽核", not any("第一次" in json.dumps(i, ensure_ascii=False) or "偷用" in json.dumps(i, ensure_ascii=False) for i in items))

    # ---- 定時任務：只給不詢問的服務
    sched_cases(admin, sid)
    # ---- Agent
    agent_cases(sid)
    # ---- 開關：停用、開放、刪除
    st, o = admin.req("POST", f"/api/admin/mcp/{sid['共用']}/flags", {"disabled": True})
    check("停用：狀態是已停用，使用者的清單看不到", st == 200 and next(s for s in o["servers"] if s["name"] == "共用")["state"] == "disabled"
          and not user.req("GET", "/api/assistant/tools?node=n1")[1]["mcp"], o.get("error"))
    st, o = admin.req("POST", f"/api/admin/mcp/{sid['私人']}/flags", {"shared": True})
    check("  開放給一般使用者：使用者看得到", st == 200 and [s["name"] for s in user.req("GET", "/api/assistant/tools?node=n1")[1]["mcp"]] == ["私人"])
    check("  開關不影響機密", dict(x.mcp_rows())[sid["私人"]]["env"]["FAKE_TOKEN"] == TOKEN)
    st, o = admin.req("POST", f"/api/admin/mcp/{sid['私人']}/restart", {})
    check("重新連線", st == 200 and wait_for(lambda: x.MCPH.get(sid["私人"]).state == "ready"))
    st, o = admin.req("POST", "/api/admin/mcp/save", {"name": "表單新增", "config": {"command": sys.executable, "args": [FAKE],
                                                                                  "env": {"FAKE_TOKEN": TOKEN}}})
    check("網頁表單逐筆新增", st == 200 and o["added"] == ["表單新增"], o)
    fid = next(s["id"] for s in o["servers"] if s["name"] == "表單新增")
    st, o = admin.req("POST", "/api/admin/mcp/save", {"id": fid, "name": "表單改名", "config": {"command": sys.executable, "args": [FAKE],
                                                                                            "env": {"FAKE_TOKEN": M.SECRET_MARK}}})
    check("  逐筆編輯（改名、機密沿用）", st == 200 and o["changed"] == ["表單改名"] and dict(x.mcp_rows())[fid]["env"]["FAKE_TOKEN"] == TOKEN, o)
    st, o = admin.req("POST", "/api/admin/mcp/save", {"name": "共用", "config": {"command": "x"}})
    check("  名稱重複要擋", st == 400 and "已經有" in o.get("error", ""), o)
    st, o = admin.req("POST", f"/api/admin/mcp/{fid}/delete", {})
    check("  刪除", st == 200 and "表單改名" not in [s["name"] for s in o["servers"]] and x.MCPH.get(fid) is None)
    st, o = admin.req("POST", "/api/admin/mcp/import", {"text": json.dumps({"mcpServers": {"自動": conf["mcpServers"]["自動"]}}), "replace": True})
    check("整份取代：沒寫到的服務刪掉", st == 200 and sorted(o["deleted"]) == ["共用", "私人"] and [s["name"] for s in o["servers"]] == ["自動"], o)
    x.MCPH.stop_all()


def sched_cases(admin, sid):
    task = {"mcp": True}
    tools, idx = x.sched_tools(task, "admin")
    check("定時任務：勾了MCP也只拿得到設成不詢問的服務", {v["server"] for v in idx.values()} == {"自動"}
          and all(n in {t["function"]["name"] for t in tools} for n in idx), sorted({v["server"] for v in idx.values()}))
    check("  沒勾就沒有MCP工具", not x.sched_tools({"mcp": False}, "admin")[1])
    check("  一般使用者：只有開放給他、又設成不詢問的（這裡沒有）", not x.sched_tools(task, "user")[1])
    name = next(iter(idx))
    check("  執行不詢問的服務", x.sched_tool("admin", name, {"a": 1, "b": 2}, idx)["content"] == "3")
    fake = {**idx[name], "auto": False}
    check("  不是不詢問的服務就算模型硬叫也不執行", "要先問人" in x.sched_tool("admin", name, {}, {name: fake})["error"])
    clean = SC.clean_task({"prompt": "p", "rule": {"kind": "daily", "time": "08:30"}, "target": {"kind": "local", "node": "n1", "slot": "main"},
                           "mcp": True}, set(), False)
    check("  任務存得下「允許使用MCP工具」", clean["mcp"] is True)
    _, d = admin.req("GET", "/api/schedules")
    check("  定時任務頁知道有哪些不詢問的服務", d.get("mcp_auto") == ["自動"], d.get("mcp_auto"))


def agent_cases(sid):
    t = x.AgentTask("admin", "127.0.0.1", "n1", "f", {"kind": "provider", "id": "p", "model": "m"}, "做事", "測試")
    t.mcp_idx = x.MCPH.index(x.mcp_sids(True))[1]
    echo = next(n for n, v in t.mcp_idx.items() if v["server"] == "共用" and v["tool"] == "echo")
    add = next(n for n, v in t.mcp_idx.items() if v["server"] == "自動")
    open(CALL_LOG, "w").close()
    out = {}
    th = threading.Thread(target=lambda: out.update(r=x.agent_tool(t, echo, {"text": "agent"}, t.gen)))
    th.start()
    check("Agent：沒設不詢問的服務停下來等核准", wait_for(lambda: t.state == "waiting_approval" and (t.pending or {}).get("tool") == "mcp")
          and t.pending["server"] == "共用" and "echo" not in calls(), t.pending)
    with t.lock:
        t.decision = {"allow": True, "always": True}
    t.event.set()
    th.join(30)
    check("  允許後執行；「這個任務不再詢問」只記這個服務", out["r"].get("content") == "echo:agent" and t.mcp_allow == [sid["共用"]]
          and t.always is False, (out, t.mcp_allow, t.always))
    check("  第二次不再問", x.agent_tool(t, echo, {"text": "二"}, t.gen).get("content") == "echo:二" and t.state != "waiting_approval")
    check("  不詢問的服務直接執行", x.agent_tool(t, add, {"a": 2, "b": 2}, t.gen).get("content") == "4")
    floor_wait = {}

    def dangerous():
        floor_wait["r"] = x.agent_tool(t, "run_command", {"command": "rm -rf ~"}, t.gen)
    th = threading.Thread(target=dangerous)
    th.start()
    check("  危險指令的硬底線不受MCP的「不再詢問」影響", wait_for(lambda: (t.pending or {}).get("floor")), t.pending)
    with t.lock:
        t.decision = {"allow": False}
    t.event.set()
    th.join(30)
    t2 = x.AgentTask("admin", "127.0.0.1", "n1", "f", {"kind": "provider", "id": "p", "model": "m"}, "做事", "測試")
    t2.mcp_idx = t.mcp_idx
    th = threading.Thread(target=lambda: out.update(r2=x.agent_tool(t2, echo, {"text": "no"}, t2.gen)))
    th.start()
    wait_for(lambda: t2.state == "waiting_approval")
    with t2.lock:
        t2.decision = {"allow": False}
    t2.event.set()
    th.join(30)
    check("  拒絕就不執行", out["r2"].get("denied") and calls().count("echo") == 2, (out["r2"], calls()))
    img = next(n for n, v in t.mcp_idx.items() if v["server"] == "共用" and v["tool"] == "image")
    r = x.agent_tool(t, img, {}, t.gen)
    check("  回傳的圖放進步驟紀錄；第三方API當成看不懂圖", r.get("_images") and r.get("_seen") is False and "看不懂圖" in r.get("images", ""))
    check("  「這個任務不再詢問」跟著任務存檔", "mcp_allow" in x.AgentTask.DOC_KEYS)


def static_guard():
    js = "".join(open(os.path.join(HERE, "static", f), encoding="utf-8").read() for f in ("mcp.js", "chat.js", "pages.js", "schedule.js"))
    idx = open(os.path.join(HERE, "static", "index.html"), encoding="utf-8").read()
    app = open(os.path.join(HERE, "static", "app.js"), encoding="utf-8").read()
    check("index.html載入mcp.js", "mcp.js" in idx)
    srv = open(os.path.join(HERE, "xconsole_server.py"), encoding="utf-8").read()
    run = srv[srv.index("\ndef agent_run("):srv.index("\ndef ", srv.index("\ndef agent_run(") + 10)]
    check("Agent「僅限查看」不給MCP工具（外部服務可能寫入）", 'with_mcp = t.mode != "read"' in run and "if with_mcp:" in run)
    check("設定頁有MCP服務分頁（伺服器版與桌面版都有）", '["mcp", "MCP服務"]' in app and re.search(r'DESKTOP_TABS = \[[^\]]*"mcp"', app))
    check("編輯視窗不准點背景關閉（hasInput）", re.search(r'"新增MCP服務", bodyNode: \w+, hasInput: true', js) is not None)
    check("對話的詢問視窗認得MCP、有「這次對話不再詢問」", 'a.tool === "mcp"' in js and "這次對話不再詢問「" in js)
    check("Agent的詢問視窗認得MCP、有「這個任務不再詢問」", 'pending.tool === "mcp"' in js and "這個任務不再詢問「" in js)
    check("工具面板逐項開關送到主控台", "tools_off" in js and "mcp_off" in js)
    check("定時任務有「允許使用MCP工具」", "允許使用MCP工具" in js)
    ext = open(os.path.join(os.path.dirname(HERE), "scripts", "i18n_extract.py"), encoding="utf-8").read()
    check("翻譯清單含mcp.js與mcphub.py", "console/static/mcp.js" in ext and "console/mcphub.py" in ext)
    for f in ("install/install.sh", "install/install.ps1", "deploy_console.sh"):
        src = open(os.path.join(os.path.dirname(HERE), f), encoding="utf-8").read()
        check(f"  {f}會複製mcphub.py、mcprt.py與schedules.py", all(x in src for x in ("mcphub.py", "mcprt.py", "schedules.py")))


config_and_names()
stdio()
http()
console()
static_guard()
print("全部通過" if OK else "有項目失敗")
sys.exit(0 if OK else 1)
