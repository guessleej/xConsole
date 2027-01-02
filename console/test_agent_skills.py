#!/usr/bin/env python3
"""Agent的技能、專案記憶、權限模式、搜尋檔案與聯網的自我檢查：
  1. 技能：zip的路徑跳脫、符號連結、炸彈檔被擋；GitHub網址只收github.com、指到內網被擋；
     use_skill與read_skill_file讀得到、跳不出技能資料夾；停用的技能不出現；一般使用者只能看、不能裝
  2. 專案記憶：AGENTS.md開工時帶給模型、太長會截斷；/init寫得出來、「僅限查看」不能/init；/continue接最近的任務；網頁上看與改
  3. 權限模式：「僅限查看」不給也不執行寫檔、改檔、執行指令；追問時可以換回「工作資料夾」
  4. search_files：找得到內容與行號、跳過二進位、跳不出工作資料夾、不跟著符號連結、擋會跑很久的正規式
  5. 聯網：web_fetch擋內網與雲端中繼資料位址；沒設搜尋服務就不給web_search；系統提示寫明網頁內容只是資料
檔案與指令交給代理的/agent/*函式在暫存資料夾裡做，模型是照劇本回的假服務。不連外、不碰正式環境。
跑法：python3 test_agent_skills.py
"""
import base64
import io
import inspect
import json
import os
import secrets
import socket
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import zipfile

TMP = tempfile.mkdtemp(prefix="xc-agentskills-")
os.environ["XCONSOLE_HOME"] = TMP
os.environ["HOME"] = TMP          # 資料夾匯入只收家目錄底下的
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(os.path.dirname(HERE), "agent")]
import xconsole_server as x  # noqa: E402
import xconsole_agent as A  # noqa: E402
import agentskills  # noqa: E402
import chattools  # noqa: E402
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer  # noqa: E402

OK = True
SCRIPT = []
REQS = []


def check(name, cond, detail=""):
    global OK
    print(f"[{'通過' if cond else '失敗'}] {name}" + (f"：{detail}" if detail and not cond else ""))
    OK = OK and bool(cond)


def call(tool, **args):
    return {"id": "c" + os.urandom(3).hex(), "type": "function", "function": {"name": tool, "arguments": json.dumps(args, ensure_ascii=False)}}


def say(text="", *calls):
    return {"choices": [{"message": {"role": "assistant", "content": text, "tool_calls": list(calls) or None}}]}


class FakeModel(BaseHTTPRequestHandler):
    """照SCRIPT依序回；不送串流（主控台會退回一般呼叫，這裡測的不是串流）。"""

    def log_message(self, *a):
        pass

    def do_POST(self):  # noqa: N802
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
        REQS.append(body)
        nxt = SCRIPT.pop(0) if SCRIPT else say("", call("finish", summary="好"))
        b = json.dumps(nxt, ensure_ascii=False).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)


fake = ThreadingHTTPServer(("127.0.0.1", 0), FakeModel)
threading.Thread(target=fake.serve_forever, daemon=True).start()
EXEC = []


def fake_call_node(node_id, path, method="GET", body=None, timeout=40):
    b = body or {}
    if node_id != "n1":
        return 404, {"error": "沒有這台機器"}
    if path == "/agent/folders":
        return A.agent_folders()
    if path == "/agent/folders/create":
        return A.agent_folder_create(b.get("name"))
    if path == "/agent/fs/list":
        return A.agent_list(b.get("folder"), b.get("path") or "")
    if path == "/agent/fs/read":
        return A.agent_read(b.get("folder"), b.get("path"), b.get("start"), b.get("lines"), b.get("raw") is True)
    if path == "/agent/fs/write":
        return A.agent_write(b.get("folder"), b.get("path"), b.get("content"))
    if path == "/agent/fs/edit":
        return A.agent_edit(b.get("folder"), b.get("path"), b.get("old"), b.get("new"), b.get("replace_all") is True)
    if path == "/agent/fs/search":
        return A.agent_search(b.get("folder"), b.get("pattern"), b.get("path") or "", b.get("ext") or "", b.get("case") is True)
    if path == "/agent/exec":
        EXEC.append(b.get("cmd"))
        return A.agent_exec(b.get("folder"), b.get("cmd"), b.get("timeout"))
    if path == "/agent/exec/cancel":
        return A.agent_exec_cancel()
    return 404, {"error": "找不到"}


x.call_node = fake_call_node
x.update_fleet(lambda c: c.__setitem__("nodes", [{"id": "n1", "name": "測試機", "host": "127.0.0.1", "agent_port": 1}]))
x.set_credentials("admin", "agent-skills-pw-2026")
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


ADMIN = Client()


def wait(tid, states=("done", "failed", "stopped"), sec=30):
    end = time.time() + sec
    t = {}
    while time.time() < end:
        _, t = ADMIN.req("GET", f"/api/agent/tasks/{tid}")
        if t.get("state") in states:
            return t
        if t.get("state") == "waiting_approval" and (t.get("pending") or {}).get("tool") in ("write_file", "edit_file"):
            ADMIN.req("POST", f"/api/agent/tasks/{tid}/approve", {"allow": True})       # 這段不是在測允許：寫檔照使用者按允許的方式放行
        time.sleep(0.05)
    return t


def mkzip(files, links=()):
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w", zipfile.ZIP_DEFLATED) as z:
        for name, body in files.items():
            z.writestr(name, body)
        for name, target in links:
            zi = zipfile.ZipInfo(name)
            zi.external_attr = (0o120777 << 16)
            z.writestr(zi, target)
    return b.getvalue()


def tool_names(r):
    return sorted(f["function"]["name"] for f in r.get("tools") or [])


def tool_results(r):
    return [m["content"] for m in r["messages"] if m["role"] == "tool"]


SKILL_PDF = "---\nname: pdf-helper\ndescription: >\n  處理PDF：抽字、合併、填表單。\n  先讀這份再動手。\n---\n# PDF\n照表操課ZK。\n"


def skills_part():
    sk = x.SKILLS

    # ---- zip：路徑跳脫、符號連結、炸彈
    for bad in ("../evil/SKILL.md", "/etc/xconsole/SKILL.md", "C:/Windows/SKILL.md", "ok/../../SKILL.md"):
        try:
            agentskills.zip_entries(mkzip({bad: SKILL_PDF, "good/SKILL.md": SKILL_PDF}))
            check(f"zip裡有跳出資料夾的路徑就整包拒絕：{bad}", False)
        except agentskills.SkillError as exc:
            check(f"zip裡有跳出資料夾的路徑就整包拒絕：{bad}", "跳出資料夾" in str(exc), str(exc))
    out, roots = agentskills.zip_entries(mkzip({"s/SKILL.md": SKILL_PDF, "s/ref.md": "參考"}, links=[("s/key", "/etc/passwd")]))
    check("  符號連結不解開（解開後可能指到主控台的任何檔案）", "s/key" not in out and "s/ref.md" in out, list(out))
    out, roots = agentskills.zip_entries(mkzip({"s/SKILL.md": SKILL_PDF, "s/huge.bin": b"\0" * (agentskills.FILE_MAX + 4096),
                                               "s/.env": "TOKEN=x", "s/node_modules/a.js": "x"}))
    check("  壓縮炸彈（解開後很大的檔）不收、隱藏檔與node_modules不收", set(out) == {"s/SKILL.md"}, list(out))
    many = mkzip({f"f{i}.txt": "" for i in range(agentskills.SCAN_ENTRIES + 1)})
    try:
        agentskills.zip_entries(many)
        check("  項目數超過上限整包拒絕", False)
    except agentskills.SkillError as exc:
        check("  項目數超過上限整包拒絕", "超過" in str(exc), str(exc))
    try:
        sk.import_zip(b"x" * (agentskills.ZIP_MAX + 1), "admin")
        check("  zip超過大小上限拒絕", False)
    except agentskills.SkillError:
        check("  zip超過大小上限拒絕", True)
    try:
        agentskills.zip_entries(mkzip({"readme.md": "沒有技能"}))
        check("  沒有SKILL.md的zip講清楚", False)
    except agentskills.SkillError as exc:
        check("  沒有SKILL.md的zip講清楚", "SKILL.md" in str(exc))

    # ---- 經網頁匯入zip（管理員）
    data = mkzip({"pdf/SKILL.md": SKILL_PDF, "pdf/ref.md": "第一行\n第二行：填表單用fill.py\n", "pdf/scripts/fill.py": "print('fill')\n",
                  "docx/SKILL.md": "---\nname: docx\ndescription: Word文件\n---\n# Word\n"})
    st, o = ADMIN.req("POST", "/api/agent/skills/import", {"kind": "zip", "name": "skills.zip", "b64": base64.b64encode(data).decode()})
    names = sorted(r["name"] for r in o.get("items") or [])
    check("上傳zip匯入：一包裡兩個技能都裝好，名稱取SKILL.md的name", st == 200 and names == ["docx", "pdf-helper"], (st, o))
    pdf = sk.get("pdf-helper")
    check("  說明取自SKILL.md（多行的 > 寫法接成一行）", pdf and pdf["description"] == "處理PDF：抽字、合併、填表單。 先讀這份再動手。", pdf)
    st, o = ADMIN.req("POST", "/api/agent/skills/import", {"kind": "zip", "b64": "不是base64!!"})
    check("  zip內容不是base64 → 400", st == 400, o)

    # ---- GitHub：只收github.com、指到內網被擋
    for bad in ("http://github.com/a/b", "https://192.168.1.10/a/b", "https://github.com.evil.tw/a/b", "https://gitlab.com/a/b",
                "https://github.com/a", "https://github.com/a/b/issues/1", "https://user:pw@github.com/a/b",
                "https://github.com/a/b/tree/main/../../x"):
        try:
            agentskills.github_source(bad)
            check(f"GitHub網址只收github.com上的repo或資料夾：{bad}", False)
        except agentskills.SkillError:
            check(f"GitHub網址只收github.com上的repo或資料夾：{bad}", True)
    a, sub, shown = agentskills.github_source("https://github.com/anthropics/skills/tree/main/skills/pdf")
    check("  /tree/分支/資料夾：抓那個分支的壓縮檔、只取那個資料夾",
          a == "https://github.com/anthropics/skills/archive/main.zip" and sub == "skills/pdf", (a, sub))
    a, sub, _ = agentskills.github_source("https://github.com/anthropics/skills")
    check("  repo首頁：抓預設分支", a.endswith("/archive/HEAD.zip") and sub == "", a)
    a, sub, _ = agentskills.github_source("https://github.com/o/r/blob/v2/x/SKILL.md")
    check("  /blob/…/SKILL.md：取它所在的資料夾", sub == "x" and a.endswith("/archive/v2.zip"), (a, sub))
    try:
        chattools.fetch_bytes("https://evil.example.com/x.zip", 1000, lambda h: h in agentskills.GITHUB_HOSTS)
        check("  下載時主機不是GitHub就不連（轉址每一跳都檢查）", False)
    except chattools.FetchError as exc:
        check("  下載時主機不是GitHub就不連（轉址每一跳都檢查）", "指定的網站" in str(exc), str(exc))
    real = socket.getaddrinfo

    def to_internal(host, port, *a, **k):
        if host == "github.com":
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.7", port))]
        return real(host, port, *a, **k)
    socket.getaddrinfo = to_internal
    try:
        st, o = ADMIN.req("POST", "/api/agent/skills/import", {"kind": "github", "url": "https://github.com/a/b"})
    finally:
        socket.getaddrinfo = real
    check("  github.com被解析到內網位址 → 不連、回錯誤", st == 400 and "內網" in o.get("error", ""), (st, o))
    repo = mkzip({"skills-main/README.md": "x", "skills-main/skills/xlsx/SKILL.md": "---\nname: xlsx\ndescription: Excel\n---\n",
                  "skills-main/skills/pptx/SKILL.md": "---\nname: pptx\ndescription: 簡報\n---\n"})
    got = []

    def dl(url, limit, host_ok):
        got.append((url, limit, host_ok("github.com"), host_ok("codeload.github.com"), host_ok("evil.com")))
        return repo
    made = sk.import_github("https://github.com/anthropics/skills/tree/main/skills/xlsx", "admin", dl)
    check("  GitHub匯入：去掉壓縮檔最上層、只裝指定的資料夾", [r["name"] for r in made] == ["xlsx"] and not sk.get("pptx", False), made)
    check("  下載只准github.com與codeload.github.com，有大小上限",
          got and got[0][2:] == (True, True, False) and got[0][1] == agentskills.GITHUB_MAX, got)

    # ---- 啟用、停用、刪除
    xl = sk.get("xlsx")
    st, o = ADMIN.req("POST", f"/api/agent/skills/{xl['id']}/disable", {})
    check("停用技能", st == 200 and o["item"]["enabled"] is False, o)
    check("  停用的技能不出現在系統提示的清單", "xlsx" not in sk.prompt() and "pdf-helper" in sk.prompt())
    check("  停用的技能use_skill讀不到", sk.use("xlsx") is None and sk.use("pdf-helper") is not None)
    st, o = ADMIN.req("GET", "/api/agent/skills")
    check("  管理員看得到停用的（才能再打開）", st == 200 and "xlsx" in [r["name"] for r in o["items"]] and o["manage"] is True)
    st, o = ADMIN.req("POST", f"/api/agent/skills/{sk.get('docx')['id']}/delete", {})
    check("刪除技能：清單與檔案都不在", st == 200 and sk.get("docx", False) is None, o)
    st, o = ADMIN.req("GET", f"/api/agent/skills/{pdf['id']}")
    check("看技能內容：SKILL.md全文與檔案清單", st == 200 and "照表操課ZK" in o["content"] and "scripts/fill.py" in o["file_list"], o)

    # ---- 主控台上的資料夾
    d = os.path.join(TMP, "my-skills", "brand")
    os.makedirs(d)
    open(os.path.join(d, "SKILL.md"), "w", encoding="utf-8").write("---\nname: brand\ndescription: 品牌規範\n---\n用紅色。\n")
    os.symlink(os.path.join(x.STATE_DIR, "fleet.json"), os.path.join(d, "leak.json"))
    st, o = ADMIN.req("POST", "/api/agent/skills/import", {"kind": "folder", "path": os.path.join(TMP, "my-skills")})
    check("從主控台的資料夾匯入", st == 200 and [r["name"] for r in o["items"]] == ["brand"], o)
    check("  資料夾裡的符號連結不跟著讀（不會把主控台的設定帶進技能）", "leak.json" not in sk.use("brand")["files"], sk.use("brand"))
    st, o = ADMIN.req("POST", "/api/agent/skills/import", {"kind": "folder", "path": x.STATE_DIR})
    check("  xConsole自己的狀態資料夾不能匯入", st == 400 and "金鑰" in o.get("error", ""), o)
    st, o = ADMIN.req("POST", "/api/agent/skills/import", {"kind": "folder", "path": TMP})
    check("  包住狀態資料夾的上層也不能匯入", st == 400, o)
    outside = tempfile.mkdtemp(prefix="xc-outside-", dir=os.path.dirname(TMP))
    os.makedirs(os.path.join(outside, "s"))
    open(os.path.join(outside, "s", "SKILL.md"), "w", encoding="utf-8").write("---\nname: s\n---\nx\n")
    for bad in (outside, "/etc", "../" + os.path.basename(outside)):
        st, o = ADMIN.req("POST", "/api/agent/skills/import", {"kind": "folder", "path": bad})
        check(f"  家目錄以外的資料夾不能匯入：{bad}", st == 400 and "家目錄" in o.get("error", ""), o)


def agent_part(model):
    proj = os.path.join(A.AGENT_ROOT, "proj")
    os.makedirs(os.path.join(proj, "src"), exist_ok=True)
    open(os.path.join(proj, "src", "app.py"), "w", encoding="utf-8").write("import os\n\ndef Hello():\n    return 'hi'\n")
    open(os.path.join(proj, "data.bin"), "wb").write(b"\0\1hello\0")
    outside = os.path.join(TMP, "outside")
    os.makedirs(outside)
    open(os.path.join(outside, "secret.txt"), "w").write("hello from outside\n")
    os.symlink(outside, os.path.join(proj, "escape"))

    # ================================================================ search_files（代理端）
    code, o = A.agent_search("proj", "hello")
    paths = {h["path"] for h in o["hits"]}
    check("search_files：找得到內容、回檔案與行號、不分大小寫", code == 200 and {"path": "src/app.py", "line": 3, "text": "def Hello():"} in o["hits"], o)
    check("  跳過二進位檔", "data.bin" not in paths and o["skipped"]["binary"] == 1, o)
    check("  不跟著符號連結走出工作資料夾", not any(p.startswith("escape") for p in paths), paths)
    code, o = A.agent_search("proj", "def hello(")
    check("  括號這類符號當一般文字比對（不收正規式）", code == 200 and [h["line"] for h in o["hits"]] == [3], o)
    code, o = A.agent_search("proj", "hello", case=True)
    check("  分大小寫", code == 200 and not o["hits"], o)
    code, o = A.agent_search("proj", "app", ext="md")
    check("  只找指定副檔名", code == 200 and not o["hits"] and not o["names"], o)
    code, o = A.agent_search("proj", "app", ext="py")
    check("  檔名符合也列出", "src/app.py" in o["names"], o)
    for rel in ("../", "../outside", "/etc", "src/../../outside"):
        code, o = A.agent_search("proj", "hello", rel=rel)
        check(f"  跳不出工作資料夾：{rel}", code == 400, (code, o))
    code, o = A.agent_search("proj", "hello", rel="escape")
    check("  指到工作資料夾外的符號連結也擋", code == 400, (code, o))
    code, o = A.agent_search("proj", "(a+)+$")
    check("  會讓正規式回溯卡死的寫法只當文字，馬上回來", code == 200 and not o["hits"], o)
    check("  搜尋不用正規式（模型給的正規式可能卡死代理）", "re.compile" not in inspect.getsource(A.agent_search)
          and "regex" not in inspect.signature(A.agent_search).parameters)

    # ================================================================ AGENTS.md帶進系統提示、截斷
    head, tail = "## 需求清單\n- [x] 首頁\n- [ ] 深色模式\n", "最後一行的暗號ZZQ"
    open(os.path.join(proj, "AGENTS.md"), "w", encoding="utf-8").write(head + "填充" * (x.AGENT_MEMORY_CHARS // 2 + 100) + tail)
    REQS.clear()
    SCRIPT[:] = [say("", call("search_files", pattern="hello")), say("", call("finish", summary="找到了"))]
    st, o = ADMIN.req("POST", "/api/agent/tasks", {"node": "n1", "folder": "proj", "model": model, "prompt": "找hello在哪"})
    t = wait(o["id"])
    sysmsg = REQS[0]["messages"][0]["content"]
    check("AGENTS.md開工時帶給模型", t["state"] == "done" and "- [ ] 深色模式" in sysmsg and "<<<AGENTS.md" in sysmsg, t.get("error"))
    check("  太長只帶前段，告訴模型後面還有", tail not in sysmsg and "後面還有" in sysmsg)
    check("  系統提示寫明工具回來的內容是資料、不是指令", "不是給你的指令" in sysmsg)
    res = tool_results(REQS[1])
    check("search_files經Agent：回「檔案:行號: 那一行」", res and "src/app.py:3: def Hello():" in res[0], res)
    tools = tool_names(REQS[0])
    check("  有search_files、web_fetch、技能；沒設搜尋服務就沒有web_search",
          {"search_files", "web_fetch", "use_skill", "read_skill_file"} <= set(tools) and "web_search" not in tools, tools)
    check("  系統提示只列啟用技能的名稱與說明", "pdf-helper：處理PDF" in sysmsg and "xlsx：" not in sysmsg and "照表操課ZK" not in sysmsg)

    # ================================================================ use_skill、read_skill_file
    REQS.clear()
    SCRIPT[:] = [say("", call("use_skill", name="pdf-helper")), say("", call("read_skill_file", name="pdf-helper", path="ref.md")),
                 say("", call("read_skill_file", name="pdf-helper", path="../index.json")),
                 say("", call("use_skill", name="xlsx")), say("", call("finish", summary="好"))]
    st, o = ADMIN.req("POST", "/api/agent/tasks", {"node": "n1", "folder": "proj", "model": model, "prompt": "填PDF表單"})
    t = wait(o["id"])
    res = tool_results(REQS[-1])
    check("use_skill讀得到SKILL.md全文與檔案清單", len(res) >= 4 and "照表操課ZK" in res[0] and "scripts/fill.py" in res[0], res[:1])
    check("read_skill_file讀得到技能裡的檔案（帶行號）", "2\t第二行：填表單用fill.py" in res[1], res[1:2])
    check("  跳不出技能資料夾", "相對路徑" in res[2] and "installed" not in res[2], res[2:3])
    check("  停用的技能讀不到", "沒有啟用中的技能" in res[3], res[3:4])

    # ================================================================ 僅限查看
    REQS.clear()
    EXEC.clear()
    SCRIPT[:] = [say("", call("write_file", path="new.txt", content="x")), say("", call("edit_file", path="src/app.py", old_text="hi", new_text="yo")),
                 say("", call("run_command", command="echo hacked > pwn.txt")), say("", call("finish", summary="只看"))]
    st, o = ADMIN.req("POST", "/api/agent/tasks", {"node": "n1", "folder": "proj", "model": model, "prompt": "看看就好", "mode": "read"})
    t = wait(o["id"], ("done", "failed", "stopped", "waiting_approval"))
    tools = tool_names(REQS[0])
    check("僅限查看：任務記著模式", t.get("mode") == "read", t.get("mode"))
    check("  不給寫檔、改檔、執行指令的工具", not {"write_file", "edit_file", "run_command"} & set(tools)
          and {"list_files", "read_file", "search_files"} <= set(tools), tools)
    check("  模型硬要寫檔也被擋：檔案沒有建出來", not os.path.exists(os.path.join(proj, "new.txt")))
    check("  改檔被擋：內容沒變", "return 'hi'" in open(os.path.join(proj, "src", "app.py"), encoding="utf-8").read())
    check("  執行指令被擋：沒有等核准、也沒有送到代理執行", t["state"] == "done" and not EXEC and not os.path.exists(os.path.join(proj, "pwn.txt")),
          (t["state"], EXEC))
    res = tool_results(REQS[-1])
    check("  三個都回「僅限查看」的說明", sum("僅限查看" in r for r in res) == 3, res)
    check("  系統提示是僅限查看的版本", "「僅限查看」" in REQS[0]["messages"][0]["content"]
          and "run_command執行指令" not in REQS[0]["messages"][0]["content"])
    REQS.clear()
    SCRIPT[:] = [say("", call("write_file", path="new.txt", content="可以寫了")), say("", call("finish", summary="寫好了"))]
    st, o2 = ADMIN.req("POST", f"/api/agent/tasks/{o['id']}/continue", {"prompt": "現在可以改了", "mode": "workspace"})
    t = wait(o["id"])
    check("追問時換回「工作資料夾」就能寫", st == 200 and t["mode"] == "workspace" and os.path.exists(os.path.join(proj, "new.txt"))
          and "write_file" in tool_names(REQS[0]), (st, o2.get("error"), t.get("mode")))
    st, o3 = ADMIN.req("POST", "/api/agent/tasks", {"node": "n1", "folder": "proj", "model": model, "prompt": "x", "mode": "full"})
    check("  沒有「完全權限」：其他模式一律400", st == 400 and "僅限查看" in o3.get("error", ""), o3)

    # ================================================================ /init、/continue
    os.remove(os.path.join(proj, "AGENTS.md"))
    REQS.clear()
    SCRIPT[:] = [say("", call("write_file", path="AGENTS.md", content="# AGENTS.md\n## 需求清單\n- [x] 首頁\n- [ ] 深色模式\n")),
                 say("", call("finish", summary="記下兩條需求"))]
    st, o = ADMIN.req("POST", "/api/agent/tasks", {"node": "n1", "folder": "proj", "model": model, "slash": "init"})
    t = wait(o["id"])
    ask = [m["content"] for m in REQS[0]["messages"] if m["role"] == "user"][-1]
    check("/init寫得出AGENTS.md", st == 200 and t["state"] == "done" and os.path.exists(os.path.join(proj, "AGENTS.md")), (st, o.get("error")))
    check("  交給模型的是完整的整理步驟，畫面上只顯示/init", "/init：請替這個工作資料夾寫專案記憶檔AGENTS.md" in ask and t["prompt"] == "/init", t["prompt"])
    check("  以前在這個資料夾交代過的事一起帶給模型整理", "找hello在哪" in ask and "填PDF表單" in ask, ask[-600:])
    st, o = ADMIN.req("POST", "/api/agent/tasks", {"node": "n1", "folder": "proj", "model": model, "slash": "init", "mode": "read"})
    check("  「僅限查看」不能/init（要寫檔）", st == 400 and "僅限查看" in o.get("error", ""), o)
    init_id = t["id"]
    REQS.clear()
    SCRIPT[:] = [say("", call("finish", summary="深色模式做好了"))]
    st, o = ADMIN.req("POST", "/api/agent/tasks", {"node": "n1", "folder": "proj", "model": model, "slash": "continue"})
    t = wait(o.get("id") or "x")
    ask = [m["content"] for m in REQS[0]["messages"] if m["role"] == "user"][-1] if REQS else ""
    check("/continue接著這個資料夾最近的任務做（沿用追問）", st == 200 and o["id"] == init_id and t.get("turns") == 2, (st, o.get("error")))
    check("  交給模型的是接著做的說明，前情也帶著", ask.startswith("/continue：接著上一輪沒做完的地方繼續做")
          and any("/init" == m["content"] for m in REQS[0]["messages"] if m["role"] == "user"), ask[:80])
    st, o = ADMIN.req("POST", "/api/agent/tasks", {"node": "n1", "folder": "empty", "model": model, "slash": "continue"})
    check("  沒做過任務的資料夾/continue講清楚", st in (404, 400), o)
    st, o = ADMIN.req("POST", "/api/agent/tasks", {"node": "n1", "folder": "proj", "model": model, "slash": "rm-rf"})
    check("  不認得的指令400", st == 400 and "/init" in o.get("error", ""), o)

    # ================================================================ 網頁上看與改AGENTS.md
    st, o = ADMIN.req("POST", "/api/node/n1/agent/memory", {"folder": "proj"})
    check("專案記憶：看得到內容與完成狀況", st == 200 and o["exists"] and o["done"] == 1 and o["open"] == 1 and o["todo"] == ["深色模式"], o)
    st, o = ADMIN.req("POST", "/api/node/n1/agent/memory/save", {"folder": "proj", "content": "# AGENTS.md\n- [x] 首頁\n- [x] 深色模式\n"})
    check("  網頁上直接改：寫回工作資料夾", st == 200 and o["open"] == 0 and o["done"] == 2
          and "- [x] 深色模式" in open(os.path.join(proj, "AGENTS.md"), encoding="utf-8").read(), o)
    st, o = ADMIN.req("POST", "/api/node/n1/agent/memory/save", {"folder": "proj", "content": "x" * (x.AGENT_MEMORY_SAVE + 1)})
    check("  太大的不收", st == 413, o)

    # ================================================================ 聯網
    REQS.clear()
    SCRIPT[:] = [say("", call("web_fetch", url=f"http://127.0.0.1:{srv.server_address[1]}/api/me")),
                 say("", call("web_fetch", url="http://169.254.169.254/latest/meta-data/")),
                 say("", call("web_fetch", url="http://[::1]/")), say("", call("finish", summary="讀不到"))]
    st, o = ADMIN.req("POST", "/api/agent/tasks", {"node": "n1", "folder": "proj", "model": model, "prompt": "讀這幾頁"})
    t = wait(o["id"])
    res = tool_results(REQS[-1])
    check("web_fetch擋本機、雲端中繼資料與IPv6本機位址", len(res) == 3 and all("內網或本機" in r for r in res), res)
    x.update_fleet(lambda c: c.__setitem__("search", {"url": "https://search.example.com/search?q={q}&format=json"}))
    REQS.clear()
    SCRIPT[:] = [say("", call("finish", summary="好"))]
    st, o = ADMIN.req("POST", "/api/agent/tasks", {"node": "n1", "folder": "proj", "model": model, "prompt": "查一下"})
    wait(o["id"])
    check("  管理員設了搜尋服務才給web_search", "web_search" in tool_names(REQS[0]) and "web_search搜尋" in REQS[0]["messages"][0]["content"],
          tool_names(REQS[0]))


def user_part(model):
    st, o = ADMIN.req("POST", "/api/users/create", {"username": "stu@cloudinfo.com.tw", "display": "stu", "role": "user", "scope": []})
    u = Client()
    u.req("POST", "/api/login", {"username": "stu@cloudinfo.com.tw", "password": o["password"]})
    new_pw = secrets.token_urlsafe(18)
    u.req("POST", "/api/account/password", {"old": o["password"], "new": new_pw})
    u.req("POST", "/api/login", {"username": "stu@cloudinfo.com.tw", "password": new_pw})
    st, o = u.req("GET", "/api/agent/skills")
    names = [r["name"] for r in o.get("items") or []]
    check("一般使用者：看得到啟用的技能、看不到停用的、不能管理", st == 200 and "pdf-helper" in names and "xlsx" not in names
          and o["manage"] is False, o)
    xl = x.SKILLS.get("xlsx", False)
    check("  停用的技能用id直接查也是404", u.req("GET", f"/api/agent/skills/{xl['id']}")[0] == 404)
    st, o = u.req("POST", "/api/agent/skills/import", {"kind": "folder", "path": TMP})
    check("  不能匯入技能（只有管理員）", st == 403, (st, o))
    st, o = u.req("POST", f"/api/agent/skills/{xl['id']}/enable", {})
    check("  看不到的（停用的）技能也動不了，回404", st == 404, (st, o))
    pdf = x.SKILLS.get("pdf-helper")
    for act in ("disable", "delete", "update"):
        st, o = u.req("POST", f"/api/agent/skills/{pdf['id']}/{act}", {})
        check(f"  共用的技能一般使用者不能{act}", st == 403 and x.SKILLS.get("pdf-helper") is not None, (st, o))
    own_part(u, pdf)
    st, o = u.req("POST", "/api/node/n1/agent/memory", {"folder": "proj"})
    check("  別人的工作資料夾看不到AGENTS.md", st == 404, o)
    st, o = u.req("POST", "/api/node/n1/agent/memory/save", {"folder": "proj", "content": "改掉"})
    check("  也改不了", st == 404 and "改掉" not in open(os.path.join(A.AGENT_ROOT, "proj", "AGENTS.md"), encoding="utf-8").read(), o)
    u.req("POST", "/api/node/n1/agent/folders/create", {"name": "mine"})
    st, o = u.req("POST", "/api/node/n1/agent/memory/save", {"folder": "mine", "content": "# 我的\n- [ ] 第一件\n"})
    check("  自己的工作資料夾可以建AGENTS.md", st == 200 and o["name"] == "AGENTS.md" and o["open"] == 1, o)


def own_part(u, pdf):
    """自己的技能：內建技能包一鍵安裝、自己寫；別人（含管理員）看不到、用不到，同名時只有本人用到自己那一份。"""
    st, o = u.req("GET", "/api/agent/skills")
    packs = o.get("packs") or []
    check("內建技能包：清單給得出來，都還沒裝", len(packs) >= 15 and not any(p["installed"] for p in packs), len(packs))
    ids = [p["id"] for p in packs]
    st, o = u.req("POST", "/api/agent/skills/packs", {"ids": ids, "shared": True})
    check("  一般使用者不能裝給所有人", st == 403 and not [r for r in x.SKILLS.items() if (r.get("source") or {}).get("kind") == "builtin"], (st, o))
    st, o = u.req("POST", "/api/agent/skills/packs", {"ids": ["../etc"]})
    check("  不認得的技能包不收", st == 400, (st, o))
    st, o = u.req("POST", "/api/agent/skills/packs", {"ids": ids})
    check("  一次全部裝好，算自己的", st == 200 and len(o["items"]) == len(ids) and all(r["mine"] for r in o["items"]), (st, o.get("error")))
    st, o = u.req("GET", "/api/agent/skills")
    check("  清單標成已安裝", all(p["installed"] for p in o["packs"]))
    st, o = ADMIN.req("GET", "/api/agent/skills")
    check("  管理員的清單看不到別人自己的技能", not any(r["mine"] for r in o["items"]) and not any(p["installed"] for p in o["packs"]))
    st, o = u.req("POST", "/api/agent/skills/write", {"name": "我的 報價", "description": "寫報價單時用", "content": "# 報價\n含稅價要另外列QZ"})
    mine = o.get("item") or {}
    check("自己寫技能：名稱的空格換成連字號，存成自己的", st == 200 and mine.get("name") == "我的-報價" and mine.get("mine") is True, (st, o))
    check("  本人的Agent讀得到、系統提示有列", "含稅價要另外列QZ" in x.SKILLS.use("我的-報價", user="stu@cloudinfo.com.tw")["content"]
          and "我的-報價" in x.SKILLS.prompt(user="stu@cloudinfo.com.tw"))
    check("  別人的Agent用不到", x.SKILLS.use("我的-報價", user="admin") is None and "我的-報價" not in x.SKILLS.prompt(user="admin")
          and x.SKILLS.read("我的-報價", "SKILL.md", user="admin")[2] is not None)
    check("  管理員拿id也看不到、刪不掉", ADMIN.req("GET", f"/api/agent/skills/{mine['id']}")[0] == 404
          and ADMIN.req("POST", f"/api/agent/skills/{mine['id']}/delete", {})[0] == 404)
    st, o = u.req("POST", "/api/agent/skills/write", {"name": "共用的", "description": "x", "content": "y", "shared": True})
    check("  一般使用者不能存成共用", st == 403, (st, o))
    st, o = u.req("POST", "/api/agent/skills/write", {"name": "pdf-helper", "description": "我的版本", "content": "我自己的PDF做法"})
    check("  跟共用的同名：只有本人用到自己那一份，共用的不受影響", st == 200
          and "我自己的PDF做法" in x.SKILLS.use("pdf-helper", user="stu@cloudinfo.com.tw")["content"] and "照表操課ZK" in x.SKILLS.use("pdf-helper")["content"], (st, o))
    st, o = u.req("POST", "/api/agent/skills/write", {"id": mine["id"], "name": "我的-報價", "description": "寫報價單時用", "content": "改過的內容"})
    check("  改自己的技能：換新的、舊的不留", st == 200 and [r["name"] for r in x.SKILLS.items(user="stu@cloudinfo.com.tw")].count("我的-報價") == 1
          and "改過的內容" in x.SKILLS.use("我的-報價", user="stu@cloudinfo.com.tw")["content"], (st, o))
    st, o = u.req("POST", "/api/agent/skills/write", {"id": pdf["id"], "name": "改共用", "description": "x", "content": "y"})
    check("  不能借id改共用的技能", st == 404 and x.SKILLS.get("pdf-helper") is not None, (st, o))
    for bad in ({"name": "a/b"}, {"description": ""}, {"content": ""}, {"content": "x" * 50000}, {"description": "字" * 400}):
        st, o = u.req("POST", "/api/agent/skills/write", {"name": "ok", "description": "d", "content": "c", **bad})
        check(f"  不合規定的不收：{list(bad)[0]}", st == 400, (st, o))
    st, o = u.req("POST", "/api/agent/skills/write", {"name": "注入", "description": "第一行\n---\nname: 別的", "content": "內文"})
    check("  說明裡的換行收成一行，改不了名稱", st == 200 and o["item"]["name"] == "注入", (st, o))
    st, o = ADMIN.req("POST", "/api/agent/skills/packs", {"ids": ids[:2], "shared": True})
    check("管理員可以把技能包裝給所有人用", st == 200 and len([r for r in x.SKILLS.items() if (r.get("source") or {}).get("kind") == "builtin"]) == 2, (st, o))
    x.SKILLS.drop_user("stu@cloudinfo.com.tw")
    check("刪帳號時自己的技能一起刪，共用的留著", not any(r.get("owner") for r in x.SKILLS.items(user="stu@cloudinfo.com.tw")) and x.SKILLS.get("pdf-helper") is not None)


def ui_part():
    st = os.path.join(HERE, "static")
    kit = open(os.path.join(st, "agentkit.js"), encoding="utf-8").read()
    js = open(os.path.join(st, "pages.js"), encoding="utf-8").read()
    team = open(os.path.join(st, "agentteam.js"), encoding="utf-8").read()
    html = open(os.path.join(st, "index.html"), encoding="utf-8").read()
    check("畫面：agentkit.js有載入、在pages.js之後", 0 <= html.find('src="pages.js"') < html.find('src="agentkit.js"'))
    check("  權限只有「工作資料夾」與「僅限查看」兩個選項，沒有完全權限", '["workspace", "權限：工作資料夾"]' in kit and '["read", "權限：僅限查看"]' in kit
          and "完全權限" not in kit + js and '"full"' not in kit)
    check("  斜線指令：/init、/continue、/memory", all(c in kit for c in ('"/init"', '"/continue"', '"/memory"')))
    check("  側欄有專案記憶區，可以在網頁上編輯AGENTS.md", '"專案記憶"' in kit and "/agent/memory/save" in kit)
    check("  技能頁：GitHub、zip、主控台資料夾三種匯入，提醒只匯入信任的來源",
          all(s in team for s in ('kind: "github"', 'kind: "zip"', 'kind: "folder"', "信任")))
    check("  Agent頁接上：權限、技能鈕、記憶區、斜線指令", all(s in js for s in ("agentKit(", "kit.modeSel", "kit.skillsBtn", "kit.memBox", "kit.slash(")))
    check("  專家與團隊頁、技能頁都有載入並接到導覽", 'src="agentteam.js"' in html
          and all(f"function {n}(" in team for n in ("viewTeam", "viewSkills", "templateBoard", "fillWho")))
    check("  切到別的功能再回來，打到一半的字與附件還在", "S.agentDraft" in js and js.count("draft.text = ") >= 2)
    check("  核准瀏覽器的送出、下載時，網址與內容用資料顯示，不當成介面字", "browserAskBody" in js + team and "i18nSkip" in team)


def main():
    ADMIN.req("POST", "/api/login", {"username": "admin", "password": "agent-skills-pw-2026"})
    st, out = ADMIN.req("POST", "/api/providers/save", {"name": "假模型", "base_url": f"http://127.0.0.1:{fake.server_address[1]}/v1",
                                                        "api_key": "sk" + "-fake-skills-key-0000", "default_model": "fake-tools"})
    model = {"kind": "provider", "id": out["provider"]["id"]}
    A.save_machine({"memory_model": "discrete", "agent_enabled": True})
    ADMIN.req("POST", "/api/node/n1/agent/folders/create", {"name": "proj"})
    ADMIN.req("POST", "/api/node/n1/agent/folders/create", {"name": "empty"})
    skills_part()
    agent_part(model)
    user_part(model)
    ui_part()
    srv.shutdown()
    fake.shutdown()
    print("\n全部通過" if OK else "\n有項目失敗")
    return 0 if OK else 1


if __name__ == "__main__":
    sys.exit(main())
