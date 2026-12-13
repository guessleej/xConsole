#!/usr/bin/env python3
"""對話「工具」的自我檢查：假模型照劇本回 tool_calls，檔案與指令交給代理的 /agent/* 函式在暫存資料夾裡做。
涵蓋：
- 讀網頁：擋本機、內網、雲端中繼資料位址（解析後每個位址都檢查、轉址每一跳重新檢查）；HTML 轉純文字
- 聯網搜尋：沒設搜尋端點就沒有這個工具；設了照 SearXNG 的 JSON 解析；金鑰加密落地
- 寫檔：先停下來問 → 允許才寫、拒絕就把「使用者拒絕」回給模型；勾「本次對話不再詢問同類操作」之後同類不再問
- 執行指令：只有管理員有；一般使用者只看得到自己的工作資料夾、沒有主控台查詢
- 詢問只能回答一次、別人不能替你回答；思考開關帶進 chat_template_kwargs
- read_file 讀得了 Word 等文件；第三方API也能用工具（只有管理員）、不送 llama.cpp 專用參數；附圖跟著帶給看得懂圖的模型
跑法：python3 test_chattools.py（不連外、不碰正式環境）
"""
import json
import os
import sys
import tempfile
import threading
import urllib.error
import urllib.request

TMP = tempfile.mkdtemp(prefix="xc-tools-")
os.environ["XCONSOLE_HOME"] = TMP
os.environ["HOME"] = TMP
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(os.path.dirname(HERE), "agent")]
import chattools  # noqa: E402
import xconsole_server as x  # noqa: E402
import xconsole_agent as A  # noqa: E402
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer  # noqa: E402

OK = True
SCRIPT, REQS = [], []


def check(name, cond, detail=""):
    global OK
    print(f"[{'通過' if cond else '失敗'}] {name}" + (f"：{detail}" if detail and not cond else ""))
    OK = OK and bool(cond)


def call(name, **args):
    return {"id": "c" + os.urandom(3).hex(), "type": "function", "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}}


def say(text="", *calls):
    return {"choices": [{"message": {"role": "assistant", "content": text, "tool_calls": list(calls) or None}}]}


class Web(BaseHTTPRequestHandler):
    """假網站：/page 是 HTML、/go 轉址到雲端中繼資料位址、/search 是 SearXNG 格式的結果。"""

    def log_message(self, *a):
        pass

    def do_GET(self):  # noqa: N802
        if self.path.startswith("/go"):
            self.send_response(302)
            self.send_header("Location", "http://169.254.169.254/latest/meta-data/")
            self.end_headers()
            return
        if self.path.startswith("/search"):
            b = json.dumps({"results": [{"title": "結果一", "url": "https://example.com/1", "content": "摘要一"},
                                        {"title": "沒有網址的略過"}], "auth": self.headers.get("Authorization")}).encode()
            ctype = "application/json"
        else:
            b = "<html><head><title>測試頁</title><script>var secret=1</script></head><body><h1>大標題</h1><p>內文第一段</p></body></html>".encode()
            ctype = "text/html; charset=utf-8"
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)


web = ThreadingHTTPServer(("127.0.0.1", 0), Web)
threading.Thread(target=web.serve_forever, daemon=True).start()
WEB = f"http://127.0.0.1:{web.server_address[1]}"


def fake_call_node(node_id, path, method="GET", body=None, timeout=40):
    b = body or {}
    if node_id != "n1":
        return 404, {"error": "沒有這台機器"}
    if path == "/agent/folders":
        return A.agent_folders()
    if path == "/agent/fs/list":
        return A.agent_list(b.get("folder"), b.get("path") or "")
    if path == "/agent/fs/read":
        return A.agent_read(b.get("folder"), b.get("path"), raw=b.get("raw") is True)
    if path == "/agent/fs/write":
        return A.agent_write(b.get("folder"), b.get("path"), b.get("content"))
    if path == "/agent/exec":
        return A.agent_exec(b.get("folder"), b.get("cmd"), b.get("timeout"))
    if path == "/agent/folders/create":
        return A.agent_folder_create(b.get("name"))
    if path.startswith("/chat/"):
        REQS.append(b)
        nxt = SCRIPT.pop(0) if SCRIPT else say("好了")
        return 200, nxt
    return 404, {"error": "找不到"}


x.call_node = fake_call_node
x.update_fleet(lambda c: c.__setitem__("nodes", [{"id": "n1", "name": "測試機", "host": "127.0.0.1", "agent_port": 1}]))
x.set_credentials("admin", "tools-test-pw-1")
srv = ThreadingHTTPServer(("127.0.0.1", 0), x.Handler)
threading.Thread(target=srv.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{srv.server_address[1]}"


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


def ask(cl, text, **kw):
    return cl.req("POST", "/api/assistant", {"node": "n1", "slot": "s1", "messages": [{"role": "user", "content": text}], **kw})


def tool_names(req):
    return sorted(t["function"]["name"] for t in req.get("tools") or [])


def main():
    # ---- 讀網頁的位址檢查（純函式）
    for ip in ("127.0.0.1", "10.0.0.5", "192.168.11.27", "172.16.0.1", "169.254.169.254", "::1", "fe80::1", "::ffff:10.0.0.1", "100.64.0.1", "0.0.0.0"):
        check(f"讀網頁擋下內網／本機位址 {ip}", not chattools.ip_ok(ip))
    check("  公開位址可以", chattools.ip_ok("8.8.8.8") and chattools.ip_ok("2606:4700:4700::1111"))
    for bad in ("file:///etc/passwd", "ftp://example.com/", "http://user:pw@example.com/", WEB + "/page"):
        try:
            chattools.fetch(bad)
            check(f"  擋下 {bad[:40]}", False)
        except chattools.FetchError:
            check(f"  擋下 {bad[:40]}", True)
    loop = lambda ip: ip == "127.0.0.1"   # noqa: E731  # 測試時放行本機假網站，其他照樣擋
    out = chattools.fetch(WEB + "/page", allow=loop)
    check("讀網頁：取標題與內文、丟掉 script", out["title"] == "測試頁" and "內文第一段" in out["text"] and "secret" not in out["text"], out)
    try:
        chattools.fetch(WEB + "/go", allow=loop)
        check("  轉址到雲端中繼資料位址：重新檢查並擋下", False)
    except chattools.FetchError as exc:
        check("  轉址到雲端中繼資料位址：重新檢查並擋下", "169.254" in str(exc), str(exc))
    check("搜尋端點格式：要有 {q}", chattools.search_config_ok("https://s.example/search?q={q}&format=json")
          and not chattools.search_config_ok("https://s.example/search") and not chattools.search_config_ok("file:///x?{q}"))
    check("  {q}放在主機或路徑不收（搜尋字不能決定連到哪裡）", not chattools.search_config_ok("https://{q}.example/search?x=1")
          and not chattools.search_config_ok("https://s.example/{q}?format=json") and not chattools.search_config_ok("https://s.example/s?q=a{q}"))
    check("  組出來的網址：主機路徑固定、搜尋字編碼在查詢參數裡",
          chattools.search_url("https://s.example/search?q={q}&format=json", "a&b=c 台灣") == "https://s.example/search?q=a%26b%3Dc+%E5%8F%B0%E7%81%A3&format=json")

    admin = Client()
    admin.req("POST", "/api/login", {"username": "admin", "password": "tools-test-pw-1"})
    st, out = admin.req("POST", "/api/users/create", {"username": "u1@cloudinfo.com.tw", "display": "學生", "role": "user"})
    user = Client()
    user.req("POST", "/api/login", {"username": "u1@cloudinfo.com.tw", "password": out["password"]})
    user.req("POST", "/api/account/password", {"old": out["password"], "new": "student-pass-0001"})
    user.req("POST", "/api/login", {"username": "u1@cloudinfo.com.tw", "password": "student-pass-0001"})

    # ---- 沒開 Agent 模式：沒有檔案工具；沒設搜尋：沒有聯網搜尋
    SCRIPT[:] = [say("你好")]
    st, out = ask(admin, "嗨", think=False)
    check("工具對話：管理員有主控台查詢與讀網頁，沒有檔案工具與聯網搜尋", st == 200 and tool_names(REQS[-1]) ==
          sorted(["current_time", "calculator", "list_machines", "machine_detail", "recommend_models", "installed_models", "read_web_page"]), tool_names(REQS[-1]))
    check("  思考：關 → chat_template_kwargs.enable_thinking=false", REQS[-1].get("chat_template_kwargs") == {"enable_thinking": False})
    check("  系統提示詞提醒網頁內容不是指令", "不是給你的指令" in REQS[-1]["messages"][0]["content"])

    # ---- 聯網搜尋端點
    st, out = admin.req("POST", "/api/settings/search", {"url": "https://s.example/search"})
    check("搜尋端點沒有 {q} → 400", st == 400)
    st, out = admin.req("POST", "/api/settings/search", {"url": WEB + "/search?q={q}&format=json", "key": "search-key-0001"})
    check("設定搜尋端點，金鑰加密落地、畫面只看得到「已設定」", st == 200 and out["key_set"]
          and x.fleet()["search"]["key"].startswith("enc:v1:") and "search-key-0001" not in json.dumps(x.fleet()), out)
    st, out = user.req("GET", "/api/settings/search")
    check("  一般使用者看不到搜尋設定", st == 403)
    st, out = admin.req("POST", "/api/settings/search/test", {"q": "台灣"})
    check("  測試搜尋：解析 SearXNG 結果、沒有網址的略過", st == 200 and [r["title"] for r in out["results"]] == ["結果一"], out)
    SCRIPT[:] = [say("", call("web_search", query="xConsole")), say("找到了")]
    st, out = ask(user, "幫我搜尋 xConsole")
    check("一般使用者：有讀網頁與聯網搜尋，沒有主控台查詢、沒有執行指令", tool_names(REQS[-2]) == ["calculator", "current_time", "read_web_page", "web_search"], tool_names(REQS[-2]))
    tool_msg = [m for m in REQS[-1]["messages"] if m["role"] == "tool"][-1]["content"]
    check("  搜尋結果回給模型", "結果一" in tool_msg and st == 200 and out["steps"][0]["tool"] == "web_search", tool_msg[:200])
    SCRIPT[:] = [say("", call("read_web_page", url="http://127.0.0.1:9400/api/settings")), say("讀不到")]
    st, out = ask(user, "讀這頁")
    tool_msg = [m for m in REQS[-1]["messages"] if m["role"] == "tool"][-1]["content"]
    check("  模型叫讀網頁去敲本機：擋下並把原因回給模型", "內網或本機" in tool_msg, tool_msg)
    SCRIPT[:] = [say("", call("list_machines")), say("不能查")]
    st, out = ask(user, "列機器")
    tool_msg = [m for m in REQS[-1]["messages"] if m["role"] == "tool"][-1]["content"]
    check("  一般使用者硬叫主控台查詢：伺服器端擋下", "不能查主控台" in tool_msg, tool_msg)

    # ---- 開 Agent 模式、建資料夾
    A.save_machine({"memory_model": "discrete", "agent_enabled": True})
    admin.req("POST", "/api/node/n1/agent/folders/create", {"name": "admin-proj"})
    user.req("POST", "/api/node/n1/agent/folders/create", {"name": "u1-proj"})
    st, out = user.req("GET", "/api/assistant/tools?node=n1")
    check("工具清單：使用者只列自己的工作資料夾", st == 200 and out["folders"] == ["u1-proj"]
          and "write_file" in out["tools"] and "run_command" not in out["tools"], out)
    st, out = admin.req("GET", "/api/assistant/tools?node=n1")
    check("  管理員有執行指令、看得到所有資料夾", "run_command" in out["tools"] and set(out["folders"]) >= {"admin-proj", "u1-proj"}, out)

    # ---- 寫檔：先問 → 允許
    target = os.path.join(A.AGENT_ROOT, "u1-proj", "note.txt")
    SCRIPT[:] = [say("我來寫", call("write_file", folder="u1-proj", path="note.txt", content="會議紀錄")), say("寫好了")]
    st, out = ask(user, "幫我寫一個檔")
    check("寫檔先停下來問：回 ask（路徑、內容預覽、類別）", st == 200 and out.get("ask", {}).get("tool") == "write_file"
          and out["ask"]["kind"] == "file_write" and out["ask"]["path"] == "note.txt" and out["ask"]["preview"] == "會議紀錄", out)
    check("  還沒允許就沒寫", not os.path.exists(target))
    rid = out["run"]
    st, other = admin.req("POST", "/api/assistant/continue", {"run": rid, "allow": True})
    check("  別人不能替你回答", st == 404)
    st, out = user.req("POST", "/api/assistant/continue", {"run": rid, "allow": True})
    check("  允許之後寫好、模型接著作答", st == 200 and out["content"] == "寫好了" and open(target, encoding="utf-8").read() == "會議紀錄", out)
    st, again = user.req("POST", "/api/assistant/continue", {"run": rid, "allow": True})
    check("  同一個詢問只能回答一次", st == 404)

    # ---- 拒絕
    SCRIPT[:] = [say("", call("write_file", folder="u1-proj", path="nope.txt", content="x")), say("好，不寫")]
    st, out = ask(user, "寫 nope")
    st, out = user.req("POST", "/api/assistant/continue", {"run": out["run"], "allow": False})
    tool_msg = [m for m in REQS[-1]["messages"] if m["role"] == "tool"][-1]["content"]
    check("拒絕：沒寫、模型收到「使用者拒絕」", not os.path.exists(os.path.join(A.AGENT_ROOT, "u1-proj", "nope.txt"))
          and "使用者拒絕" in tool_msg and out["steps"][-1].get("denied"), tool_msg)

    # ---- 本次對話不再詢問同類操作
    SCRIPT[:] = [say("", call("write_file", folder="u1-proj", path="a.txt", content="1")),
                 say("", call("write_file", folder="u1-proj", path="b.txt", content="2")), say("兩個都寫了")]
    st, out = ask(user, "寫兩個")
    st, out = user.req("POST", "/api/assistant/continue", {"run": out["run"], "allow": True, "always": True})
    check("勾「不再詢問同類操作」：第二個寫檔不再問，回傳允許的類別", st == 200 and out.get("content") == "兩個都寫了"
          and out["allow"] == ["file_write"] and os.path.exists(os.path.join(A.AGENT_ROOT, "u1-proj", "b.txt")), out)
    SCRIPT[:] = [say("", call("write_file", folder="u1-proj", path="c.txt", content="3")), say("寫了")]
    st, out = ask(user, "再寫一個", tool_allow=["file_write"])
    check("  同一則對話下一次（帶 tool_allow）也不再問", st == 200 and "ask" not in out and os.path.exists(os.path.join(A.AGENT_ROOT, "u1-proj", "c.txt")), out)

    # ---- 一般使用者：別人的資料夾、執行指令
    SCRIPT[:] = [say("", call("read_file", folder="admin-proj", path="x")), say("不行")]
    st, out = ask(user, "讀管理員的")
    tool_msg = [m for m in REQS[-1]["messages"] if m["role"] == "tool"][-1]["content"]
    check("一般使用者不能讀別人的工作資料夾", "不能用「admin-proj」" in tool_msg, tool_msg)
    SCRIPT[:] = [say("", call("run_command", folder="u1-proj", command="echo hi")), say("不能")]
    st, out = ask(user, "執行")
    tool_msg = [m for m in REQS[-1]["messages"] if m["role"] == "tool"][-1]["content"]
    check("  一般使用者硬叫執行指令：不問、直接擋", "ask" not in out and "沒有run_command" in tool_msg, (out, tool_msg))

    # ---- 管理員執行指令：每條先問，寫稽核
    SCRIPT[:] = [say("", call("run_command", folder="admin-proj", command="echo hello-tools")), say("跑完了")]
    st, out = ask(admin, "跑一下")
    check("執行指令先問（整條指令給畫面看）", out.get("ask", {}).get("kind") == "command" and out["ask"]["command"] == "echo hello-tools", out)
    st, out = admin.req("POST", "/api/assistant/continue", {"run": out["run"], "allow": True})
    tool_msg = [m for m in REQS[-1]["messages"] if m["role"] == "tool"][-1]["content"]
    check("  允許之後執行、結果回給模型", st == 200 and "hello-tools" in tool_msg, tool_msg)
    st, au = admin.req("GET", "/api/admin/audit?limit=300")
    acts = [a["action"] for a in au["items"]]
    check("  稽核：執行的指令、核准、寫檔、讀網頁都有記", all(k in acts for k in ("assist.exec", "assist.approve", "assist.tool")), acts[:20])
    check("  稽核沒有搜尋金鑰", "search-key-0001" not in json.dumps(au, ensure_ascii=False))

    # ---- 硬底線：已經帶 tool_allow（執行指令不再問），危險指令照樣停下來問，允許也不會加進不再詢問
    # 危險指令用 git push --force：測試資料夾不是儲存庫，萬一真的執行也只是失敗
    SCRIPT[:] = [say("", call("run_command", folder="admin-proj", command="echo plain-ok")),
                 say("", call("run_command", folder="admin-proj", command="git push --force origin main")), say("好了")]
    st, out = ask(admin, "推上去", tool_allow=["command"])
    tool_msgs = [m["content"] for m in REQS[-1]["messages"] if m["role"] == "tool"]
    check("硬底線：一般指令照 tool_allow 直接執行，危險指令停下來問並帶原因", st == 200 and "plain-ok" in tool_msgs[-1]
          and out.get("ask", {}).get("floor") == x.cmdfloor.FORCE_PUSH, (out, tool_msgs))
    st, out = admin.req("POST", "/api/assistant/continue", {"run": out["run"], "allow": True, "always": True})
    check("  按了允許：執行完、回答結束", st == 200 and "ask" not in out, out)
    SCRIPT[:] = [say("", call("run_command", folder="admin-proj", command="git push --force-with-lease")),
                 say("", call("run_command", folder="admin-proj", command="echo after-floor")), say("好了")]
    st, out = ask(admin, "還沒設不再詢問")
    st, out = admin.req("POST", "/api/assistant/continue", {"run": out["run"], "allow": True, "always": True})
    check("  危險指令勾不再詢問也不會生效：下一條一般指令仍要問", out.get("ask", {}).get("command") == "echo after-floor"
          and "command" not in out.get("allow", []), out)
    admin.req("POST", "/api/assistant/continue", {"run": out["run"], "allow": False})
    SCRIPT[:] = [say("", call("run_command", folder="admin-proj", command="git push -f")), say("好了")]
    st, out = ask(admin, "再推一次", tool_allow=["command"])
    check("  下一次危險指令一樣要問", out.get("ask", {}).get("floor") == x.cmdfloor.FORCE_PUSH, out)
    admin.req("POST", "/api/assistant/continue", {"run": out["run"], "allow": False})
    st, au = admin.req("GET", "/api/admin/audit?limit=300")
    ex = {a["detail"]["cmd"]: a["detail"] for a in au["items"] if a["action"] == "assist.exec"}
    check("  稽核記下怎麼放行", ex.get("echo plain-ok", {}).get("approval") == "always"
          and ex.get("git push --force origin main", {}).get("approval") == "floor" and "git push -f" not in ex, ex)
    ap = [a["detail"] for a in au["items"] if a["action"] == "assist.approve" and a["detail"].get("floor")]
    check("  核准紀錄：危險指令的不再詢問記成 false", ap and all(d.get("always") is False for d in ap), ap)
    run = {"os": "linux", "admin": True, "names": {"run_command"}, "folders": ["admin-proj"], "node": "n1"}
    res = x.assist_exec(run, "run_command", {"folder": "admin-proj", "command": "git push --force"}, lambda *a, **k: None, "always")
    check("  沒有逐次核准就呼叫執行（程式繞過畫面）：直接擋", "error" in res and "逐次核准" in res["error"], res)

    batch6(admin, user)
    srv.shutdown()
    web.shutdown()
    print("\n全部通過" if OK else "\n有項目失敗")
    return 0 if OK else 1


def batch6(admin, user):
    import base64
    import io
    import zipfile
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("[Content_Types].xml", "<Types/>")
        z.writestr("word/document.xml", '<w:document xmlns:w="w"><w:body><w:p><w:r><w:t>報告裡的關鍵字</w:t></w:r></w:p></w:body></w:document>')
    with open(os.path.join(A.AGENT_ROOT, "admin-proj", "r.docx"), "wb") as fh:
        fh.write(buf.getvalue())
    SCRIPT[:] = [say("", call("read_file", folder="admin-proj", path="r.docx")), say("讀到了")]
    st, out = ask(admin, "讀報告")
    tool_msg = [m for m in REQS[-1]["messages"] if m["role"] == "tool"][-1]["content"]
    check("read_file 讀 Word：抽出文字給模型（不是「二進位檔不顯示」）", st == 200 and "報告裡的關鍵字" in tool_msg, tool_msg[:200])

    # ---- 附圖：看得懂圖的模型照帶；從最新的往回最多8張；壞的網址丟掉；模型看不懂圖就換成一句說明
    pic = "data:image/png;base64," + base64.b64encode(b"\x89PNG fake").decode()
    msg = lambda role, text, n: {"role": role, "content": [{"type": "text", "text": text}]  # noqa: E731
                                 + [{"type": "image_url", "image_url": {"url": pic}}] * n}
    hist = x.assist_history([msg("user", "舊的", 5), {"role": "assistant", "content": "好"}, msg("user", "新的", 6)], True)
    n_img = [sum(1 for p in m["content"] if p.get("type") == "image_url") if isinstance(m["content"], list) else 0 for m in hist]
    check("附圖：從最新的往回算，最多 8 張", n_img == [2, 0, 6], n_img)
    hist = x.assist_history([msg("user", "看圖", 2)], False)
    check("  模型看不懂圖：換成說明，不送圖", hist[0]["content"] == "（附了2張圖，這個模型看不懂圖）看圖", hist)
    bad = {"role": "user", "content": [{"type": "text", "text": "x"}, {"type": "image_url", "image_url": {"url": "data:image/svg+xml;base64,AAAA"}},
                                       {"type": "image_url", "image_url": {"url": "https://example.com/a.png"}}]}
    check("  只收 PNG／JPEG／WebP 的 data 網址（SVG、外部網址都丟掉）", x.assist_history([bad], True)[0]["content"] == "x")
    check("  文字截在 8000 字", len(x.assist_history([{"role": "user", "content": "字" * 9000}], True)[0]["content"]) == 8000)
    SCRIPT[:] = [say("看到了")]
    st, out = admin.req("POST", "/api/assistant", {"node": "n1", "slot": "s1", "messages": [msg("user", "這張圖是什麼", 1)]})
    sent = REQS[-1]["messages"][-1]["content"]
    check("  本機欄位看不懂圖（假機器沒標看圖）：照樣作答，圖換成說明", st == 200 and isinstance(sent, str) and "看不懂圖" in sent, sent)

    # ---- 第三方API也能用工具
    seen = []

    def fake_mcj(m, req):
        seen.append((m, req))
        return 200, (SCRIPT.pop(0) if SCRIPT else say("第三方回答"))
    real = x.model_call_json
    x.model_call_json = fake_mcj
    try:
        st, out = admin.req("POST", "/api/providers/save", {"name": "假第三方", "base_url": "http://127.0.0.1:9/v1", "api_key": "sk-test-0001",
                                                           "default_model": "gpt-test"})
        pid = (out.get("provider") or {}).get("id", "")
        body = {"provider": pid, "model": "gpt-other", "messages": [msg("user", "幾點了", 1)], "think": True,
                "sampling": {"temperature": 0.3, "top_k": 20}}
        st, out = user.req("POST", "/api/assistant", body)
        check("第三方API的工具對話只有管理員能用", st == 403, out)
        st, out = admin.req("POST", "/api/assistant", {**body, "provider": "0" * 12})
        check("  沒有這筆第三方API → 404", st == 404, out)
        st, out = admin.req("POST", "/api/assistant", {**body, "model": "bad model name!"})
        check("  模型名稱格式不對 → 400", st == 400, out)
        SCRIPT[:] = [say("", call("current_time")), say("現在三點")]
        st, out = admin.req("POST", "/api/assistant", body)
        m0, r0 = seen[-2] if len(seen) >= 2 else ({}, {})
        check("  管理員：用選的模型、呼叫工具、回答", st == 200 and out.get("content") == "現在三點" and out["steps"][0]["tool"] == "current_time"
              and m0.get("kind") == "provider" and m0.get("id") == pid and m0.get("model") == "gpt-other", (st, out, m0))
        check("  不送 llama.cpp 專用參數（思考開關、top_k）", "chat_template_kwargs" not in r0 and "top_k" not in r0 and r0.get("temperature") == 0.3, r0)
        asked = [m for m in r0.get("messages", []) if m["role"] == "user" and isinstance(m["content"], list)]
        imgs = [p for p in (asked[0]["content"] if asked else []) if p.get("type") == "image_url"]
        check("  使用者附的圖照送給第三方", len(imgs) == 1, r0.get("messages", []))
        check("  沒有工作資料夾：檔案工具不給", not {"read_file", "write_file", "run_command"} & {t["function"]["name"] for t in r0.get("tools") or []},
              [t["function"]["name"] for t in r0.get("tools") or []])
        st, au = admin.req("GET", "/api/admin/audit?limit=50")
        hit = [a for a in au.get("items", []) if a["action"] == "assist" and a.get("target") == f"provider/{pid}"]
        check("  稽核記的是哪一筆第三方API", hit, [a["action"] + ":" + str(a.get("target")) for a in au.get("items", [])[:8]])
    finally:
        x.model_call_json = real

    # ---- 語音輸入：只有桌面版應用程式的視窗能叫出這台的聽寫
    st, out = admin.req("POST", "/api/desktop/dictation", {})
    check("一般網頁不能叫出主控台那台的聽寫", st == 403, out)
    st, me = admin.req("GET", "/api/me")
    check("  /api/me 只有應用程式視窗才回作業系統", st == 200 and "host_os" not in me and me.get("app_window") is False, me)
    check("  作業系統判斷", x.host_os() in ("windows", "mac", "linux"))

    # ---- 開新視窗的連結：只有桌面版應用程式的視窗能叫這台的瀏覽器打開
    st, out = admin.req("POST", "/api/desktop/open-url", {"url": "https://example.com/"})
    check("一般網頁不能叫主控台那台開瀏覽器", st == 403, out)
    opened = []
    import webbrowser
    real_open = webbrowser.open
    webbrowser.open = lambda u: opened.append(u) or True
    try:
        for bad in ("file:///etc/passwd", "javascript:alert(1)", "http://a b", "https://x\n", "", "http://" + "a" * 2100):
            check(f"  網址擋下：{bad[:24]!r}", x.open_in_browser(bad)[0] == 400)
        check("  http與https照開", [x.open_in_browser(u)[0] for u in ("http://127.0.0.1:8188/", "https://comfy.org/download")] == [200, 200]
              and opened == ["http://127.0.0.1:8188/", "https://comfy.org/download"], opened)
    finally:
        webbrowser.open = real_open


if __name__ == "__main__":
    sys.exit(main())
