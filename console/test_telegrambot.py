#!/usr/bin/env python3
"""Telegram機器人的整條路：本機假的Bot API伺服器，不連真的Telegram。
涵蓋：加機器人、一次性綁定、陌生人與群組完全不回應、交辦、補充、接著交代、核准與拒絕（按鈕綁任務與內容、只能用一次、會過期）、
長指令附全文、傳檔與大小上限、/status、/stop、關機期間的訊息不執行、重啟不重做、停用與改密碼、管理者關閉、權杖不外洩。
跑法：python3 test_telegrambot.py（不連外）
"""
import json
import os
import re
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TOKEN = "123456789:" + "AAtestTokenForFakeServerOnly_000-xyz"
ME, OTHER = 777001, 888002
INBOX, SENT, FAIL = [], [], {}
COND = threading.Condition()


class FakeTelegram(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def reply(self, code, obj):
        b = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_POST(self):  # noqa: N802
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        m = re.fullmatch(r"/bot([^/]+)/(\w+)", self.path)
        if not m or m.group(1) != TOKEN:
            return self.reply(401, {"ok": False, "description": f"Unauthorized {self.path}"})
        method = m.group(2)
        if FAIL.get(method):
            code, obj = FAIL[method].pop(0)
            return self.reply(code, obj)
        if method == "getMe":
            return self.reply(200, {"ok": True, "result": {"id": 1, "is_bot": True, "username": "ming_helper_bot"}})
        if method == "getUpdates":
            b = json.loads(raw)
            end = time.time() + min(b["timeout"], 1)
            with COND:
                while True:
                    got = [u for u in INBOX if u["update_id"] >= b["offset"]]
                    if got or time.time() > end:
                        return self.reply(200, {"ok": True, "result": got[:b["limit"]]})
                    COND.wait(0.2)
        if method == "sendDocument":
            mark = self.headers["Content-Type"].split("boundary=")[1].encode()
            rec = {}
            for part in raw.split(b"--" + mark)[1:-1]:
                head, body = part.strip(b"\r\n").split(b"\r\n\r\n", 1) if b"\r\n\r\n" in part else (part, b"")
                name = re.search(rb'name="([^"]+)"', head).group(1).decode()
                fn = re.search(rb'filename="([^"]+)"', head)
                if fn:
                    rec["file"] = (fn.group(1).decode(), part.split(b"\r\n\r\n", 1)[1][:-2])
                else:
                    rec[name] = body.decode()
        else:
            rec = json.loads(raw)
        with COND:
            SENT.append((method, rec))
            n = len(SENT)
        return self.reply(200, {"ok": True, "result": {"message_id": 1000 + n}})


fake = ThreadingHTTPServer(("127.0.0.1", 0), FakeTelegram)
threading.Thread(target=fake.serve_forever, daemon=True).start()
os.environ["XCONSOLE_TELEGRAM_TEST"] = f"http://127.0.0.1:{fake.server_address[1]}"

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import test_phone_api as P  # noqa: E402

x, T, A, check, say, call, SCRIPT, until = P.x, P.T, P.A, P.check, P.say, P.call, P.SCRIPT, P.until
import telegrambot as B  # noqa: E402

SEQ = [100]


def tell(text=None, who=ME, chat=None, kind="private", ago=0, **extra):
    """某個人傳訊息給機器人。回送出之前已經有幾則回應。"""
    with COND:
        SEQ[0] += 1
        n = len(SENT)
        INBOX.append({"update_id": SEQ[0], "message": {"message_id": SEQ[0], "from": {"id": who, "first_name": "小明", "is_bot": False},
                                                       "chat": {"id": chat or who, "type": kind}, "date": int(time.time() - ago),
                                                       **({"text": text} if text is not None else {}), **extra}})
        COND.notify_all()
    return n


def press(data, who=ME, mid=1, chat=None, kind="private"):
    with COND:
        SEQ[0] += 1
        n = len(SENT)
        INBOX.append({"update_id": SEQ[0], "callback_query": {"id": "cb", "from": {"id": who}, "data": data,
                                                              "message": {"message_id": mid, "chat": {"id": chat or who, "type": kind}}}})
        COND.notify_all()
    return n


def heard(n, want, sec=15):
    """第n則之後有沒有出現含want的回應。"""
    return until(lambda: next(((m, r, n + i + 1001) for i, (m, r) in enumerate(SENT[n:]) if want in (r.get("text") or r.get("caption") or "")), None), sec)


def keys(rec):
    return [b["callback_data"] for b in rec["reply_markup"]["inline_keyboard"][0]]


def quiet(n, sec=2.5):
    time.sleep(sec)
    return [r for m, r in SENT[n:]]


def main():
    admin, user = P.setup()
    user("/api/node/n1/agent/folders/create", {"name": "小明的"})
    threading.Thread(target=x.BOTS.loop, daemon=True).start()

    check("測試用的伺服器位址只收本機", B.test_host() and not [v for v in ("https://evil.example.com", "http://127.0.0.1.evil.com:80", "http://10.0.0.1:99")
                                              if os.environ.update(XCONSOLE_TELEGRAM_TEST=v) or B.test_host()])
    os.environ["XCONSOLE_TELEGRAM_TEST"] = f"http://127.0.0.1:{fake.server_address[1]}"

    # ---- 加機器人與綁定
    check("權杖格式不對：講清楚", user("/api/telegram/add", {"token": "abc"})[0] == 400)
    st, o = user("/api/telegram/add", {"token": TOKEN.replace("xyz", "abc")})
    check("Telegram不認的權杖：講清楚，錯誤裡沒有權杖", st == 400 and "不認" in o["error"] and TOKEN[:20] not in json.dumps(o), o)
    st, o = user("/api/telegram/add", {"token": TOKEN})
    check("加機器人：給綁定連結與QR碼，不回權杖", st == 200 and o["url"].startswith("https://t.me/ming_helper_bot?start=") and o["qr"] and TOKEN not in json.dumps(o), o)
    cid, code = o["id"], o["url"].split("start=")[1]
    v = user("/api/phone")[1]["bots"][0]
    check("  設定頁看得到正在等綁定，一樣不回權杖", v["binding"] and not v["owner"] and TOKEN not in json.dumps(user("/api/phone")[1]), v)
    check("  沒綁定前當推送管道用：講清楚還沒綁定", "還沒綁定" in user(f"/api/push/{cid}/test", {})[1].get("error", ""))
    check("別人碰不到我的機器人", admin(f"/api/telegram/{cid}/bind", {})[0] == 404 and admin(f"/api/telegram/{cid}/unbind", {})[0] == 404 and admin("/api/phone")[1]["bots"] == [])
    n = tell("/start " + "A" * 22, who=OTHER)
    tell("在嗎", who=OTHER)
    tell(f"/start {code}", who=OTHER, chat=-1001, kind="supergroup")
    check("綁定前陌生人、猜錯的綁定碼、群組：完全不回應", quiet(n) == [])
    n = tell(f"/start {code}")
    check("用綁定碼綁定成功，說明還差哪一步", heard(n, "綁定好了") and heard(n, "工作資料夾與模型"))
    v = user("/api/phone")[1]["bots"][0]
    check("  電腦上看得到綁的是誰", v["owner"] == "小明" and not v["binding"], v)
    check("  推送管道自動填好對象，兩邊是同一份設定", user("/api/schedules")[1]["channels"][0]["chat_id"] == str(ME))
    st, o = user("/api/push/telegram/chats", {"id": cid})
    check("  收訊息中按「查找」不會跟機器人搶", st == 200 and o["chats"][0]["id"] == str(ME), o)
    n = tell(f"/start {code}", who=OTHER)
    tell("幫我列出檔案", who=OTHER)
    tell("幫我列出檔案", who=ME, chat=-1001, kind="group")
    press("y:0000000000000000", who=OTHER)
    check("綁定碼只能用一次；陌生人、群組裡的本人、陌生人按按鈕都不回應", quiet(n) == [])

    # ---- 交辦
    n = tell("整理報表")
    check("還沒選資料夾與模型：講清楚去哪裡選", heard(n, "還沒選"))
    check("不能選別人的資料夾", user(f"/api/telegram/{cid}/save", {"node": "n1", "folder": "不是我的", "target": "slot:n1:work"})[0] == 404)
    check("選好資料夾與模型", user(f"/api/telegram/{cid}/save", {"node": "n1", "folder": "小明的", "target": "slot:n1:work"})[0] == 200)
    long_text = "長" * 5000
    SCRIPT[:] = [say("", call("write_file", path="報告.md", content="# 報告")), say("", call("write_file", path="長.txt", content=long_text)),
                 say("", call("finish", summary="報告寫好了"))]
    n = tell("整理報表")
    check("交辦：開始做", heard(n, "開始做了"))
    m, r, mid = heard(n, "要寫入報告.md")
    check("寫檔前問：有檔名、內容與兩個按鈕", "# 報告" in r["text"] and [b["text"] for b in r["reply_markup"]["inline_keyboard"][0]] == ["允許", "拒絕"], r)
    check("  還沒按之前沒有寫", not os.path.exists(os.path.join(A.AGENT_ROOT, "小明的", "報告.md")))
    yes, no = keys(r)
    k = press(yes, who=OTHER)
    check("  別人拿到按鈕代號也沒用", quiet(k, 1.5) == [] and not os.path.exists(os.path.join(A.AGENT_ROOT, "小明的", "報告.md")))
    press(yes, mid=mid)
    check("按允許：寫了", heard(n, "已允許") and until(lambda: os.path.exists(os.path.join(A.AGENT_ROOT, "小明的", "報告.md"))))
    m, r, mid2 = heard(n, "要寫入長.txt")
    doc = next(rec for meth, rec in SENT[n:] if meth == "sendDocument")
    check("內容太長：全文另外附檔，訊息請人先看檔案", "全文在上面的檔案" in r["text"] and long_text[:3800] in doc["file"][1].decode() and len(r["text"]) < 4096, r["text"][-80:])
    k = press(yes, mid=mid)
    check("上一題的允許再按一次：沒有用", heard(k, "已經回答過") and not os.path.exists(os.path.join(A.AGENT_ROOT, "小明的", "長.txt")))
    k = tell("/status")
    check("/status：講得出在等什麼、做了多久", heard(k, "等你決定"))
    k = tell("順便加上日期")
    check("進行中再傳一句：當成補充", heard(k, "補充"))
    press(keys(r)[1], mid=mid2)
    check("按拒絕：沒有寫", heard(n, "已拒絕") and not os.path.exists(os.path.join(A.AGENT_ROOT, "小明的", "長.txt")))
    SCRIPT[:] = SCRIPT[-1:] or [say("", call("finish", summary="報告寫好了"))]
    got = heard(n, "報告寫好了") or heard(n, "完成")
    check("做完：回傳結果", got)
    f = until(lambda: next((rec for meth, rec in SENT[n:] if meth == "sendDocument" and rec["file"][0] == "報告.md"), None))
    check("  做出來的檔案一起傳，被拒絕的那個沒有", f and f["file"][1] == "# 報告".encode() and not [1 for meth, rec in SENT[n:] if meth == "sendDocument" and rec["file"][0] == "長.txt"])
    check("操作紀錄標明是Telegram，寫得出允許與拒絕", {True, False} <= {json.loads(a["detail"])["allow"] if isinstance(a["detail"], str) else a["detail"]["allow"]
                                                     for a in x.STORE.audit_list(80) if a["action"] == "agent.approve" and a["ip"] == "Telegram"})

    # ---- 接著交代、停止
    SCRIPT[:] = [say("", call("write_file", path="報告.md", content="第二版"))]
    k = tell("標題改短一點", reply_to_message={"message_id": got[2]})
    m, r, mid = heard(k, "要寫入報告.md")
    mine = [t for t in x.AGENT_TASKS.values() if t.user == P.USER]
    check("直接回覆結果：接著同一件工作做", len(mine) == 1 and len(mine[0].turns) == 2, len(mine))
    k = tell("/stop")
    check("/stop：停下來", heard(k, "已經停下來") and mine[0].state == "stopped")
    k2 = press(keys(r)[0], mid=mid)
    check("  停掉之後再按允許：不會做", heard(k2, "沒有在等核准") or heard(k2, "已經回答過"))
    check("  檔案沒有被改", open(os.path.join(A.AGENT_ROOT, "小明的", "報告.md"), encoding="utf-8").read() == "# 報告")
    k = tell("/stop")
    check("沒有在做的工作時/stop：講清楚", heard(k, "現在沒有"))

    # ---- 背景瀏覽器與背景指令：問的內容要跟電腦上看到的一樣完整
    web = {"id": "1", "tool": "browser", "need": "submit", "by": "主持人", "ask": {"to": "https://a.test/send", "page": "https://a.test/", "label": "送出登記",
           "fields": [["姓名", "王小明"], ["", "其他"]], "body": "k=v"}}
    box = type("T", (), {"folder": "web"})()
    head, body, _ = B.ask_text(box, web)
    check("在網頁上送出：講清楚送到哪裡、送什麼", "在網頁上送出資料" in head and all(w in body for w in ("https://a.test/send", "送出登記", "姓名：王小明", "沒有名稱的欄位", "k=v")), (head, body))
    check("  下載與看本機網頁也認得", "下載" in B.ask_text(box, {**web, "need": "download", "ask": {"url": "https://a.test/f.zip"}})[0]
          and "https://a.test/f.zip" in B.ask_text(box, {**web, "need": "download", "ask": {"url": "https://a.test/f.zip"}})[1])
    check("  背景指令有註明", "在背景執行" in B.ask_text(box, {"tool": "run_command", "command": "npm run dev", "bg": True})[0])
    shown = B.remote.pending_view(web)
    check("  手機頁拿到同一份內容", shown["text"] == body and shown["head"] and "text" not in web)

    # ---- 過期、內容換過
    SCRIPT[:] = [say("", call("write_file", path="d.txt", content="D"))]
    k = tell("再一件")
    m, r, mid = heard(k, "要寫入d.txt")
    x.BOTS.asks[keys(r)[0][2:]]["exp"] = 0
    k2 = press(keys(r)[0], mid=mid)
    again = heard(k2, "要寫入d.txt")
    check("按鈕過期：不做，重新問一次", again and not os.path.exists(os.path.join(A.AGENT_ROOT, "小明的", "d.txt")))
    t = next(t for t in x.AGENT_TASKS.values() if t.state == "waiting_approval")
    t.pending["preview"] = "被換掉的內容"
    k3 = press(keys(again[1])[0], mid=again[2])
    check("動作內容跟當初問的不一樣：不做", heard(k3, "換成別的") and t.state == "waiting_approval")
    tell("/stop")
    until(lambda: t.state == "stopped")

    # ---- 傳檔設定與上限
    SCRIPT[:] = [say("", call("write_file", path="大.bin", content="x")), say("", call("finish", summary="好了"))]
    keep, B.remote.read_file.__defaults__ = B.remote.read_file.__defaults__, (10,)
    k = tell("做大檔")
    press(keys(heard(k, "要寫入大.bin")[1])[0])
    until(lambda: os.path.exists(os.path.join(A.AGENT_ROOT, "小明的", "大.bin")))
    with open(os.path.join(A.AGENT_ROOT, "小明的", "大.bin"), "wb") as fh:
        fh.write(b"y" * 100)
    got = heard(k, "這些沒有傳")
    check("超過大小上限：不傳，講清楚去哪裡拿", got and "大.bin" in got[1]["text"] and "電腦" in got[1]["text"], SENT[k:])
    B.remote.read_file.__defaults__ = keep
    user(f"/api/telegram/{cid}/save", {"node": "n1", "folder": "小明的", "target": "slot:n1:work", "files": False})
    SCRIPT[:] = [say("", call("write_file", path="e.txt", content="E")), say("", call("finish", summary="好了"))]
    k = tell("不傳檔")
    press(keys(heard(k, "要寫入e.txt")[1])[0])
    check("關掉自動傳檔：只列檔名", heard(k, "你設定不自動傳檔案") and not [1 for meth, _ in SENT[k:] if meth == "sendDocument"])

    # ---- 關機期間、轉傳、非文字、重啟
    k = tell("昨天交代的", ago=3600)
    check("太久以前送出的：不執行，請他再送一次", heard(k, "沒有執行") and not [t for t in x.AGENT_TASKS.values() if t.prompt == "昨天交代的"])
    k = tell("轉傳的指令", forward_date=int(time.time()))
    check("轉傳的內容不當成交代", heard(k, "轉傳"))
    k = tell(None, photo=[{}])
    check("傳圖片：講清楚只看得懂文字", heard(k, "只看得懂文字"))
    k = tell("/reboot")
    check("不認得的指令：列出能用的", heard(k, "/status"))
    key = next(iter(x.BOTS.pollers.values())).key
    until(lambda: x.BOTS.offset(key) == SEQ[0] + 1)
    fresh = B.Hub(x, x.telegram_chans, x.chan_put, lambda: False, x.BOTS.state_file)
    check("重啟之後從上次讀到的地方接著，不會重做", fresh.offset(key) == SEQ[0] + 1 and os.stat(x.BOTS.state_file).st_mode & 0o77 == 0 if os.name != "nt" else True)
    check("  記錄檔裡沒有權杖", TOKEN not in open(x.BOTS.state_file, encoding="utf-8").read())

    # ---- 電腦上交辦的也通知
    user(f"/api/telegram/{cid}/save", {"node": "n1", "folder": "小明的", "target": "slot:n1:work", "notify": True, "files": False})
    SCRIPT[:] = [say("", call("write_file", path="f.txt", content="F")), say("", call("finish", summary="電腦交辦的做完了"))]
    k = len(SENT)
    st, t = user("/api/agent/tasks", {"node": "n1", "folder": "小明的", "model": {"kind": "local", "node": "n1", "slot": "work"}, "prompt": "電腦上交辦"})
    r = heard(k, "要寫入f.txt")
    check("電腦上交辦的工作也能在Telegram核准", bool(r))
    user(f"/api/agent/tasks/{t['id']}/approve", {"allow": True})
    k2 = press(keys(r[1])[0], mid=r[2])
    check("  電腦上先按了，手機再按不會重複", heard(k2, "沒有在等核准") or heard(k2, "已經處理過"))
    check("  做完也通知", heard(k, "電腦交辦的做完了"))

    # ---- 出錯、停用、關閉
    FAIL["getUpdates"] = [(409, {"ok": False, "description": "Conflict"})] * 3
    check("另一個程式在收同一個機器人的訊息：設定頁講清楚", until(lambda: "另一個程式" in (user("/api/phone")[1]["bots"][0]["error"] or ""), 10))
    FAIL.clear()
    x.BOTS.pollers[TOKEN].quit.set()
    time.sleep(1)
    x.BOTS.wake.set()
    until(lambda: TOKEN in x.BOTS.pollers and x.BOTS.pollers[TOKEN].is_alive() and not x.BOTS.errors, 15)
    err = B.Api(TOKEN).clean(f"連不到 /bot{TOKEN}/x")
    check("錯誤訊息遮掉權杖", TOKEN not in err and "＊＊＊" in err)
    st, o = user("/api/push/save", {"id": cid, "kind": "telegram", "name": "改名", "chat_id": str(ME)})
    check("在推送管道改名：綁定還在", st == 200 and user("/api/phone")[1]["bots"][0]["owner"] == "小明", o)
    assert user("/api/account/password", {"old": "ming-first-pw-1", "new": "ming-second-pw-2"})[0] == 200
    user = P.Web(P.USER, "ming-second-pw-2")
    x.BOTS.wake.set()
    k = tell("改密碼之後")
    check("改密碼之後：不再聽，設定頁提示要重新綁定", quiet(k) == [] and user("/api/phone")[1]["bots"][0]["stale"])
    st, o = user(f"/api/telegram/{cid}/bind", {})
    INBOX.clear()
    k = tell(o["command"])
    check("  重新綁定之後又能用", heard(k, "綁定好了"))
    admin(f"/api/users/{P.USER}/update", {"disabled": True})
    k = tell("/status")
    check("帳號停用：立刻不回應", quiet(k) == [])
    admin(f"/api/users/{P.USER}/update", {"disabled": False})
    until(lambda: TOKEN in x.BOTS.pollers)
    admin("/api/phone/settings", {"telegram": False})
    check("管理者關掉Telegram：停止收訊息，也不能再設定", until(lambda: not x.BOTS.pollers) is True and P.Web(P.USER, "ming-second-pw-2")(f"/api/telegram/{cid}/bind", {})[0] == 403)
    k = tell("/status")
    check("  關掉之後不回應", quiet(k) == [])
    logs = json.dumps(x.STORE.audit_list(500), ensure_ascii=False, default=str)
    check("操作紀錄裡沒有權杖與綁定碼", TOKEN not in logs and code not in logs)
    check("資料庫裡權杖是密文", all(r["body"].startswith("enc:v1:") for r in x.STORE.sealed_rows("push_channels")))


if __name__ == "__main__":
    main()
    print("\n全部通過" if T.OK else "\n有項目失敗")
    sys.stdout.flush()
    os._exit(0 if T.OK else 1)
