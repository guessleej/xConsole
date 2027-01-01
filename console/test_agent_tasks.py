#!/usr/bin/env python3
"""Agent 任務（主控台的對話迴圈）的自我檢查：用假的 OpenAI 相容服務照劇本回 tool_calls，
檔案與指令實際交給代理的 /agent/* 函式在暫存資料夾裡做。
涵蓋：等待核准 → 允許、拒絕（把「使用者拒絕」當工具結果回給模型）、always（之後不再問）、步數上限、
模型不支援 tools 講清楚、只有一個任務、停止、本機欄位當模型、每條實際執行的指令都寫稽核。
跑法：python3 test_agent_tasks.py（不連外、不碰正式環境）
"""
import json
import os
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request

TMP = tempfile.mkdtemp(prefix="xc-agenttask-")
os.environ["XCONSOLE_HOME"] = TMP
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(os.path.dirname(HERE), "agent")]
import xconsole_server as x  # noqa: E402
import xconsole_agent as A  # noqa: E402
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer  # noqa: E402

OK = True
SCRIPT = []          # 假模型依序回的訊息
REQS = []            # 假模型收到的請求


def check(name, cond, detail=""):
    global OK
    print(f"[{'通過' if cond else '失敗'}] {name}" + (f"：{detail}" if detail and not cond else ""))
    OK = OK and bool(cond)


def call(name, **args):
    return {"id": "c" + os.urandom(3).hex(), "type": "function", "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}}


def say(text="", *calls):
    return {"choices": [{"message": {"role": "assistant", "content": text, "tool_calls": list(calls) or None}}]}


def sse(obj):
    """把一則完整回應切成OpenAI相容的串流片段（內容、工具名稱與參數都切小段），模擬llama.cpp與第三方API的串流。"""
    msg = obj["choices"][0]["message"]
    out = [{"choices": [{"index": 0, "delta": {"role": "assistant"}}]}]
    text = msg.get("content") or ""
    out += [{"choices": [{"index": 0, "delta": {"content": text[i:i + 3]}}]} for i in range(0, len(text), 3)]
    for i, c in enumerate(msg.get("tool_calls") or []):
        a = c["function"]["arguments"]
        out.append({"choices": [{"index": 0, "delta": {"tool_calls": [{"index": i, "id": c["id"], "type": "function",
                                                                          "function": {"name": c["function"]["name"], "arguments": ""}}]}}]})
        out += [{"choices": [{"index": 0, "delta": {"tool_calls": [{"index": i, "function": {"arguments": a[j:j + 7]}}]}}]}
                for j in range(0, len(a), 7)]
    out.append({"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls" if msg.get("tool_calls") else "stop"}]})
    return [f"data: {json.dumps(x, ensure_ascii=False)}\n\n".encode() for x in out] + [b"data: [DONE]\n\n"]


class FakeModel(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):  # noqa: N802
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
        REQS.append(body)
        nxt = SCRIPT.pop(0) if SCRIPT else say("", call("list_files"))
        code, obj = nxt if isinstance(nxt, tuple) else (200, nxt)
        if code == 200 and body.get("stream"):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for line in sse(obj):
                self.wfile.write(line)
            return
        b = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)


fake = ThreadingHTTPServer(("127.0.0.1", 0), FakeModel)
threading.Thread(target=fake.serve_forever, daemon=True).start()


def fake_call_node(node_id, path, method="GET", body=None, timeout=40):
    """不走 TLS：直接呼叫代理的函式（代理端的檢查由 agent/test_agent_mode.py 另外測）。"""
    b = body or {}
    if node_id != "n1":
        return 404, {"error": "沒有這台機器"}
    if path == "/agent/folders":
        return A.agent_folders()
    if path == "/agent/fs/list":
        return A.agent_list(b.get("folder"), b.get("path") or "")
    if path == "/agent/fs/read":
        return A.agent_read(b.get("folder"), b.get("path"))
    if path == "/agent/fs/write":
        return A.agent_write(b.get("folder"), b.get("path"), b.get("content"))
    if path == "/agent/exec":
        return A.agent_exec(b.get("folder"), b.get("cmd"), b.get("timeout"))
    if path == "/agent/exec/cancel":
        return A.agent_exec_cancel()
    if path == "/agent/folders/create":
        return A.agent_folder_create(b.get("name"))
    if path == "/agent/fs/edit":
        return A.agent_edit(b.get("folder"), b.get("path"), b.get("old"), b.get("new"), b.get("replace_all") is True)
    return 404, {"error": "找不到"}


def fake_node_chat(node_id, slot, body):
    """本機欄位的對話：照劇本回串流（跟代理的 /chat/{欄位}轉回來的一樣是一行一行的SSE）。"""
    REQS.append(body)
    nxt = SCRIPT.pop(0) if SCRIPT else say("", call("list_files"))
    if isinstance(nxt, tuple):
        return nxt[0], nxt[1], None, lambda: None
    return 200, None, iter(sse(nxt)), lambda: None


x.call_node = fake_call_node
x.node_chat_open = fake_node_chat
x.update_fleet(lambda c: c.__setitem__("nodes", [{"id": "n1", "name": "測試機", "host": "127.0.0.1", "agent_port": 1}]))
x.set_credentials("admin", "agent-test-pw")
srv = ThreadingHTTPServer(("127.0.0.1", 0), x.Handler)
threading.Thread(target=srv.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{srv.server_address[1]}"
COOKIE = {}


def req(method, path, body=None):
    data = None if body is None else json.dumps(body).encode()
    r = urllib.request.Request(BASE + path, data=data, method=method)
    if data is not None:
        r.add_header("Content-Type", "application/json")
    if COOKIE.get("v"):
        r.add_header("Cookie", "xconsole=" + COOKIE["v"])
    try:
        resp = urllib.request.urlopen(r, timeout=30)
    except urllib.error.HTTPError as e:
        resp = e
    payload = resp.read()
    sc = resp.headers.get("Set-Cookie") or ""
    if sc.startswith("xconsole="):
        COOKIE["v"] = sc.split(";")[0].split("=", 1)[1]
    return resp.status, json.loads(payload or b"{}")


def wait(tid, states, sec=30):
    end = time.time() + sec
    while time.time() < end:
        st, t = req("GET", f"/api/agent/tasks/{tid}")
        if t.get("state") in states:
            return t
        if t.get("state") == "waiting_approval" and (t.get("pending") or {}).get("tool") in ("write_file", "edit_file"):
            req("POST", f"/api/agent/tasks/{tid}/approve", {"allow": True})       # 這段不是在測允許：寫檔照使用者按允許的方式放行
        time.sleep(0.1)
    return t


PY = f'"{sys.executable}"' if os.name != "nt" else f"& '{sys.executable}'"


def main():
    req("POST", "/api/login", {"username": "admin", "password": "agent-test-pw"})
    st, out = req("POST", "/api/providers/save", {"name": "假模型", "base_url": f"http://127.0.0.1:{fake.server_address[1]}/v1",
                                                  "api_key": "sk" + "-fake-agent-key-0000", "default_model": "fake-tools"})
    pid = out["provider"]["id"]
    model = {"kind": "provider", "id": pid}

    # ---- 1. 這台沒開 Agent 模式
    st, out = req("POST", "/api/agent/tasks", {"node": "n1", "folder": "p", "model": model, "prompt": "做一個網頁"})
    check("這台沒開 Agent 模式：建立任務回 403 並講清楚", st == 403 and out.get("disabled"), out)
    st, out = req("GET", "/api/node/n1/agent/folders")
    check("  列工作資料夾也是 403", st == 403)
    A.save_machine({"memory_model": "discrete", "agent_enabled": True})
    st, out = req("POST", "/api/node/n1/agent/folders/create", {"name": "網頁"})
    check("建立工作資料夾（經主控台）", st == 200, out)
    st, out = req("POST", "/api/agent/tasks", {"node": "n1", "folder": "沒有這個", "model": model, "prompt": "x"})
    check("工作資料夾不存在 → 400", st == 400, out)

    # ---- 2. 正常流程：計畫、寫檔、執行指令（等核准 → 允許）、完成
    SCRIPT[:] = [
        say("我先列計畫。", call("update_plan", steps=[{"text": "寫首頁", "status": "in_progress"}, {"text": "產生說明檔", "status": "pending"}]),
            call("write_file", path="index.html", content="<h1>你好</h1>")),
        say("", call("run_command", command=f"{PY} -c \"open('out.txt','w').write('done')\"")),
        say("", call("finish", summary="首頁做好了，也產生了 out.txt")),
    ]
    st, t = req("POST", "/api/agent/tasks", {"node": "n1", "folder": "網頁", "model": model, "prompt": "做一個首頁"})
    check("建立任務（第三方模型）", st == 200 and t["state"] in ("running", "waiting_approval"), t)
    tid = t["id"]
    t = wait(tid, ("waiting_approval", "failed", "done"))
    pend = t.get("pending") or {}
    check("寫檔前也停在 waiting_approval，pending 帶檔名、字數與內容預覽",
          t["state"] == "waiting_approval" and pend.get("tool") == "write_file" and pend.get("path") == "index.html"
          and pend.get("chars") == len("<h1>你好</h1>") and pend.get("preview") == "<h1>你好</h1>", t)
    check("  還沒按允許之前檔案沒有寫入", not os.path.exists(os.path.join(A.AGENT_ROOT, "網頁", "index.html")))
    req("POST", f"/api/agent/tasks/{tid}/approve", {"allow": True})
    t = wait(tid, ("waiting_approval", "failed", "done"))
    check("執行指令前停在 waiting_approval，pending 帶指令", t["state"] == "waiting_approval" and "out.txt" in (t["pending"] or {}).get("command", ""), t.get("error"))
    check("  還沒按允許之前指令沒有執行", not os.path.exists(os.path.join(A.AGENT_ROOT, "網頁", "out.txt")))
    st2, other = req("POST", "/api/agent/tasks", {"node": "n1", "folder": "網頁", "model": model, "prompt": "另一件事"})
    check("同時只能有一個任務：第二個回 409", st2 == 409, other)
    st, _ = req("POST", f"/api/agent/tasks/{tid}/approve", {"allow": True})
    t = wait(tid, ("done", "failed"))
    check("按允許之後做完（done）", t["state"] == "done", t.get("error"))
    files = {f["path"]: f["action"] for f in t["files"]}
    check("  改動的檔案：write_file 建的與指令產生的都列為新建", files.get("index.html") == "created" and files.get("out.txt") == "created", files)
    check("  計畫照 update_plan", [p["text"] for p in t["plan"]] == ["寫首頁", "產生說明檔"], t["plan"])
    check("  做完時計畫裡還在進行中的收成完成，沒開始的不動", [p["status"] for p in t["plan"]] == ["done", "pending"], t["plan"])
    check("  log 有 text、tool、result 三種", {e["type"] for e in t["log"]} >= {"text", "tool", "result"}, {e["type"] for e in t["log"]})
    check("  tree 是資料夾的檔案清單", {r["path"] for r in t["tree"]} >= {"index.html", "out.txt"}, t["tree"])
    check("  總結取自 finish", t["summary"] == "首頁做好了，也產生了 out.txt")
    check("  送給模型的是OpenAI tools格式（基本七個加上背景指令、搜尋檔案、讀網頁；沒設搜尋服務、沒有技能、沒有瀏覽器就不給那幾個）",
          sorted(f["function"]["name"] for f in REQS[0]["tools"])
          == sorted(["list_files", "read_file", "edit_file", "write_file", "run_command", "update_plan", "finish", "search_files", "web_fetch",
                     "start_command", "check_command", "stop_command"]))
    check("  預設串流（第三方API也帶stream）", REQS[0].get("stream") is True)
    tool_msgs = [m for m in REQS[-1]["messages"] if m["role"] == "tool"]
    check("  指令結果（結束碼、輸出）回給模型", any('"exit_code": 0' in m["content"] for m in tool_msgs), tool_msgs[-1:])
    st, au = req("GET", "/api/admin/audit?limit=200")
    ex = [a for a in au["items"] if a["action"] == "agent.exec"]
    check("每條實際執行的指令都寫稽核（指令、結束碼）", len(ex) == 1 and "out.txt" in ex[0]["detail"]["cmd"] and ex[0]["detail"]["exit"] == 0, ex)
    check("  稽核沒有第三方金鑰", "sk" + "-fake-agent-key" not in json.dumps(au, ensure_ascii=False))

    # ---- 3. 拒絕：把「使用者拒絕」當工具結果回給模型
    SCRIPT[:] = [say("", call("run_command", command="echo 不該執行 > nope.txt")),
                 say("好，換個做法。", call("finish", summary="使用者不讓我執行，改用說明"))]
    REQS.clear()
    st, t = req("POST", "/api/agent/tasks", {"node": "n1", "folder": "網頁", "model": model, "prompt": "試試看"})
    tid = t["id"]
    wait(tid, ("waiting_approval",))
    req("POST", f"/api/agent/tasks/{tid}/approve", {"allow": False})
    t = wait(tid, ("done", "failed"))
    check("拒絕之後任務繼續、指令沒有執行", t["state"] == "done" and not os.path.exists(os.path.join(A.AGENT_ROOT, "網頁", "nope.txt")), t.get("error"))
    last_tool = [m for m in REQS[-1]["messages"] if m["role"] == "tool"][-1]["content"]
    check("  模型收到的工具結果是「使用者拒絕」", "使用者拒絕" in last_tool, last_tool)
    st, out = req("POST", f"/api/agent/tasks/{tid}/approve", {"allow": True})
    check("沒有在等核准時按允許 → 409", st == 409)

    # ---- 3b. 拒絕寫檔、改檔：檔案不動，模型收到「使用者拒絕」
    with open(os.path.join(A.AGENT_ROOT, "網頁", "keep.txt"), "w", encoding="utf-8") as f:
        f.write("原本")
    SCRIPT[:] = [say("", call("write_file", path="keep.txt", content="蓋掉")),
                 say("", call("edit_file", path="keep.txt", old_text="原本", new_text="改過")),
                 say("好。", call("finish", summary="都被拒絕了"))]
    REQS.clear()
    st, t = req("POST", "/api/agent/tasks", {"node": "n1", "folder": "網頁", "model": model, "prompt": "改檔"})
    tid = t["id"]
    t = wait(tid, ("waiting_approval",))
    req("POST", f"/api/agent/tasks/{tid}/approve", {"allow": False})
    t = wait(tid, ("waiting_approval", "done", "failed"))
    pend = t.get("pending") or {}
    check("改檔前也要允許，pending 帶原文與新內容", t["state"] == "waiting_approval" and pend.get("tool") == "edit_file"
          and pend.get("old") == "原本" and pend.get("new") == "改過", t)
    req("POST", f"/api/agent/tasks/{tid}/approve", {"allow": False})
    t = wait(tid, ("done", "failed"))
    with open(os.path.join(A.AGENT_ROOT, "網頁", "keep.txt"), encoding="utf-8") as f:
        kept = f.read()
    check("  拒絕之後檔案沒被動過、任務繼續", t["state"] == "done" and kept == "原本", (t["state"], kept))
    msgs = [m["content"] for m in REQS[-1]["messages"] if m["role"] == "tool"]
    check("  模型收到的兩次結果都是「使用者拒絕」", len(msgs) == 2 and all("使用者拒絕" in m for m in msgs), msgs)
    st, au = req("GET", "/api/admin/audit?limit=300")
    check("  允許或拒絕寫檔都寫稽核，記下檔名",
          any(a["action"] == "agent.approve" and a["detail"].get("write") == "keep.txt" and not a["detail"]["allow"] for a in au["items"]))

    # ---- 4. always：這個任務之後不再問
    SCRIPT[:] = [say("", call("run_command", command="echo one")),
                 say("", call("run_command", command="echo two")),
                 say("", call("finish", summary="兩條都跑了"))]
    st, t = req("POST", "/api/agent/tasks", {"node": "n1", "folder": "網頁", "model": model, "prompt": "跑兩條"})
    tid = t["id"]
    wait(tid, ("waiting_approval",))
    req("POST", f"/api/agent/tasks/{tid}/approve", {"allow": True, "always": True})
    t = wait(tid, ("done", "failed", "waiting_approval"))
    check("always：第二條指令不再停下來問", t["state"] == "done" and t["always"], t["state"])
    st, au = req("GET", "/api/admin/audit?limit=200")
    cmds = [a["detail"]["cmd"] for a in au["items"] if a["action"] == "agent.exec"]
    check("  兩條都寫了稽核", "echo one" in cmds and "echo two" in cmds, cmds)

    # ---- 4b. 硬底線：勾了不再詢問，危險指令仍每一次都停下來問，允許也不會變成不再詢問
    # 危險指令用 git push --force：測試資料夾不是儲存庫，萬一真的執行也只是失敗
    SCRIPT[:] = [say("", call("run_command", command="echo three")),
                 say("", call("run_command", command="git push --force origin main")),
                 say("", call("run_command", command="echo ok && git push -f")),
                 say("", call("run_command", command="echo four")),
                 say("", call("finish", summary="好"))]
    st, t = req("POST", "/api/agent/tasks", {"node": "n1", "folder": "網頁", "model": model, "prompt": "硬底線"})
    tid = t["id"]
    wait(tid, ("waiting_approval",))
    req("POST", f"/api/agent/tasks/{tid}/approve", {"allow": True, "always": True})
    t = wait(tid, ("waiting_approval", "done", "failed"))
    check("硬底線：已經不再詢問，危險指令照樣停下來問", t["state"] == "waiting_approval"
          and t["pending"]["command"] == "git push --force origin main" and t["pending"].get("floor") == x.cmdfloor.FORCE_PUSH, t)
    req("POST", f"/api/agent/tasks/{tid}/approve", {"allow": True, "always": True})
    t = wait(tid, ("waiting_approval", "done", "failed"))
    check("  這次允許不會延續：下一條危險指令（藏在 && 後面）也要問", t["state"] == "waiting_approval"
          and t["pending"].get("floor") == x.cmdfloor.FORCE_PUSH, t)
    req("POST", f"/api/agent/tasks/{tid}/approve", {"allow": False})
    t = wait(tid, ("done", "failed", "waiting_approval"))
    check("  一般指令仍照不再詢問直接執行", t["state"] == "done" and t["always"], t["state"])
    st, au = req("GET", "/api/admin/audit?limit=300")
    ex = {a["detail"]["cmd"]: a["detail"] for a in au["items"] if a["action"] == "agent.exec"}
    check("  稽核記下怎麼放行：一般指令＝always、危險指令＝floor 加原因",
          ex.get("echo four", {}).get("approval") == "always" and ex.get("echo three", {}).get("approval") == "user"
          and ex.get("git push --force origin main", {}).get("approval") == "floor"
          and ex["git push --force origin main"].get("floor") == x.cmdfloor.FORCE_PUSH
          and "echo ok && git push -f" not in ex, ex)
    ap = [a["detail"] for a in au["items"] if a["action"] == "agent.approve" and a["target"] == tid]
    check("  核准紀錄：危險指令按了不再詢問也記成 always=false", any(d.get("floor") and d.get("always") is False for d in ap), ap)

    # ---- 5. 步數上限
    steps0 = x.AGENT_MAX_STEPS
    x.AGENT_MAX_STEPS = 4
    SCRIPT[:] = []                               # 假模型一直回 list_files
    st, t = req("POST", "/api/agent/tasks", {"node": "n1", "folder": "網頁", "model": model, "prompt": "一直列"})
    t = wait(t["id"], ("failed", "done", "stopped"))
    st, full = req("GET", f"/api/agent/tasks/{t['id']}")
    notes = [e["text"] for e in full.get("log") or [] if e.get("type") == "note"]
    check("步數上限：到了先停下（不算失敗）、講清楚可以送「繼續」接著做",
          t["state"] == "stopped" and not t.get("error") and t["steps"] == 4 and any("4步" in n and "繼續" in n for n in notes),
          (t["state"], t.get("error"), notes))
    x.AGENT_MAX_STEPS = steps0

    # ---- 6. 模型不支援 tools
    SCRIPT[:] = [(500, {"error": {"message": "tools param requires --jinja flag"}})]
    st, t = req("POST", "/api/agent/tasks", {"node": "n1", "folder": "網頁", "model": model, "prompt": "x"})
    t = wait(t["id"], ("failed", "done"))
    check("推理引擎拒收 tools：回「不支援工具呼叫」", t["state"] == "failed" and "不支援工具呼叫" in t["error"], t.get("error"))
    SCRIPT[:] = [say("我直接回答：好的。"), say("還是直接回答。")]
    st, t = req("POST", "/api/agent/tasks", {"node": "n1", "folder": "網頁", "model": model, "prompt": "x"})
    t = wait(t["id"], ("failed", "done"))
    check("模型一直不呼叫工具：回「可能不支援工具呼叫」", t["state"] == "failed" and "工具呼叫" in t["error"], t.get("error"))

    # ---- 7. 停止
    SCRIPT[:] = [say("", call("run_command", command="echo wait"))]
    st, t = req("POST", "/api/agent/tasks", {"node": "n1", "folder": "網頁", "model": model, "prompt": "等我"})
    tid = t["id"]
    wait(tid, ("waiting_approval",))
    req("POST", f"/api/agent/tasks/{tid}/stop", {})
    t = wait(tid, ("stopped", "failed", "done"))
    check("等核准時按停止 → stopped", t["state"] == "stopped" and t["pending"] is None, t["state"])
    st, out = req("POST", f"/api/agent/tasks/{tid}/delete", {})
    check("停止後可以刪除", st == 200 and req("GET", f"/api/agent/tasks/{tid}")[0] == 404, out)
    if os.name != "nt":
        SCRIPT[:] = [say("", call("run_command", command="sleep 120", timeout=300))]
        st, t = req("POST", "/api/agent/tasks", {"node": "n1", "folder": "網頁", "model": model, "prompt": "睡很久"})
        tid = t["id"]
        wait(tid, ("waiting_approval",))
        req("POST", f"/api/agent/tasks/{tid}/approve", {"allow": True})
        for _ in range(50):
            if A.AGENT_TREES:
                break
            time.sleep(0.1)
        t0 = time.time()
        st, out = req("POST", f"/api/agent/tasks/{tid}/stop", {})
        check("指令跑到一半按停止：立刻回 stopped", st == 200 and out["state"] == "stopped" and time.time() - t0 < 3, out)
        for _ in range(80):
            if not A.AGENT_TREES:
                break
            time.sleep(0.1)
        check("  執行中的指令被砍掉", not A.AGENT_TREES)
        SCRIPT[:] = [say("", call("finish", summary="好"))]
        st, t2 = req("POST", "/api/agent/tasks", {"node": "n1", "folder": "網頁", "model": model, "prompt": "下一件"})
        check("  馬上可以交代下一件事（不被舊任務卡住）", st == 200, t2)
        if st == 200:
            wait(t2["id"], ("done", "failed"))
        check("  舊任務晚回來也維持 stopped", req("GET", f"/api/agent/tasks/{tid}")[1]["state"] == "stopped")

    # ---- 8. 本機欄位當模型
    SCRIPT[:] = [say("", call("write_file", path="local.txt", content="本機模型寫的")), say("", call("finish", summary="好了"))]
    st, t = req("POST", "/api/agent/tasks", {"node": "n1", "folder": "網頁", "model": {"kind": "local", "slot": "s1"}, "prompt": "寫一個檔"})
    t = wait(t["id"], ("done", "failed"))
    check("本機欄位當模型（經代理的 /chat/{欄位}）", t["state"] == "done" and t["model"] == "本機 n1/s1"
          and open(os.path.join(A.AGENT_ROOT, "網頁", "local.txt"), encoding="utf-8").read() == "本機模型寫的", t.get("error"))
    st, lst = req("GET", "/api/agent/tasks")
    check("任務清單（新的在前、不含完整 log）", st == 200 and lst["items"][0]["id"] == t["id"] and "log" not in lst["items"][0]
          and lst["limits"] == {"steps": x.AGENT_MAX_STEPS, "seconds": x.AGENT_MAX_SEC}, lst["items"][:1])
    st, out = req("POST", "/api/node/n1/agent/fs/read", {"folder": "網頁", "path": "local.txt"})
    check("右側面板可以經主控台讀檔（唯讀）", st == 200 and out["content"] == "本機模型寫的", out)
    st, out = req("POST", "/api/agent/tasks", {"node": "n1", "folder": "網頁", "model": {"kind": "x"}, "prompt": "x"})
    check("模型格式不對 → 400", st == 400)

    # ---- 9. 落地：主控台重啟後列得出來；進行中的標成已中斷、計畫收掉
    SCRIPT[:] = [say("", call("update_plan", steps=[{"text": "第一步", "status": "done"}, {"text": "第二步", "status": "in_progress"}]),
                     call("run_command", command="echo later"))]
    st, live = req("POST", "/api/agent/tasks", {"node": "n1", "folder": "網頁", "model": model, "prompt": "重啟前還在做"})
    live = wait(live["id"], ("waiting_approval",))
    st, out = req("POST", f"/api/agent/tasks/{live['id']}/delete", {})
    check("進行中的任務不能刪（要先停）", st == 409 and "停止" in out.get("error", ""), out)
    rows = x.STORE.agent_task_rows()
    check("任務存進主控台資料庫，內容是 enc:v1: 密文", rows and all(r["body"].startswith("enc:v1:") for r in rows)
          and not any("重啟前還在做" in r["body"] for r in rows), len(rows))
    raw = b"".join(open(p, "rb").read() for p in (x.STORE.path, x.STORE.path + "-wal") if os.path.exists(p))
    check("  資料庫檔裡找不到交代的事的明文", "重啟前還在做".encode() not in raw)
    done_id = t["id"]
    with x._AGENT_LOCK:
        x.AGENT_TASKS.clear()                    # 模擬主控台重啟：記憶體清空、背景執行緒當作不在了
    n = x.agent_tasks_load()
    check("重啟後讀回所有任務", n == len(rows) and done_id in x.AGENT_TASKS, (n, len(rows)))
    st, back = req("GET", f"/api/agent/tasks/{live['id']}")
    check("  上次進行中的標成「已中斷」並說明", back.get("state") == "interrupted" and "中斷" in (back.get("error") or "")
          and back.get("pending") is None, back.get("state"))
    check("  計畫裡進行中的收成沒做完，已完成的不動", [p["status"] for p in back["plan"]] == ["done", "stopped"], back.get("plan"))
    st, back2 = req("GET", f"/api/agent/tasks/{done_id}")
    check("  完成的任務內容（紀錄、改動的檔案）都在", back2.get("state") == "done" and back2.get("log") and back2.get("files"), back2.get("state"))
    st, lst = req("GET", "/api/agent/tasks")
    check("  任務清單列得出來", any(i["id"] == live["id"] for i in lst["items"]))
    live_t = x.AGENT_TASKS[live["id"]]
    live_t.event.set()                           # 舊的背景執行緒醒來：已經不是進行中，不會再動它
    SCRIPT[:] = [say("", call("finish", summary="好"))]
    st, nxt = req("POST", "/api/agent/tasks", {"node": "n1", "folder": "網頁", "model": model, "prompt": "重啟後的新任務"})
    check("  已中斷的任務不佔「一次一件」的位子", st == 200, nxt)
    if st == 200:
        wait(nxt["id"], ("done", "failed"))

    # ---- 10. 刪除：只能刪自己的，連紀錄一起清
    st, out = req("POST", f"/api/agent/tasks/{live['id']}/delete", {})
    check("刪除自己的任務", st == 200 and out.get("ok"), out)
    check("  資料庫裡那一列也刪了", all(r["id"] != live["id"] for r in x.STORE.agent_task_rows()))
    check("  再讀回 404", req("GET", f"/api/agent/tasks/{live['id']}")[0] == 404)
    x.AGENT_TASKS[done_id].user = "bob"
    st, out = req("POST", f"/api/agent/tasks/{done_id}/delete", {})
    check("管理員看得到別人的任務但不能刪", st == 403, out)
    x.AGENT_TASKS[done_id].user = "admin"
    st, au = req("GET", "/api/admin/audit?limit=300")
    check("刪除寫稽核", any(a["action"] == "agent.task_delete" and a["ok"] for a in au["items"]))
    check("使用者也能呼叫刪除（路由開放給使用者）", x.user_may("POST", f"/api/agent/tasks/{done_id}/delete"))

    srv.shutdown()
    fake.shutdown()
    print("\n全部通過" if OK else "\n有項目失敗")
    return 0 if OK else 1


if __name__ == "__main__":
    sys.exit(main())
