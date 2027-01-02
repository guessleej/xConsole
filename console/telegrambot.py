"""Telegram機器人：用訊息交辦Agent、收結果與檔案、在手機上按允許或拒絕。

主控台以長輪詢向Telegram拿訊息，不必對外開洞。只認綁定的那個人的私訊，其他一律不回應。
權杖依官方規定放在網址裡，那個網址只在Api裡組，錯誤一律先遮掉再往外送。
"""
import hashlib
import json
import os
import re
import secrets
import threading
import time
import urllib.parse

import chattools
import remote

HOST = "https://api.telegram.org"
POLL_SEC = 25
STALE = 600                        # 超過這麼久以前送出的訊息不執行
ASK_TTL = 900
BIND_TTL = 600
TEXT = 3800                        # Telegram一則最多4096字，留一點給標題
FILES_MAX = 5
SENT_MAX = 2000                    # 記得送過哪些檔案，同一份不重送
HELP = ("直接打字就是交辦一件工作，例如「把報價單.csv整理成摘要.md」。\n\n"
        "/status　看現在做到哪裡\n/stop　停掉正在做的工作\n/help　看這份說明\n\n"
        "工作進行中再傳一句，會當成補充。做完之後直接「回覆」結果那一則，就是接著交代。\n"
        "寫檔、執行指令與刪檔都會先問你，按「允許」才會做。")
BUTTONS = {"y": True, "n": False}


def test_host():
    """測試用的假伺服器：只收這台電腦自己的位址，設成別的一律當作沒設。"""
    url = os.environ.get("XCONSOLE_TELEGRAM_TEST") or ""
    return url if re.fullmatch(r"http://127\.0\.0\.1:\d{2,5}", url) else None


class ApiError(Exception):
    def __init__(self, msg, code=0, wait=0):
        super().__init__(msg)
        self.code, self.wait = code, wait


class Api:
    def __init__(self, token):
        self.token = token

    def _send(self, method, payload=None, data=None, ctype=None, timeout=30):
        fake = test_host()
        try:
            code, raw = chattools.request_bytes("POST", f"{fake or HOST}/bot{self.token}/{method}", payload, {"Content-Type": ctype} if ctype else None,
                                                timeout, (lambda ip: ip == "127.0.0.1") if fake else chattools.ip_ok, 4 << 20, data)
            out = json.loads(raw or b"{}")
        except chattools.FetchError as exc:
            raise ApiError(self.clean(str(exc))) from None
        except ValueError:
            raise ApiError(f"Telegram的回應看不懂（{method}）") from None
        if code == 200 and isinstance(out, dict) and out.get("ok"):
            return out.get("result")
        desc = self.clean(str((out if isinstance(out, dict) else {}).get("description") or f"Telegram回{code}"))[:200]
        wait = ((out.get("parameters") or {}) if isinstance(out, dict) else {}).get("retry_after") or 0
        msg = {401: "Telegram不認這個權杖，可能被重新產生過。請到「手機與Telegram」換成新的", 404: "Telegram不認這個權杖，請檢查有沒有複製完整",
               409: "另一個程式也在用這個機器人收訊息。請先停掉它，或跟@BotFather另外申請一個"}.get(code, desc)
        raise ApiError(msg, code, wait)

    def clean(self, text):
        for form in (self.token, urllib.parse.quote(self.token, safe="")):
            text = text.replace(form, "＊＊＊")
        return text

    def call(self, method, timeout=30, **payload):
        try:
            return self._send(method, payload, timeout=timeout)
        except ApiError as exc:
            if not 0 < exc.wait <= 30:
                raise
            time.sleep(exc.wait)          # 傳太快：照它說的時間等一次
            return self._send(method, payload, timeout=timeout)

    def say(self, chat, text, **extra):
        return self.call("sendMessage", chat_id=chat, text=text[:4096], link_preview_options={"is_disabled": True}, **extra)

    def document(self, chat, name, data, caption="", **fields):
        mark = "xc" + secrets.token_hex(16)
        name = re.sub(r'[\r\n"\\/]', "_", name)[:120] or "file"
        head = "".join(f'--{mark}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'
                       for k, v in {"chat_id": chat, **({"caption": caption[:1000]} if caption else {}), **fields}.items())
        head += f'--{mark}\r\nContent-Disposition: form-data; name="document"; filename="{name}"\r\nContent-Type: application/octet-stream\r\n\r\n'
        return self._send("sendDocument", data=head.encode() + data + f"\r\n--{mark}--\r\n".encode(), ctype=f"multipart/form-data; boundary={mark}", timeout=180)


def pieces(text, size=TEXT):
    """長文切成幾則，盡量切在換行。"""
    out = []
    while len(text) > size:
        cut = text.rfind("\n", size // 2, size)
        cut = cut if cut > 0 else size
        out.append(text[:cut])
        text = text[cut:].lstrip("\n")
    return [*out, text] if text or not out else out


def ask_text(t, pend):
    """(標題, 要讓人看的全文, 有沒有被截短)"""
    tool = pend.get("tool")
    if tool == "run_command":
        risk = f"\n注意：{pend['floor']}" if pend.get("floor") else ""
        return f"「{t.folder}」要{'在背景' if pend.get('bg') else ''}執行這條指令，可以嗎？{risk}", pend.get("command") or "", False
    if tool == "write_file":
        body = pend.get("preview") or ""
        return f"「{t.folder}」要寫入{pend.get('path')}（{pend.get('chars')}字），可以嗎？", body, len(body) < int(pend.get("chars") or 0)
    if tool == "browser":
        head, body = remote.browser_ask(pend)
        return f"「{t.folder}」{head}，可以嗎？", body, False
    if tool == "edit_file":
        return f"「{t.folder}」要修改{pend.get('path')}，可以嗎？", f"原本：\n{pend.get('old')}\n\n改成：\n{pend.get('new')}", False
    return f"「{t.folder}」要呼叫{pend.get('server')}的{pend.get('mcp_tool')}，可以嗎？", str(pend.get("args") or ""), str(pend.get("args") or "").endswith("\n……")


class Poller(threading.Thread):
    """一個權杖一條長輪詢。同一個權杖只能有一個人收，重複收Telegram會兩邊都拒絕。"""
    def __init__(self, hub, token):
        super().__init__(daemon=True, name="telegram")
        self.hub, self.token, self.api = hub, token, Api(token)
        self.key = hashlib.sha256(token.encode()).hexdigest()[:24]
        self.quit = threading.Event()

    def run(self):
        wait = 1
        while not self.quit.is_set():
            try:
                got = self.updates()
                self.hub.errors.pop(self.key, None)
                wait = 1
            except ApiError as exc:
                self.hub.errors[self.key] = str(exc)
                self.quit.wait(60 if exc.code in (401, 404, 409) else wait)
                wait = min(60, wait * 2)
                continue
            for u in got or []:
                if self.quit.is_set():
                    return
                self.hub.offset(self.key, int(u["update_id"]) + 1)      # 先記再做：做到一半當掉，重開不會再做一次
                try:
                    self.hub.update(self, u)
                except Exception as exc:  # noqa: BLE001  # 一則訊息出錯不能讓整個機器人停掉
                    print("Telegram訊息處理失敗：" + self.api.clean(f"{type(exc).__name__} {exc}")[:200], flush=True)

    def updates(self):
        return self.api._send("getUpdates", {"offset": self.hub.offset(self.key), "limit": 20, "timeout": POLL_SEC,
                                             "allowed_updates": ["message", "callback_query"]}, timeout=POLL_SEC + 15)


class Hub:
    """所有機器人。chans()→[(帳號, 管道id, 管道)]、put(帳號, 管道id, 管道)存回去、off()→管理者有沒有關掉。"""
    def __init__(self, srv, chans, put, off, state_file):
        self.srv, self.chans, self.put, self.off, self.state_file = srv, chans, put, off, state_file
        self.pollers, self.codes, self.asks, self.errors = {}, {}, {}, {}
        self.told, self.sent, self.posts = {}, {}, {}
        self.lock, self.wake = threading.RLock(), threading.Event()
        try:
            with open(state_file, encoding="utf-8") as fh:
                self.offsets = json.load(fh)
        except (OSError, ValueError):
            self.offsets = {}

    def offset(self, key, value=None):
        with self.lock:
            if value is not None:
                self.offsets[key] = value
                fd = os.open(self.state_file + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    json.dump(self.offsets, fh)
                os.replace(self.state_file + ".tmp", self.state_file)
            return self.offsets.get(key, 0)

    # ---- 哪些要開
    def bound(self, token=None):
        """[(帳號, 管道id, 管道)]：已經綁定、開著，而且帳號與密碼都沒變過的。"""
        if self.off():
            return []
        out = []
        for user, cid, ch in self.chans():
            b = ch.get("bot") or {}
            row = self.srv.STORE.user_get(user) or {}
            if b.get("owner") and b.get("on") and row and not row.get("disabled") and not row.get("must_change") \
                    and row.get("pw_changed") == b.get("pw_changed") and (token is None or ch["sec"]["token"] == token):
                out.append((user, cid, ch))
        return out

    def sync(self):
        now = time.time()
        with self.lock:
            self.codes = {k: v for k, v in self.codes.items() if v["exp"] > now}
            want = {ch["sec"]["token"] for _, _, ch in self.bound()} | ({v["token"] for v in self.codes.values()} if not self.off() else set())
            for tok in [k for k, p in self.pollers.items() if k not in want or not p.is_alive()]:
                self.pollers.pop(tok).quit.set()
            for tok in want - set(self.pollers):
                self.pollers[tok] = Poller(self, tok)
                self.pollers[tok].start()

    def loop(self):
        """每一秒看一次有沒有要通知的事；每五秒對一次該開哪些機器人。"""
        self.seed()
        last = 0
        while True:
            try:
                if self.wake.is_set() or time.time() - last > 5:
                    self.wake.clear()
                    self.sync()
                    last = time.time()
                self.notify()
            except Exception as exc:  # noqa: BLE001  # 背景執行緒不能停
                print(f"Telegram背景工作出錯：{type(exc).__name__}", flush=True)
            time.sleep(1)

    # ---- 綁定
    def bind_start(self, user, cid, token):
        """問出機器人的名稱，給一個一次性的綁定連結。"""
        me = Api(token).call("getMe", timeout=20)
        code = secrets.token_urlsafe(16)
        with self.lock:
            self.codes = {k: v for k, v in self.codes.items() if (v["user"], v["cid"]) != (user, cid)}
            self.codes[code] = {"user": user, "cid": cid, "token": token, "exp": time.time() + BIND_TTL, "bot": me.get("username") or ""}
        self.wake.set()
        return {"bot": me.get("username") or "", "url": f"https://t.me/{me.get('username')}?start={code}", "code": code, "ttl": BIND_TTL}

    def binding(self, user, cid):
        with self.lock:
            return any((v["user"], v["cid"]) == (user, cid) and v["exp"] > time.time() for v in self.codes.values())

    def _bind(self, api, token, code, who):
        with self.lock:
            hit = self.codes.get(code)
            if not hit or hit["token"] != token or hit["exp"] < time.time():
                return False
            del self.codes[code]
        name = " ".join(x for x in (who.get("first_name"), who.get("last_name")) if x) or who.get("username") or str(who["id"])
        rows = self.chans()
        ch = next((c for u, i, c in rows if (u, i) == (hit["user"], hit["cid"])), None)
        row = self.srv.STORE.user_get(hit["user"])
        if not ch or not row:
            return False
        for u, i, c in rows:                     # 同一個機器人、同一個人只能對到一個帳號，不然分不出是替誰做
            if (u, i) != (hit["user"], hit["cid"]) and c["sec"]["token"] == token and ((c.get("bot") or {}).get("owner") or {}).get("id") == who["id"]:
                self.put(u, i, {**c, "bot": {**c["bot"], "owner": None}})
        ch["bot"] = {"files": True, "notify": False, **(ch.get("bot") or {}), "on": True, "owner": {"id": who["id"], "name": name[:60], "at": time.time()},
                     "name": hit["bot"], "pw_changed": row.get("pw_changed")}
        ch["pub"]["chat_id"] = ch["pub"].get("chat_id") or str(who["id"])
        self.put(hit["user"], hit["cid"], ch)
        self.srv.STORE.audit(hit["user"], "Telegram", "telegram.bind", hit["cid"], True, {"who": name[:60], "telegram_id": who["id"]})
        api.say(who["id"], f"綁定好了，之後這裡只聽你的。\n\n{HELP}" + ("" if ch["bot"].get("folder") else "\n\n還差一步：回到電腦上的「手機與Telegram」，選好要用的工作資料夾與模型。"))
        return True

    # ---- 收到訊息
    def update(self, poller, u):
        cb, msg = u.get("callback_query"), u.get("message")
        if cb:
            m = cb.get("message") or {}
            who = self._owner(poller.token, cb.get("from"), m.get("chat"))
            return self._button(poller.api, who, cb, m) if who else None
        if not msg:
            return None
        sender, chat, text = msg.get("from") or {}, msg.get("chat") or {}, str(msg.get("text") or "").strip()
        if chat.get("type") != "private" or sender.get("id") != chat.get("id") or sender.get("is_bot"):
            return None
        m = re.fullmatch(r"/start ([A-Za-z0-9_-]{16,64})", text)
        if m and self._bind(poller.api, poller.token, m.group(1), sender):
            return None
        who = self._owner(poller.token, sender, chat)
        if not who:
            return None
        if any(k in msg for k in ("forward_origin", "forward_date", "forward_from")):
            return poller.api.say(chat["id"], "轉傳的內容不會當成交代。要做的話請自己打一句，說明要做什麼。")
        if not text:
            return poller.api.say(chat["id"], "目前只看得懂文字。檔案請先放進電腦上的工作資料夾，再告訴我檔名。")
        late = time.time() - int(msg.get("date") or 0)
        if late > STALE:
            return poller.api.say(chat["id"], f"這一則是{int(late // 60)}分鐘前送出的，那時主控台沒有開著，所以沒有執行：\n{text[:200]}\n\n還要做的話請再送一次。")
        try:
            return self._said(poller.api, who, chat["id"], text, (msg.get("reply_to_message") or {}).get("message_id"), u["update_id"])
        except remote.Bad as exc:
            return poller.api.say(chat["id"], str(exc))

    def _owner(self, token, sender, chat):
        if not sender or not chat or chat.get("type") != "private" or sender.get("id") != chat.get("id"):
            return None
        return next(((u, cid, ch) for u, cid, ch in self.bound(token) if ch["bot"]["owner"]["id"] == sender["id"]), None)

    def _said(self, api, who, chat, text, reply, uid):
        user, _, ch = who
        a = remote.Actor(self.srv, user, "Telegram", "Telegram")
        live = next((t for t in a.tasks() if t.state in self.srv.AGENT_LIVE), None)
        word = text.split()[0].split("@")[0].lower() if text.startswith("/") else ""
        if word in ("/start", "/help"):
            return api.say(chat, HELP)
        if word == "/status":
            return api.say(chat, self.status(a, live))
        if word == "/stop":
            if not live:
                return api.say(chat, "現在沒有在做的工作。")
            remote.task_stop(a, {"id": live.id})
            self.told[live.id] = ("end", live.gen)
            return api.say(chat, f"已經停下來了：{live.prompt[:100]}")
        if word:
            return api.say(chat, f"沒有{word}這個指令。\n\n{HELP}")
        b = ch["bot"]
        rid = hashlib.sha256(f"{api.token}|{uid}".encode()).hexdigest()[:32]
        if live:
            remote.task_say(a, {"id": live.id, "text": text, "rid": rid})
            return api.say(chat, "收到，已經補充給正在做的工作。")
        old = self.posts.get((chat, reply))
        if reply and old:
            tid = remote.task_say(a, {"id": old, "text": text, "rid": rid})["id"]
        else:
            if not b.get("node") or not b.get("folder") or not b.get("target"):
                return api.say(chat, "還沒選要用哪個工作資料夾與模型。請到電腦上的「手機與Telegram」設定，再回來交代。")
            tid = remote.task_start(a, {"node": b["node"], "folder": b["folder"], "model": remote.agent_model(b["target"]), "prompt": text, "rid": rid})["id"]
        return self.post(api, chat, tid, f"開始做了（工作資料夾「{a.task(tid).folder}」）。需要你決定的時候會在這裡問你。")

    def post(self, api, chat, tid, text, **extra):
        """送一則跟某件工作有關的訊息，記住編號：之後「回覆」這一則就是接著交代那一件。"""
        m = api.say(chat, text, **extra) or {}
        self.posts[(chat, m.get("message_id"))] = tid
        while len(self.posts) > 1000:
            self.posts.pop(next(iter(self.posts)))
        return m

    def status(self, a, live):
        if not live:
            last = next(iter(a.tasks()), None)
            return "現在沒有在做的工作。" + (f"\n\n上一件（{STATES.get(last.state, last.state)}）：{last.prompt[:200]}" if last else "直接打字就能交辦。")
        mark = {"done": "完成", "in_progress": "正在做", "pending": "還沒做", "stopped": "沒做完"}
        plan = "\n".join(f"{i}. {mark.get(p.get('status'), '還沒做')}　{p.get('text')}" for i, p in enumerate(live.plan, 1))
        mins = int((time.time() - live.turn_started) // 60)
        return (f"{STATES[live.state]}：{live.prompt[:200]}\n已經做了{mins}分鐘，用了{live.steps}步。" + (f"\n\n{plan}" if plan else ""))[:TEXT]

    # ---- 核准
    def _button(self, api, who, cb, m):
        verb, _, nonce = str(cb.get("data") or "").partition(":")
        chat, mid = (m.get("chat") or {}).get("id"), m.get("message_id")
        with self.lock:
            ask = self.asks.get(nonce)
            good = ask and verb in BUTTONS and ask["user"] == who[0] and ask["chat"] == chat
            if good:
                del self.asks[nonce]
        if not good:
            self._quiet(api.call, "answerCallbackQuery", callback_query_id=cb["id"], text="這一題已經回答過或過期了")
            return self._quiet(api.call, "editMessageReplyMarkup", chat_id=chat, message_id=mid)
        if time.time() > ask["exp"]:
            self._quiet(api.call, "answerCallbackQuery", callback_query_id=cb["id"], text="放太久過期了，會重新問一次")
            self._quiet(api.call, "editMessageReplyMarkup", chat_id=chat, message_id=mid)
            self.told.pop(ask["task"], None)
            return None
        allow = BUTTONS[verb]
        try:
            a = remote.Actor(self.srv, who[0], "Telegram", "Telegram")
            remote.task_approve(a, {"id": ask["task"], "pid": ask["pid"], "allow": allow, "hash": ask["hash"]})
            said = "已允許，繼續做" if allow else "已拒絕，不會做這一步"
        except remote.Bad as exc:
            said = str(exc)
        self._quiet(api.call, "answerCallbackQuery", callback_query_id=cb["id"], text=said[:190])
        self._quiet(api.call, "editMessageReplyMarkup", chat_id=chat, message_id=mid)
        return self.post(api, chat, ask["task"], said, reply_parameters={"message_id": mid, "allow_sending_without_reply": True})

    @staticmethod
    def _quiet(fn, *args, **kw):
        """收掉按鈕這種小事失敗不影響結果。"""
        try:
            return fn(*args, **kw)
        except ApiError:
            return None

    def _ask(self, api, who, t, pend):
        chat = who[2]["bot"]["owner"]["id"]
        head, body, cut = ask_text(t, pend)
        nonce = secrets.token_hex(8)
        keys = {"inline_keyboard": [[{"text": "允許", "callback_data": f"y:{nonce}"}, {"text": "拒絕", "callback_data": f"n:{nonce}"}]]}
        with self.lock:
            now = time.time()
            self.asks = {k: v for k, v in self.asks.items() if v["exp"] > now - 3600 and v["task"] != t.id}
            self.asks[nonce] = {"user": who[0], "chat": chat, "task": t.id, "pid": pend["id"], "hash": remote.pending_hash(pend), "exp": now + ASK_TTL}
        note = "\n\n（內容太長，這裡只看得到前面一段；要看全部請到電腦上）" if cut else ""
        if len(head) + len(body) > TEXT:
            api.document(chat, "要核准的內容.txt", (head + "\n\n" + body + note).encode())
            body, note = body[:800] + "\n……", "\n\n全文在上面的檔案裡，請先看過再決定。" + note
        self.post(api, chat, t.id, f"{head}\n\n{body}{note}", reply_markup=keys)

    # ---- 主動通知
    def seed(self):
        """開機時已經結束的工作不補通知，只有剛剛被重新啟動打斷的例外。"""
        for t in list(self.srv.AGENT_TASKS.values()):
            if t.state not in self.srv.AGENT_LIVE and not (t.state == "interrupted" and t.notice and time.time() - (t.notice.get("at") or 0) < 120):
                self.told[t.id] = ("end", t.gen)

    def notify(self):
        owners = {u: (u, cid, ch) for u, cid, ch in self.bound()}
        if not owners:
            return
        for t in list(self.srv.AGENT_TASKS.values()):
            who = owners.get(t.user)
            if not who or (t.ip != "Telegram" and not who[2]["bot"].get("notify")):
                continue
            pend = t.pending if t.state == "waiting_approval" else None
            mark = ("ask", pend["id"]) if pend else ("end", t.gen) if t.state not in self.srv.AGENT_LIVE else None
            if mark is None or self.told.get(t.id) == mark:
                continue
            self.told[t.id] = mark
            api = Api(who[2]["sec"]["token"])
            try:
                if pend:
                    self._ask(api, who, t, dict(pend))
                else:
                    self._result(api, who, t)
            except (ApiError, remote.Bad) as exc:
                self.srv.STORE.audit(t.user, "Telegram", "telegram.send", t.id, False, {"message": api.clean(str(exc))})

    def _result(self, api, who, t):
        b = who[2]["bot"]
        chat = b["owner"]["id"]
        text = f"{STATES.get(t.state, t.state)}：{t.prompt[:80]}\n\n{remote.final_text(t)}"
        parts = pieces(text)
        if len(parts) > 3:
            api.document(chat, "結果.md", text.encode(), "結果比較長，放在檔案裡")
            parts = [pieces(text, 1000)[0] + "\n……"]
        for p in parts:
            self.post(api, chat, t.id, p)
        if t.state != "done" or not t.files:
            return
        a = remote.Actor(self.srv, who[0], "Telegram", "Telegram")
        names = [p for p, act in t.files.items() if act not in ("deleted", "mkdir")]
        if not names:
            return
        if not b.get("files"):
            self.post(api, chat, t.id, "做出來的檔案：\n" + "\n".join(names[-30:]) + "\n\n（你設定不自動傳檔案，請到電腦或手機頁看）")
            return
        skipped = []
        for p in names[-FILES_MAX:]:
            try:
                data = remote.read_file(a, t, p)
                sign = (t.id, p, hashlib.sha256(data).hexdigest())
                if self.sent.get(sign) or not data:
                    continue
                api.document(chat, p.rsplit("/", 1)[-1], data, p)
                self.sent[sign] = True
                while len(self.sent) > SENT_MAX:
                    self.sent.pop(next(iter(self.sent)))
                a.audit("agent.file_get", f"{t.node}/{t.folder}", True, {"task": t.id, "path": p, "bytes": len(data)})
            except (remote.Bad, ApiError) as exc:
                skipped.append(f"{p}：{exc}")
        more = len(names) - FILES_MAX
        if skipped or more > 0:
            self.post(api, chat, t.id, "\n".join(["這些沒有傳：", *skipped] if skipped else []) + (f"\n還有{more}個檔案，請到電腦或手機頁看。" if more > 0 else ""))

    # ---- 給設定頁
    def view(self, cid, ch):
        b = ch.get("bot") or {}
        key = hashlib.sha256(ch["sec"]["token"].encode()).hexdigest()[:24]
        return {"id": cid, "name": ch["pub"].get("name"), "bot": b.get("name"), "on": bool(b.get("on")), "owner": (b.get("owner") or {}).get("name"),
                **{k: b.get(k) for k in ("node", "folder", "target", "files", "notify")}, "error": self.errors.get(key)}


STATES = {"running": "進行中", "waiting_approval": "等你決定", "done": "完成", "failed": "沒有完成", "stopped": "已停止", "interrupted": "主控台重新啟動，中斷了"}
