#!/usr/bin/env python3
"""Agent頁其餘幾項（第三批）的自我檢查：
  1. 附件：上傳進工作資料夾的uploads/（同名另取名、壞檔名擋下）、模型知道原檔在哪、看得懂圖的模型直接看圖
  2. 進行中補充：排在下一步之前交給模型、可撤回、按停止時還沒交出去的放回輸入框、模型說做完但還有補充就接著做
  3. 完成通知：記在任務上、只給本人、看過就清
  4. 一輪的統計：耗時、步數、tokens、模型
  5. 上下文壓縮：較早的工具結果縮短、寫檔參數只留路徑、模型寫進度摘要、上下文爆掉縮了再試、回覆上限太大改小再試
  6. 改動的檔案：新建、覆蓋、修改、刪除、新建資料夾；點檔名與資料夾路徑只在人就坐在那台時打開
  7. 產圖產影片：打開才有工具、走畫圖流程的准入、放進工作資料夾
  8. 對話設定的系統提示詞接在Agent的系統提示後面
檔案交給代理的/agent/*函式在暫存資料夾裡做，模型與畫圖引擎是照劇本回的假服務。不連外、不碰正式環境。
跑法：python3 test_agent_rest.py
"""
import base64
import json
import os
import sys
import tempfile
import threading
import time
import types
import urllib.error
import urllib.request

TMP = tempfile.mkdtemp(prefix="xc-agentrest-")
os.environ["XCONSOLE_HOME"] = TMP
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(os.path.dirname(HERE), "agent")]
import xconsole_server as x  # noqa: E402
import xconsole_agent as A  # noqa: E402
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer  # noqa: E402

OK = True
SCRIPT = []          # 假模型依序回的訊息：dict＝一則回應；("slow", dict, 秒)＝慢慢串流；(狀態碼, dict)＝錯誤
REQS = []
SD = {"block": False, "gen": [], "outs": 1}
OPENED = []          # 假的桌面小幫手被叫去打開的路徑
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGP4z8DwHwAFAAH/iZk9HQAAAABJRU5ErkJggg==")


def check(name, cond, detail=""):
    global OK
    print(f"[{'通過' if cond else '失敗'}] {name}" + (f"：{detail}" if detail and not cond else ""))
    OK = OK and bool(cond)


def call(name, **args):
    return {"id": "c" + os.urandom(3).hex(), "type": "function", "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}}


def say(text="", *calls):
    return {"choices": [{"message": {"role": "assistant", "content": text, "tool_calls": list(calls) or None}}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 20}}


def sse(obj):
    msg = obj["choices"][0]["message"]
    out = [{"choices": [{"index": 0, "delta": {"role": "assistant"}}]}]
    text = msg.get("content") or ""
    out += [{"choices": [{"index": 0, "delta": {"content": text[i:i + 3]}}]} for i in range(0, len(text), 3)]
    for i, c in enumerate(msg.get("tool_calls") or []):
        a = c["function"]["arguments"]
        out.append({"choices": [{"index": 0, "delta": {"tool_calls": [{"index": i, "id": c["id"], "type": "function",
                                                                          "function": {"name": c["function"]["name"], "arguments": ""}}]}}]})
        out += [{"choices": [{"index": 0, "delta": {"tool_calls": [{"index": i, "function": {"arguments": a[j:j + 40]}}]}}]}
                for j in range(0, len(a), 40)]
    out.append({"choices": [{"index": 0, "delta": {}, "finish_reason": "tool_calls" if msg.get("tool_calls") else "stop"}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 20}})
    return [f"data: {json.dumps(x, ensure_ascii=False)}\n\n".encode() for x in out] + [b"data: [DONE]\n\n"]


class FakeModel(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):  # noqa: N802
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)))
        REQS.append(body)
        nxt = SCRIPT.pop(0) if SCRIPT else say("", call("finish", summary="好"))
        delay = 0
        if isinstance(nxt, tuple) and nxt[0] == "slow":
            _, nxt, delay = nxt
        code, obj = nxt if isinstance(nxt, tuple) else (200, nxt)
        if code == 200 and body.get("stream"):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            lines = sse(obj)
            try:
                for line in lines:
                    self.wfile.write(line)
                    self.wfile.flush()
                    if delay:
                        time.sleep(delay / len(lines))
            except (BrokenPipeError, ConnectionResetError):
                pass
            return
        b = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)


fake = ThreadingHTTPServer(("127.0.0.1", 0), FakeModel)
threading.Thread(target=fake.serve_forever, daemon=True).start()


def fake_sd(path, b):
    if path == "/sd/library":
        return 200, {"sd_cli": True, "models": [
            {"id": "edit", "title": "改圖專用", "kind": "image", "ready": True, "defaults": {"needs_image": True}},
            {"id": "flux", "title": "Flux", "kind": "image", "ready": True, "defaults": {"width": 1024, "height": 1024, "steps": 4}},
            {"id": "ltx", "title": "LTX", "kind": "video", "ready": True, "defaults": {"width": 768, "height": 512, "fps": 24, "frame_step": 8}}]}
    if path == "/sd/generate":
        SD["gen"].append(b)
        if SD["block"]:
            return 409, {"error": "記憶體不夠", "admit": {"reasons": ["系統記憶體載下去只剩2 GiB"]}}
        return 200, {"id": "abcd1234"}
    if path == "/sd/jobs/abcd1234":
        ext = "webm" if SD["gen"][-1].get("frames") else "png"
        n = SD["gen"][-1].get("count") or 1
        return 200, {"state": "done", "outs": [f"abcd1234_{i}.{ext}" for i in range(n)]}
    if path == "/sd/jobs/abcd1234/thumb/0":
        return 200, {"b64": base64.b64encode(PNG).decode(), "mime": "image/png"}
    if path == "/sd/jobs/abcd1234/cancel":
        return 200, {"ok": True}
    return None


def fake_call_node(node_id, path, method="GET", body=None, timeout=40):
    b = body or {}
    if node_id != "n1":
        return 404, {"error": "沒有這台機器"}
    sd = fake_sd(path, b)
    if sd:
        return sd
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
    if path == "/agent/fs/upload":
        return A.agent_upload(b.get("folder"), b.get("name"), b.get("b64"))
    if path == "/agent/fs/open":
        return A.agent_open_file(b.get("folder"), b.get("path"))
    if path == "/agent/fs/save_gen":
        # 假的畫圖產出：直接在工作資料夾寫一個小檔（真正的複製另外單獨測agent_save_gen）
        base, full = A.agent_path(b.get("folder"), b.get("path"))
        created = not os.path.exists(full)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "wb") as fh:
            fh.write(PNG)
        return 200, {"ok": True, "path": b.get("path"), "size": len(PNG), "created": created}
    if path == "/desktop/open":
        return A.desktop_call("POST", "/desktop/open", b)
    if path == "/agent/exec/cancel":
        return 200, {"ok": True}
    return 404, {"error": "找不到"}


def fake_desktop(method, path, body=None, timeout=60):
    OPENED.append(dict(body or {}))
    return 200, {"ok": True}


x.call_node = fake_call_node
A.desktop_call = fake_desktop
x.MEDIA_POLL = 0.01
x.update_fleet(lambda c: c.__setitem__("nodes", [{"id": "n1", "name": "測試機", "host": "127.0.0.1", "agent_port": 1}]))
x.set_credentials("admin", "agent-rest-pw")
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
    t = {}
    while time.time() < end:
        st, t = req("GET", f"/api/agent/tasks/{tid}")
        if t.get("state") in states:
            return t
        if t.get("state") == "waiting_approval" and (t.get("pending") or {}).get("tool") in ("write_file", "edit_file"):
            req("POST", f"/api/agent/tasks/{tid}/approve", {"allow": True})       # 這段不是在測允許：寫檔照使用者按允許的方式放行
        time.sleep(0.05)
    return t


REQS_SINCE = [0]


def wait_model(sec=10):
    """等到任務送出第一個模型請求（慢速串流開始，任務在進行中）。"""
    end = time.time() + sec
    while time.time() < end and len(REQS) <= REQS_SINCE[0]:
        time.sleep(0.02)


def start(model, prompt, **more):
    REQS_SINCE[0] = len(REQS)
    return req("POST", "/api/agent/tasks", {"node": "n1", "folder": "proj", "model": model, "prompt": prompt, **more})


def text_of(m):
    c = m.get("content")
    return c if isinstance(c, str) else "".join(p.get("text") or "" for p in c or [] if isinstance(p, dict))


def user_msgs(r):
    return [text_of(m) for m in r["messages"] if m["role"] == "user"]


def tool_names(r):
    return {(t.get("function") or {}).get("name") for t in r.get("tools") or []}


def kinds(tid):
    return [e.get("type") for e in x.AGENT_TASKS[tid].log]


def main():
    req("POST", "/api/login", {"username": "admin", "password": "agent-rest-pw"})
    st, out = req("POST", "/api/providers/save", {"name": "假模型", "base_url": f"http://127.0.0.1:{fake.server_address[1]}/v1",
                                                  "api_key": "sk" + "-fake-rest-key-0000", "default_model": "fake-tools"})
    model = {"kind": "provider", "id": out["provider"]["id"]}
    A.save_machine({"memory_model": "discrete", "agent_enabled": True})
    req("POST", "/api/node/n1/agent/folders/create", {"name": "proj"})
    proj = os.path.join(A.AGENT_ROOT, "proj")

    # ================================================================ 1. 附件
    b64 = base64.b64encode("第一行需求\n第二行需求\n".encode()).decode()
    st, up = req("POST", "/api/node/n1/agent/upload", {"folder": "proj", "name": "需求.txt", "b64": b64})
    check("附件：上傳到工作資料夾的uploads/", st == 200 and up.get("path") == "uploads/需求.txt"
          and open(os.path.join(proj, "uploads", "需求.txt"), encoding="utf-8").read().startswith("第一行"), (st, up))
    st, up2 = req("POST", "/api/node/n1/agent/upload", {"folder": "proj", "name": "需求.txt", "b64": b64})
    check("  同名的另取名，不蓋掉前一個", st == 200 and up2.get("path") == "uploads/需求 (2).txt", up2)
    for bad in ("../x.txt", "a/b.txt", ".env", "a\\b.txt", "x" * 130, "a\x01.txt"):
        code, o = A.agent_upload("proj", bad, b64)
        check(f"  壞檔名擋下：{bad[:20]!r}", code == 400, (code, o))
    check("  不是base64、空檔擋下", A.agent_upload("proj", "a.txt", "@@@")[0] == 400 and A.agent_upload("proj", "a.txt", "")[0] == 400)
    st, o = req("POST", "/api/node/n1/agent/upload", {"folder": "別人的", "name": "a.txt", "b64": b64})
    check("  不是自己的工作資料夾 → 404", st == 404, (st, o))
    st, pic = req("POST", "/api/node/n1/agent/upload", {"folder": "proj", "name": "截圖120000.png", "b64": base64.b64encode(PNG).decode()})
    check("  貼上的截圖一樣放進uploads/", st == 200 and pic["path"] == "uploads/截圖120000.png", pic)

    att, err = x.agent_attach_clean([{"path": "uploads/需求.txt", "name": "需求.txt", "size": 10}, {"path": pic["path"], "name": "截圖"}])
    check("  附件清單：收uploads/裡的路徑、標出圖片", err is None and [a["image"] for a in att] == [False, True], (att, err))
    for bad in ([{"path": "../etc/passwd", "name": "x"}], [{"path": "uploads/../../x", "name": "x"}], [{"path": "uploads/.env", "name": "x"}],
                [{"path": "uploads/a\\b", "name": "x"}], [{"path": "uploads/a.txt", "name": ""}], "uploads/a.txt",
                [{"path": f"uploads/{i}.txt", "name": "x"} for i in range(7)]):
        check(f"  壞的附件清單擋下：{str(bad)[:40]}", x.agent_attach_clean(bad)[1] is not None)
    fake_t = types.SimpleNamespace(node="n1", folder="proj")
    turn = {"prompt": "照附件做", "attach": att}
    m = x.agent_user_message(fake_t, turn, True)
    check("  看得懂圖的模型：附的圖片直接一起給它看", isinstance(m["content"], list)
          and any(p.get("type") == "image_url" and p["image_url"]["url"].startswith("data:image/png;base64,") for p in m["content"]), m)
    m = x.agent_user_message(fake_t, turn, False)
    check("  看不懂圖的模型：只講檔案在哪", isinstance(m["content"], str) and "uploads/截圖120000.png" in m["content"]
          and m["content"].endswith("照附件做"), m)

    SCRIPT[:] = [say("", call("read_file", path="uploads/需求.txt")), say("", call("finish", summary="看完了"))]
    st, t = start(model, "照附件做", attach=[{"path": "uploads/需求.txt", "name": "需求.txt", "size": 20}], system="回答一律用條列，結尾加「以上」")
    t = wait(t["id"], ("done", "failed"))
    first = REQS[REQS_SINCE[0]]
    sys_prompt = first["messages"][0]["content"]
    check("附件交給Agent：模型知道原檔在哪", t.get("state") == "done" and "uploads/需求.txt" in user_msgs(first)[-1]
          and "照附件做" in user_msgs(first)[-1], (t.get("state"), t.get("error"), user_msgs(first)[-1][:200]))
    check("  任務帶著附件名稱（畫面顯示在第一則交代下面）", t.get("attach") == ["需求.txt"], t.get("attach"))
    check("對話設定的系統提示詞接在Agent系統提示的最後", sys_prompt.rstrip().endswith(">>>") and "回答一律用條列，結尾加「以上」" in sys_prompt
          and sys_prompt.index("回答一律用條列") > sys_prompt.index("工作資料夾"), sys_prompt[-300:])
    st, o = start(model, "壞附件", attach=[{"path": "../../etc/passwd", "name": "x"}])
    check("  壞的附件路徑：開不了任務", st == 400, (st, o))
    SCRIPT[:] = [say("", call("finish", summary="好"))]
    st, t2 = start(model, "沒設系統提示詞")
    wait(t2["id"], ("done", "failed"))
    check("  沒設系統提示詞就不加那一段", "對話設定" not in REQS[REQS_SINCE[0]]["messages"][0]["content"])
    check("  系統提示詞有長度上限", len(x.agent_system_extra("字" * 20000)) < x.AGENT_SYSTEM_EXTRA + 200)

    # ================================================================ 4. 統計
    tk = x.AGENT_TASKS[t["id"]]
    stats = [e for e in tk.log if e.get("type") == "stats"]
    check("一輪結束記一行統計：步數、tokens、模型", len(stats) == 1 and stats[0]["steps"] == 2 and stats[0]["tokens_in"] == 200
          and stats[0]["tokens_out"] == 40 and stats[0]["model"] and "secs" in stats[0], stats)
    check("  任務帶著累計tokens（即時狀態列用）", t.get("tokens", {}).get("in") == 200, t.get("tokens"))
    tt = types.SimpleNamespace(lock=threading.Lock(), tok={"in": 0, "out": 0, "approx": False})
    x.agent_meter(tt, {"timings": {"prompt_n": 50, "predicted_n": 7}})
    x.agent_meter(tt, {"chunks": 9})
    check("  沒有usage時用llama.cpp的timings；都沒有就用串流片段估（標成約）", tt.tok == {"in": 50, "out": 16, "approx": True}, tt.tok)

    # ================================================================ 2. 進行中補充
    SCRIPT[:] = [("slow", say("", call("write_file", path="a.txt", content="A")), 2.5), say("", call("finish", summary="做完了"))]
    st, t = start(model, "建a.txt")
    tid = t["id"]
    wait_model()
    st, i1 = req("POST", f"/api/agent/tasks/{tid}/insert", {"text": "順便建b.txt"})
    st2, i2 = req("POST", f"/api/agent/tasks/{tid}/insert", {"text": "這條要撤回"})
    check("進行中補充：排進佇列", st == 200 and st2 == 200 and [y["text"] for y in req("GET", f"/api/agent/tasks/{tid}")[1]["inserts"]]
          == ["順便建b.txt", "這條要撤回"], (i1, i2))
    st, w = req("POST", f"/api/agent/tasks/{tid}/withdraw", {"id": i2["item"]["id"]})
    check("  撤回：拿回原文", st == 200 and w.get("text") == "這條要撤回", w)
    st, w = req("POST", f"/api/agent/tasks/{tid}/withdraw", {"id": i2["item"]["id"]})
    check("  撤回過的再撤 → 409", st == 409, w)
    check("  空的、太長的補充擋下", req("POST", f"/api/agent/tasks/{tid}/insert", {"text": "  "})[0] == 400
          and req("POST", f"/api/agent/tasks/{tid}/insert", {"text": "字" * (x.AGENT_INSERT_CHARS + 1)})[0] == 400)
    check("  別人的任務不能補充、撤回", x.agent_insert(x.AGENT_TASKS[tid], "eve", "x")[0] == 403
          and x.agent_withdraw(x.AGENT_TASKS[tid], "eve", "x")[0] == 403)
    t = wait(tid, ("done", "failed"))
    nxt = REQS[REQS_SINCE[0] + 1]
    check("  下一步之前交給模型、撤回的不給", t.get("state") == "done" and any("順便建b.txt" in u for u in user_msgs(nxt))
          and not any("這條要撤回" in u for u in user_msgs(nxt)), [u[:60] for u in user_msgs(nxt)])
    tk = x.AGENT_TASKS[tid]
    check("  紀錄裡標成補充、操作清單也記一筆", any(e.get("type") == "user" and e.get("inserted") for e in tk.log)
          and any("中途補充" in o for o in tk.turns[-1]["ops"]), tk.turns[-1]["ops"])
    check("  結束的任務不能再補充（直接送出會接在後面）", req("POST", f"/api/agent/tasks/{tid}/insert", {"text": "再一條"})[0] == 409)
    live = types.SimpleNamespace(user="admin", state="running", inserts=[], updated=0, lock=threading.Lock(), save=lambda: None)
    codes = [x.agent_insert(live, "admin", f"第{i}條")[0] for i in range(x.AGENT_INSERT_MAX + 1)]
    check(f"  佇列最多{x.AGENT_INSERT_MAX}條", codes[:-1] == [200] * x.AGENT_INSERT_MAX and codes[-1] == 409, codes)

    SCRIPT[:] = [("slow", say("", call("finish", summary="第一次說做完")), 2.5),
                 say("", call("write_file", path="c.txt", content="c")), say("", call("finish", summary="真的做完了"))]
    st, t = start(model, "說做完時還有補充")
    tid = t["id"]
    wait_model()
    req("POST", f"/api/agent/tasks/{tid}/insert", {"text": "再建c.txt"})
    t = wait(tid, ("done", "failed"))
    check("  模型說做完但還有補充：接著照補充做", t.get("state") == "done" and os.path.exists(os.path.join(proj, "c.txt"))
          and x.AGENT_TASKS[tid].summary == "真的做完了", (t.get("state"), x.AGENT_TASKS[tid].summary))

    SCRIPT[:] = [("slow", say("", call("write_file", path="slow.txt", content="x" * 20000)), 10.0)]
    st, t = start(model, "會被停下")
    tid = t["id"]
    wait_model()
    req("POST", f"/api/agent/tasks/{tid}/insert", {"text": "還沒交出去的補充"})
    st, s = req("POST", f"/api/agent/tasks/{tid}/stop", {})
    check("  按停止：還沒交出去的補充回到畫面（放回輸入框）", st == 200 and s.get("leftover") == ["還沒交出去的補充"], s)
    t = wait(tid, ("stopped",))
    time.sleep(0.3)
    t = req("GET", f"/api/agent/tasks/{tid}")[1]
    check("  任務也記著（重新整理後還放得回去）、佇列清空", t.get("leftover") == ["還沒交出去的補充"] and t.get("inserts") == [], t)

    # ================================================================ 3. 完成通知
    st, n = req("GET", "/api/agent/notices")
    states = {i["id"]: i["state"] for i in n.get("items", [])}
    check("完成通知：做完、停下的都有，帶標題與狀態", states.get(tid) == "stopped" and "done" in states.values()
          and all(i.get("title") for i in n["items"]), n)
    check("  任務帶著有沒有未看的通知（畫面看完就清）", req("GET", f"/api/agent/tasks/{tid}")[1].get("notice") is True)
    check("  別人清不掉我的通知", x.agent_notice_ack("eve", list(states)) == 0)
    st, a = req("POST", "/api/agent/notices/ack", {"ids": list(states)})
    check("  看過就清", st == 200 and a.get("cleared") == len(states) and req("GET", "/api/agent/notices")[1]["items"] == [], a)
    check("  不靠localStorage（狀態在主控台）", "localStorage" not in open(os.path.join(HERE, "static", "pages.js"), encoding="utf-8").read()
          .split("async function checkAgentNotices", 1)[1].split("\n}\n", 1)[0])

    # ================================================================ 5. 上下文壓縮
    big = "內容" * 3000
    convo = [{"role": "system", "content": "系統"}]
    for i in range(14):
        convo.append({"role": "assistant", "content": "", "tool_calls": [
            {"id": f"c{i}", "type": "function", "function": {"name": "write_file", "arguments": json.dumps({"path": f"f{i}.html", "content": big})}}]})
        convo.append({"role": "tool", "tool_call_id": f"c{i}", "content": big})
    before = x.convo_size(convo)
    check("壓縮：還沒超過預算就不動", x.agent_compact(convo, before + 1) == 0 and x.convo_size(convo) == before)
    n = x.agent_compact(convo, 30000)
    tools = [m for m in convo if m["role"] == "tool"]
    check("  較早的工具結果只留開頭、最近8個原樣", all(len(m["content"]) < 400 for m in tools[:-8]) and all(m["content"] == big for m in tools[-8:]),
          [len(m["content"]) for m in tools])
    args = [json.loads(m["tool_calls"][0]["function"]["arguments"]) for m in convo if m.get("tool_calls")]
    check("  還不夠就把較早寫檔的內容拿掉、只留路徑", n > 0 and args[0] == {"note": "（內容已省略）", "path": "f0.html"}
          and args[-1].get("content") == big, args[0])
    check("  縮完確實變小", x.convo_size(convo) < before / 2, (before, x.convo_size(convo)))
    pics = [{"role": "user", "content": [{"type": "text", "text": "看圖1"}, {"type": "image_url", "image_url": {"url": "data:,a"}}]},
            {"role": "user", "content": [{"type": "text", "text": "看圖2"}, {"type": "image_url", "image_url": {"url": "data:,b"}}]}]
    c2 = [{"role": "system", "content": "x" * 100}, *pics]
    x.agent_compact(c2, 10)
    check("  較早的圖片拿掉、最近一張留著", c2[1]["content"] == "看圖1（較早的圖片已省略）" and isinstance(c2[2]["content"], list), c2)

    tk = x.AgentTask("admin", "127.0.0.1", "n1", "proj", model, "做網站", "假模型")
    convo = [{"role": "system", "content": "系統"}, {"role": "user", "content": "做網站"}]
    for i in range(12):
        convo += [{"role": "assistant", "content": "", "tool_calls": [{"id": f"s{i}", "type": "function", "function": {"name": "read_file", "arguments": "{}"}}]},
                  {"role": "tool", "tool_call_id": f"s{i}", "content": f"結果{i}"}]
    tail = convo[-10:]
    check("  還不需要摘要時不問模型", x.agent_summarize(tk, list(convo), 10 ** 9, "做網站") is None)
    SCRIPT[:] = [say("已經建立index.html與style.css，下一步要把標題改成藍色並補上頁尾。")]
    n0 = len(REQS)
    r = x.agent_summarize(tk, convo, 100, "做網站")
    check("  快滿了：請模型寫進度摘要，換掉較早的過程", r is True and len(REQS) == n0 + 1 and convo[0]["content"] == "系統"
          and "摘要" in convo[1]["content"] and "做網站" in convo[1]["content"] and "index.html" in convo[1]["content"], convo[:3])
    check("  最近10則原樣保留、不從工具結果中間切", convo[-10:] == tail and convo[2]["role"] == "assistant", [m["role"] for m in convo[:4]])
    check("  摘要的請求不帶工具、不串流", "tools" not in REQS[-1] and not REQS[-1].get("stream"))
    check("  紀錄裡說一聲", any(e.get("type") == "note" and "摘要" in e.get("text", "") for e in tk.log))
    convo2 = [{"role": "system", "content": "系統"}] + [{"role": "user", "content": f"u{i}"} for i in range(20)]
    SCRIPT[:] = [say("短")]
    check("  模型沒寫出摘要 → 回False、對話不動", x.agent_summarize(tk, convo2, 10, "x") is False and len(convo2) == 21)

    for msg in ("This model's maximum context length is 8192 tokens", "the request exceeds the context size", "prompt is too long",
                "n_ctx exceeded"):
        check(f"  上下文爆掉的說法認得：{msg[:30]}", bool(x.CTX_OVER_RX.search(msg)))
    t0 = time.time()
    x.CTX_OVER_RX.search("context " * 20000 + "!")
    x.OUT_TOKENS_RX.search("max " * 20000)
    check("  比對不會回溯（長字串也很快）", time.time() - t0 < 0.5)

    SCRIPT[:] = [(400, {"error": "the request exceeds the context size of 4096 tokens"}), say("", call("finish", summary="好"))]
    st, t = start(model, "上下文爆掉")
    t = wait(t["id"], ("done", "failed"))
    check("上下文爆掉：縮了再試一次就過", t.get("state") == "done" and len(REQS) - REQS_SINCE[0] == 2 and t.get("steps") == 1,
          (t.get("state"), t.get("error"), t.get("steps")))
    SCRIPT[:] = [(400, {"error": "exceeds the context size"}), (400, {"error": "exceeds the context size"})]
    st, t = start(model, "上下文還是不夠")
    t = wait(t["id"], ("done", "failed"))
    check("  縮了還是不夠：講清楚怎麼辦", t.get("state") == "failed" and "上下文" in (t.get("error") or "") and "拆小" in t["error"], t.get("error"))
    SCRIPT[:] = [(400, {"error": "max_tokens must be less than or equal to 4096"}), say("", call("finish", summary="好"))]
    st, t = start(model, "回覆上限太大")
    t = wait(t["id"], ("done", "failed"))
    r1, r2 = REQS[REQS_SINCE[0]], REQS[REQS_SINCE[0] + 1]
    check("  回覆上限太大：改小再試", t.get("state") == "done" and r1["max_tokens"] == x.AGENT_OUT_TOKENS and r2["max_tokens"] == x.AGENT_OUT_MIN,
          (t.get("error"), r1.get("max_tokens"), r2.get("max_tokens")))
    check("  上限的理由寫在常數旁：步數與時間放寬", x.AGENT_MAX_STEPS >= 150 and x.AGENT_MAX_SEC >= 7200)

    # ================================================================ 6. 改動的檔案
    for name in ("old.txt", "edit.txt"):
        with open(os.path.join(proj, name), "w", encoding="utf-8") as fh:
            fh.write("原本的內容\n")
    SCRIPT[:] = [say("", call("write_file", path="new.txt", content="新的"), call("write_file", path="old.txt", content="蓋掉"),
                     call("edit_file", path="edit.txt", old_text="原本", new_text="改過")),
                 say("", call("write_file", path="new.txt", content="新的第二版")), say("", call("finish", summary="好"))]
    st, t = start(model, "改檔案")
    t = wait(t["id"], ("done", "failed"))
    acts = {f["path"]: f["action"] for f in t.get("files") or []}
    check("改動的檔案：新建、覆蓋、修改分開標（同一件裡先建再寫還是新建）",
          acts == {"new.txt": "created", "old.txt": "overwritten", "edit.txt": "modified"}, acts)
    ft = types.SimpleNamespace(lock=threading.Lock(), files={"tmp.txt": "created"})
    x._mark_files(ft, {"a.txt": (1, 1), "b.txt": (1, 1), "gone/x.txt": (1, 1), "gone": "dir", "tmp.txt": (1, 1)},
                  {"a.txt": (2, 2), "b.txt": (1, 1), "c.txt": (1, 1), "newdir": "dir"})
    check("  指令前後比：修改、刪除、新建、新建資料夾；這件裡先建後刪的拿掉",
          ft.files == {"a.txt": "modified", "c.txt": "created", "newdir": "mkdir", "gone": "deleted"}
          or ft.files == {"a.txt": "modified", "c.txt": "created", "newdir": "mkdir", "gone": "deleted", "gone/x.txt": "deleted"}, ft.files)
    ft = types.SimpleNamespace(lock=threading.Lock(), files={})
    x._mark_files(ft, None, {"a.txt": (1, 1)})
    check("  列不完整（被截斷）時不亂標", ft.files == {})

    tid = t["id"]
    st, o = req("POST", f"/api/agent/tasks/{tid}/open", {"path": "new.txt"})
    check("點檔名：看網頁的人不在那台（不是桌面版）→ 409、不叫桌面打開", st == 409 and not OPENED, (st, o))
    st, f = req("GET", "/api/node/n1/agent/folders")
    check("  工作資料夾清單說不能直接打開（畫面改給路徑與複製）", st == 200 and f.get("can_open") is False, f)
    st, o = req("POST", "/api/node/n1/agent/folder/open", {"folder": "proj"})
    check("  資料夾路徑也一樣 → 409、回路徑讓人複製", st == 409 and o.get("path", "").endswith("proj"), o)
    x.DESKTOP, keep = True, x.node_on_this_machine
    x.node_on_this_machine = lambda host: True
    try:
        st, f = req("GET", "/api/node/n1/agent/folders")
        check("桌面版、代理在這台、人也在這台：可以直接打開", f.get("can_open") is True, f)
        st, o = req("POST", f"/api/agent/tasks/{tid}/open", {"path": "new.txt"})
        check("  點檔名：用預設程式打開那個檔", st == 200 and OPENED and OPENED[-1].get("file") is True
              and os.path.realpath(OPENED[-1]["path"]) == os.path.realpath(os.path.join(proj, "new.txt")), (st, o, OPENED))
        with open(os.path.join(proj, "run.sh"), "w") as fh:
            fh.write("echo hi\n")
        st, o = req("POST", f"/api/agent/tasks/{tid}/open", {"path": "run.sh"})
        check("  會執行的檔案不直接開，改開所在的資料夾", st == 200 and o.get("folder") is True and not OPENED[-1].get("file")
              and os.path.realpath(OPENED[-1]["path"]) == os.path.realpath(proj), (o, OPENED[-1]))
        for bad in ("../../etc/hosts", "/etc/hosts", "nope.txt"):
            st, o = req("POST", f"/api/agent/tasks/{tid}/open", {"path": bad})
            check(f"  工作資料夾外或不存在的不開：{bad}", st in (400, 404), (st, o))
        st, o = req("POST", "/api/node/n1/agent/folder/open", {"folder": "proj"})
        check("  資料夾路徑按下去：用檔案總管打開工作資料夾", st == 200 and os.path.realpath(OPENED[-1]["path"]) == os.path.realpath(proj), (st, o))
        A.desktop_call = lambda *a, **k: (404, {"error": "沒有這個資料夾"}) if (a[2] or {}).get("file") else fake_desktop(*a, **k)
        st, o = req("POST", f"/api/agent/tasks/{tid}/open", {"path": "new.txt"})
        check("  桌面小幫手是舊版（只會開資料夾）：改開所在的資料夾", st == 200 and o.get("folder") is True, o)
    finally:
        x.DESKTOP, x.node_on_this_machine, A.desktop_call = False, keep, fake_desktop

    # ================================================================ 7. 產圖產影片
    check("產出放哪：預設media/、給資料夾用編號、給檔名換成正確副檔名、多張加序號",
          [x._media_dest("", "png", 1, 0, "j1"), x._media_dest("assets/", "png", 2, 1, "j1"), x._media_dest("a/b.jpg", "png", 2, 0, "j"),
           x._media_dest("a/b.jpg", "png", 2, 1, "j"), x._media_dest("intro", "webm", 1, 0, "j")]
          == ["media/j1.png", "assets/j1_2.png", "a/b.png", "a/b_2.png", "intro.webm"])
    w, h = x._media_size({"width": 1024, "height": 1024}, 16 / 9)
    check("  比例換算：像素總量不變、16的倍數", w > h and w % 16 == 0 and h % 16 == 0 and abs(w * h - 1024 * 1024) < 1024 * 1024 * 0.05, (w, h))

    SCRIPT[:] = [say("", call("finish", summary="好"))]
    st, t = start(model, "沒開畫圖")
    wait(t["id"], ("done", "failed"))
    check("  沒打開「畫圖／影片」：沒有產圖工具", "generate_image" not in tool_names(REQS[REQS_SINCE[0]]))
    SCRIPT[:] = [say("", call("finish", summary="好"))]
    st, t = start(model, "僅限查看", media=True, mode="read")
    wait(t["id"], ("done", "failed"))
    check("  「僅限查看」打開了也沒有", "generate_image" not in tool_names(REQS[REQS_SINCE[0]]))

    SD["gen"].clear()
    SCRIPT[:] = [say("", call("generate_image", prompt="a red cat on a sofa", count=2, aspect="16:9", save_to="assets/cat.jpg")),
                 say("", call("generate_video", prompt="the cat jumps", seconds=2, orientation="portrait")),
                 say("", call("finish", summary="好"))]
    st, t = start(model, "做配圖與短片", media=True)
    t = wait(t["id"], ("done", "failed"))
    r0 = REQS[REQS_SINCE[0]]
    check("打開「畫圖／影片」：有產圖、產影片工具，系統提示講怎麼用", {"generate_image", "generate_video"} <= tool_names(r0)
          and "generate_image" in r0["messages"][0]["content"], tool_names(r0))
    g_img, g_vid = SD["gen"][0], SD["gen"][1]
    check("  產圖走畫圖流程：挑能直接產的模型（不挑一定要先給圖的）、張數、比例、記是誰產的",
          g_img["model"] == "flux" and g_img["count"] == 2 and g_img["width"] > g_img["height"] and g_img["by"] == "admin", g_img)
    check("  產影片：直式、影格數照模型規則（8n+1）", g_vid["model"] == "ltx" and g_vid["height"] > g_vid["width"]
          and (g_vid["frames"] - 1) % 8 == 0 and g_vid["fps"] == 24, g_vid)
    acts = {f["path"]: f["action"] for f in t.get("files") or []}
    check("  產出放進工作資料夾，副檔名照實際格式，列在改動的檔案",
          t.get("state") == "done" and acts.get("assets/cat.png") == "created" and acts.get("assets/cat_2.png") == "created"
          and acts.get("media/abcd1234.webm") == "created" and os.path.exists(os.path.join(proj, "assets", "cat_2.png")), (t.get("error"), acts))
    res = [e for e in x.AGENT_TASKS[t["id"]].log if e.get("type") == "result" and e.get("tool") == "generate_image"]
    check("  紀錄裡看得到產出的縮圖", res and str(res[0].get("image", "")).startswith("data:image/png;base64,"), res)
    audits = [r for r in x.STORE.audit_list(limit=500) if r["action"] == "agent.media"]
    check("  寫進稽核紀錄（模型、尺寸、產出編號）", len(audits) >= 2 and all(r["ok"] and r["detail"].get("job") for r in audits), audits)

    SD["block"] = True
    SCRIPT[:] = [say("", call("generate_image", prompt="x")), say("", call("finish", summary="好"))]
    st, t = start(model, "記憶體不夠", media=True)
    t = wait(t["id"], ("done", "failed"))
    SD["block"] = False
    res = [e for e in x.AGENT_TASKS[t["id"]].log if e.get("type") == "result" and e.get("tool") == "generate_image"]
    check("  准入檢查擋下：把原因告訴模型（任務不中斷）", res and not res[0]["ok"] and "只剩2 GiB" in res[0]["text"], res)
    off = types.SimpleNamespace(media=False)
    check("  這一輪沒打開還硬叫 → 拒絕", "error" in x.agent_media(off, "image", {"prompt": "x"}, 0))

    # 代理端：把產出複製進工作資料夾
    os.makedirs(A.GEN_DIR, exist_ok=True)
    with open(os.path.join(A.GEN_DIR, "beef0001.png"), "wb") as fh:
        fh.write(PNG)
    with open(os.path.join(TMP, "secret.png"), "wb") as fh:
        fh.write(b"secret")
    A.sd_jobs_list()
    with A._GEN_LOCK:
        A._GEN["jobs"] += [{"id": "beef0001", "state": "done", "by": "admin", "outs": ["beef0001.png"]},
                           {"id": "beef0002", "state": "done", "by": "admin", "outs": ["../../secret.png"]}]
    code, o = A.agent_save_gen("proj", "pics/hero.jpg", "beef0001", 0, "admin")
    check("代理：產出複製進工作資料夾、副檔名照實際格式", code == 200 and o["path"] == "pics/hero.png" and o["created"]
          and open(os.path.join(proj, "pics", "hero.png"), "rb").read() == PNG, (code, o))
    check("  別人的產出不給複製", A.agent_save_gen("proj", "x.png", "beef0001", 0, "eve")[0] == 404)
    check("  產出編號不對、第幾張超出", A.agent_save_gen("proj", "x.png", "../x", 0, "admin")[0] == 400
          and A.agent_save_gen("proj", "x.png", "beef0001", 5, "admin")[0] == 404)
    check("  產出紀錄指到作品資料夾外面 → 不複製", A.agent_save_gen("proj", "x.png", "beef0002", 0, "admin")[0] == 404)
    check("  放到工作資料夾外面 → 擋下", A.agent_save_gen("proj", "../../x.png", "beef0001", 0, "admin")[0] == 400)

    # ================================================================ 畫面：拿掉功能就會失敗
    js = open(os.path.join(HERE, "static", "pages.js"), encoding="utf-8").read()
    app = open(os.path.join(HERE, "static", "app.js"), encoding="utf-8").read()
    css = open(os.path.join(HERE, "static", "style.css"), encoding="utf-8").read()
    check("畫面：附件按鈕、拖檔、貼上截圖、送出時才上傳", all(s in js for s in ('"附件"', 'addEventListener("drop"', 'addEventListener("paste"',
                                                                         "截圖${stamp}", "/agent/upload`", "uploadAtt(fSel.value)")))
    check("  進行中送出變成補充，排隊中的可撤回，停止時放回輸入框", all(s in js for s in ('"補充"', "/insert`", "/withdraw`", "restoreLeft(cur, r.leftover)")))
    check("  完成通知：每次自動更新時問主控台，正在看的那件不另外跳", "checkAgentNotices()" in app and "S.agentWatch === x.id" in js
          and "/api/agent/notices/ack" in js)
    check("  一輪的統計與即時tokens", "function agentStats" in js and 'x.type === "stats"' in js and "tokens`" in js)
    check("  改動的檔案五種標示、點檔名打開或在網頁上看", all(s in js for s in ('"新建"', '"覆蓋"', '"修改"', '"刪除"', '"新建資料夾"',
                                                                             "agentPreviewFile(", "/open`")))
    check("  資料夾路徑：能開才是按鈕，否則路徑加複製", "folders.can_open ? el(\"button\"" in js and '"複製路徑"' in js and "/agent/folder/open`" in js)
    check("  畫圖／影片開關、帶上對話設定的系統提示詞", '"畫圖／影片"' in js and "chatDefaults().system" in js and "media: !!S.agentMedia" in js)
    check("  輸入框附近隱藏的列真的會藏起來", ".chat-docs[hidden]" in css and ".agent-stats" in css and ".folder-path" in css)

    srv.shutdown()
    fake.shutdown()
    print("\n全部通過" if OK else "\n有項目失敗")
    return 0 if OK else 1


if __name__ == "__main__":
    sys.exit(main())
