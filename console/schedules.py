"""定時任務：到時間叫模型做一件事（查新聞、彙整、提醒），結果存成一則對話，也可以推送到手機或自家系統。

排程在主控台跑（常駐服務），不靠瀏覽器開著。這個檔只放規則與檢查（純邏輯，好測）；
實際叫模型、存對話、推送在 xconsole_server.py 的 sched_* 函式。

推送管道的令牌、Webhook網址、簽名密鑰屬於機密：跟任務一起以 AES-256-GCM 加密後存進主控台資料庫，畫面只回「已設定」。
中國的推送服務（微信、QQ、釘釘、飛書）照樣提供，畫面標出服務所在地與「中國來源」讓使用者自己選；
這些服務的主機一律寫死，使用者貼的Webhook網址只取出令牌、照官方格式重組，網址指到別處就拒收。
"""
import base64
import hashlib
import hmac
import re
import secrets
import time
import urllib.parse

CATCHUP = 12 * 3600          # 關機或主控台沒開時錯過的，12小時內補跑一次；更久就跳到下一次
MIN_EVERY = 5                # 「每隔一段時間」最短5分鐘
KEEP_RUNS = 20               # 每個任務留最近20筆執行紀錄
TASKS_MAX = 50               # 每個人最多幾個任務
CHANNELS_MAX = 20            # 每個人最多幾個推送管道
PROMPT_MAX = 4000
NAME_MAX = 60
RESULT_MAX = 20000           # 存進紀錄與推送的結果字數上限
TOOL_ROUNDS = 10             # 無人值守：最多10輪工具呼叫
WEEKDAYS = "一二三四五六日"
CATEGORY = "定時任務"         # 結果存成對話時放的分類
ID_RX = re.compile(r"[0-9a-f]{12}")
TIME_RX = re.compile(r"([01]\d|2[0-3]):([0-5]\d)")
CHAN_KINDS = ("telegram", "webhook", "serverchan", "pushplus", "wecom", "qmsg", "onebot", "dingtalk", "feishu")
TELEGRAM_TOKEN_RX = re.compile(r"\d{5,15}:[A-Za-z0-9_-]{30,64}")
TELEGRAM_CHAT_RX = re.compile(r"-?\d{1,20}|@[A-Za-z][A-Za-z0-9_]{4,31}")


class Bad(Exception):
    pass


def _text(v, limit, name, required=False):
    if v is None or v == "":
        if required:
            raise Bad(f"請填{name}")
        return ""
    if not isinstance(v, str):
        raise Bad(f"{name}格式不對")
    v = v.strip()
    if len(v) > limit:
        raise Bad(f"{name}最多{limit}字")
    if required and not v:
        raise Bad(f"請填{name}")
    return v


def clean_rule(r, now=None):
    """{"kind": "daily", "time": "08:30"}／{"kind": "weekly", "days": [0..6], "time"}（0＝週一）／
    {"kind": "every", "minutes": N}／{"kind": "once", "at": 時間戳}。"""
    if not isinstance(r, dict) or r.get("kind") not in ("daily", "weekly", "every", "once"):
        raise Bad("排程方式不對")
    k = r["kind"]
    if k in ("daily", "weekly"):
        t = r.get("time")
        if not isinstance(t, str) or not TIME_RX.fullmatch(t):
            raise Bad("時間要寫成「時:分」，例如08:30")
        if k == "daily":
            return {"kind": k, "time": t}
        days = r.get("days")
        if not isinstance(days, list) or not days or any(not isinstance(d, int) or isinstance(d, bool) or not 0 <= d <= 6 for d in days):
            raise Bad("每週要至少選一天")
        return {"kind": k, "days": sorted(set(days)), "time": t}
    if k == "every":
        m = r.get("minutes")
        if not isinstance(m, int) or isinstance(m, bool) or not MIN_EVERY <= m <= 7 * 24 * 60:
            raise Bad(f"間隔要在{MIN_EVERY}分鐘到7天之間")
        return {"kind": k, "minutes": m}
    at = r.get("at")
    if not isinstance(at, (int, float)) or isinstance(at, bool):
        raise Bad("請選日期與時間")
    if at <= (now or time.time()):
        raise Bad("只跑一次的時間要在未來")
    return {"kind": k, "at": int(at)}


def next_after(rule, t):
    """這條規則在時間t之後（不含t）的下一次執行時間；沒有下一次（只跑一次而且已過）回None。照主控台這台的當地時間。"""
    k = rule["kind"]
    if k == "every":
        return t + rule["minutes"] * 60
    if k == "once":
        return rule["at"] if rule["at"] > t else None
    hh, mm = (int(x) for x in rule["time"].split(":"))
    lt = time.localtime(t)
    for add in range(0, 8):
        day = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday + add, hh, mm, 0, 0, 0, -1))
        if day <= t:
            continue
        if k == "daily" or time.localtime(day).tm_wday in rule["days"]:
            return day
    return None


def plan(task, now):
    """這一刻該做什麼：("run", 本來排定的時間)／("skip", 下一次)（錯過太久，跳過不補）／(None, 下一次)。
    anchor＝從哪個時間點往後算：建立、改排程、重新啟用、上次執行都會把它設成當下，所以不會因為改設定立刻補跑。"""
    if not task.get("enabled"):
        return None, None
    nxt = next_after(task["rule"], task["anchor"])
    if nxt is None or nxt > now:
        return None, nxt
    if now - nxt > CATCHUP:
        return "skip", next_after(task["rule"], now)
    return "run", nxt


def rule_text(rule):
    k = rule["kind"]
    if k == "daily":
        return f"每天{rule['time']}"
    if k == "weekly":
        days = rule["days"]
        label = "週一到週五" if days == [0, 1, 2, 3, 4] else "週末" if days == [5, 6] else "每天" if len(days) == 7 \
            else "每週" + "、".join(WEEKDAYS[d] for d in days)
        return f"{label}{rule['time']}"
    if k == "every":
        m = rule["minutes"]
        return f"每{m // 60}小時" if m % 60 == 0 else f"每{m}分鐘"
    return "只跑一次：" + time.strftime("%Y-%m-%d %H:%M", time.localtime(rule["at"]))


def clean_target(t):
    """{"kind": "local", "node", "slot"}／{"kind": "provider", "id", "model"?}"""
    if not isinstance(t, dict):
        raise Bad("請選要用哪個模型")
    if t.get("kind") == "local":
        node, slot = t.get("node"), t.get("slot")
        if not isinstance(node, str) or not re.fullmatch(r"[\w.-]{1,64}", node) or not isinstance(slot, str) \
                or not re.fullmatch(r"[\w.-]{1,64}", slot):
            raise Bad("模型欄位不對")
        return {"kind": "local", "node": node, "slot": slot}
    if t.get("kind") == "provider":
        pid = t.get("id")
        if not isinstance(pid, str) or not ID_RX.fullmatch(pid):
            raise Bad("第三方API不對")
        model = _text(t.get("model"), 200, "模型名稱")
        return {"kind": "provider", "id": pid, **({"model": model} if model else {})}
    raise Bad("請選要用哪個模型")


def clean_task(body, channel_ids, may_operate, now=None, old=None):
    """管理畫面送來的任務 → 乾淨的任務。old＝改之前的那筆（排程或啟用狀態有變才從現在重算）。"""
    now = now or time.time()
    if not isinstance(body, dict):
        raise Bad("格式不對")
    prompt = _text(body.get("prompt"), PROMPT_MAX, "要模型做的事", required=True)
    name = _text(body.get("name"), NAME_MAX, "名稱") or prompt.replace("\n", " ")[:16]
    rule = clean_rule(body.get("rule"), now)
    target = clean_target(body.get("target"))
    chans = body.get("channels") or []
    if not isinstance(chans, list) or any(c not in channel_ids for c in chans):
        raise Bad("推送管道不對（可能已被刪掉）")
    flags = {k: body.get(k) is True for k in ("web", "mcp", "auto_start", "auto_stop")}
    flags["notify_fail"] = body.get("notify_fail", True) is not False
    if (flags["auto_start"] or flags["auto_stop"]) and not may_operate:
        raise Bad("自動啟動與關閉模型要維運或管理員帳號")
    if target["kind"] != "local":
        flags["auto_start"] = flags["auto_stop"] = False
    enabled = body.get("enabled", True) is not False
    out = {"name": name, "prompt": prompt, "rule": rule, "target": target, "channels": list(dict.fromkeys(chans)),
           "save_chat": body.get("save_chat", True) is not False, "enabled": enabled, **flags}
    if old is None or old.get("rule") != rule or (enabled and not old.get("enabled")):
        out["anchor"] = now
    else:
        out["anchor"] = old.get("anchor") or now
    return out


def new_id():
    return secrets.token_hex(6)


# ---------------------------------------------------------------- 推送管道

# 預設名稱、服務所在地、是不是中國的服務。所在地照實寫：訊息內容會送到那裡
CHAN_INFO = {
    "telegram": ("Telegram", "海外（Telegram）", False),
    "webhook": ("Webhook", "看你填的網址", False),
    "serverchan": ("Server醬（微信）", "中國（方糖Server醬，經微信送達）", True),
    "pushplus": ("PushPlus（微信）", "中國（PushPlus推送加，經微信送達）", True),
    "wecom": ("企業微信群機器人", "中國（騰訊企業微信）", True),
    "qmsg": ("Qmsg醬（QQ）", "中國（Qmsg醬，經QQ送達）", True),
    "onebot": ("OneBot（QQ機器人）", "你自架的QQ機器人，訊息經騰訊QQ送達（中國）", True),
    "dingtalk": ("釘釘群機器人", "中國（阿里巴巴釘釘）", True),
    "feishu": ("飛書群機器人", "中國（字節跳動飛書）", True),
}
LARK_REGION = "新加坡（字節跳動Lark）"

SC_KEY_RX = re.compile(r"SCT\d{1,12}T[A-Za-z0-9]{4,80}|sctp(\d{1,12})t[A-Za-z0-9]{4,80}|scx-([1-9]\d{0,19})-[A-Za-z0-9_-]{4,80}")
PUSHPLUS_TOKEN_RX = re.compile(r"[A-Za-z0-9]{16,64}")
WECOM_KEY_RX = re.compile(r"[A-Za-z0-9-]{16,64}")
QMSG_KEY_RX = re.compile(r"[A-Za-z0-9]{8,64}")
QQ_RX = re.compile(r"[1-9]\d{4,11}")
ONEBOT_TOKEN_RX = re.compile(r"[\x21-\x7e]{1,200}")
DING_TOKEN_RX = re.compile(r"[A-Za-z0-9]{16,128}")
DING_SECRET_RX = re.compile(r"SEC[A-Za-z0-9]{16,128}")
FEISHU_HOOK_RX = re.compile(r"/open-apis/bot/v2/hook/([A-Za-z0-9-]{16,64})")
FEISHU_SECRET_RX = re.compile(r"[A-Za-z0-9]{8,64}")
WECOM_HOST = "qyapi.weixin.qq.com"
DING_HOST = "oapi.dingtalk.com"
FEISHU_HOSTS = ("open.feishu.cn", "open.larksuite.com")
KEYWORD = "xConsole"          # 釘釘、飛書的機器人設了「自訂關鍵詞」時要填的字；每則訊息都帶著它


def chan_region(pub):
    """(服務所在地, 是不是中國的服務)"""
    _, region, cn = CHAN_INFO[pub["kind"]]
    if pub["kind"] == "feishu" and pub.get("host") == "open.larksuite.com":
        region = LARK_REGION
    return region, cn


def _secret(value, old, label, rx, hint):
    """機密欄位：有重填就驗格式，沒重填沿用舊的；都沒有就要求填。"""
    v = value or old
    if not v:
        raise Bad(f"請填{label}")
    if not rx.fullmatch(v):
        raise Bad(f"{label}格式不對，{hint}")
    return v


def _optional_secret(body, key, old, label, rx, hint):
    """選填的機密：勾了清除就拿掉，重填就換，空白沿用舊的。"""
    if body.get("clear_" + key) is True:
        return ""
    v = _text(body.get(key), 200, label)
    if v and not rx.fullmatch(v):
        raise Bad(f"{label}格式不對，{hint}")
    return v or old.get(key) or ""


def _fixed_webhook(raw, hosts, path_rx, label, example):
    """使用者貼上的Webhook網址 → (主機, 路徑比對結果, 查詢參數)。只認官方網域、https、預設埠，不准帳密與片段。"""
    u = urllib.parse.urlsplit(raw)
    try:
        port = u.port
    except ValueError:
        port = -1
    host = (u.hostname or "").lower()
    m = path_rx.fullmatch(u.path)
    if u.scheme != "https" or host not in hosts or port not in (None, 443) or u.username or u.password or u.fragment or not m:
        raise Bad(f"這不是{label}的Webhook網址，應該像{example}")
    return host, m, urllib.parse.parse_qs(u.query, keep_blank_values=True)


def _query_token(raw, host, path, param, label, example):
    """官方Webhook網址裡唯一的那個令牌參數。"""
    _, _, q = _fixed_webhook(raw, (host,), re.compile(re.escape(path)), label, example)
    if set(q) != {param} or len(q[param]) != 1:
        raise Bad(f"{label}的Webhook網址只會帶{param}=…這一個參數，請從群機器人重新複製")
    return q[param][0]


def _http_url(raw, is_admin, label):
    """自架服務的網址（自訂Webhook、OneBot）：http(s)開頭；一般帳號只能https。回主機名稱（畫面顯示用）。"""
    if not re.fullmatch(r"https?://[^\s/?#]+[^\s]*", raw):
        raise Bad(f"{label}要是http://或https://開頭")
    if raw.startswith("http://") and not is_admin:
        raise Bad(f"一般帳號的{label}只能用https://")
    return re.sub(r"^https?://", "", raw).split("/", 1)[0].split("@")[-1]


def clean_channel(body, old_secret=None, is_admin=False):
    """回 (公開欄位, 機密欄位)。機密沒重填就沿用舊的（畫面不回顯，只顯示「已設定」）；只留這個方式用到的欄位。"""
    if not isinstance(body, dict) or body.get("kind") not in CHAN_KINDS:
        raise Bad("推送方式不對")
    kind = body["kind"]
    pub = {"kind": kind, "name": _text(body.get("name"), 40, "名稱") or CHAN_INFO[kind][0]}
    old = old_secret or {}
    if kind == "telegram":
        token = _text(body.get("token"), 120, "Bot Token") or old.get("token")
        if not token:
            raise Bad("請填Bot Token（跟@BotFather要）")
        if not TELEGRAM_TOKEN_RX.fullmatch(token):
            raise Bad("Bot Token格式不對，應該像123456789:AA…")
        chat = _text(body.get("chat_id"), 40, "Chat ID", required=True)
        if not TELEGRAM_CHAT_RX.fullmatch(chat):
            raise Bad("Chat ID格式不對：個人與群組是數字（群組是負數），頻道可以寫@名稱")
        return {**pub, "chat_id": chat}, {"token": token}
    if kind == "webhook":
        url = _text(body.get("url"), 500, "網址") or old.get("url")
        if not url:
            raise Bad("請填Webhook網址")
        host = _http_url(url, is_admin, "Webhook")
        bearer = _text(body.get("bearer"), 500, "Bearer Token")
        if body.get("clear_bearer") is True:
            bearer = ""
        elif not bearer:
            bearer = old.get("bearer") or ""
        return {**pub, "host": host}, {"url": url, **({"bearer": bearer} if bearer else {})}
    if kind == "serverchan":
        return pub, {"key": _secret(_text(body.get("key"), 200, "SendKey"), old.get("key"), "SendKey", SC_KEY_RX,
                                    "Server醬Turbo是SCT開頭、Server醬³是sctp開頭、Max是scx-開頭")}
    if kind == "pushplus":
        return pub, {"token": _secret(_text(body.get("token"), 200, "Token"), old.get("token"), "Token", PUSHPLUS_TOKEN_RX,
                                      "到pushplus.plus的「一對一推送」複製那一串英數字")}
    if kind == "wecom":
        raw = _text(body.get("url"), 500, "Webhook網址")
        if raw and not WECOM_KEY_RX.fullmatch(raw):
            raw = _query_token(raw, WECOM_HOST, "/cgi-bin/webhook/send", "key", "企業微信群機器人",
                               f"https://{WECOM_HOST}/cgi-bin/webhook/send?key=…")
        return pub, {"key": _secret(raw, old.get("key"), "Webhook網址", WECOM_KEY_RX, "請從群機器人的設定重新複製")}
    if kind == "qmsg":
        key = _secret(_text(body.get("key"), 200, "KEY"), old.get("key"), "KEY", QMSG_KEY_RX, "到qmsg.zendee.cn登入後複製那一串英數字")
        if body.get("group") is not True:
            return {**pub, "group": False}, {"key": key}
        target = _text(body.get("target"), 20, "QQ群號", required=True)
        if not QQ_RX.fullmatch(target):
            raise Bad("QQ群號是5到12位數字")
        return {**pub, "group": True, "target": target}, {"key": key}
    if kind == "onebot":
        url = (_text(body.get("url"), 500, "HTTP位址") or old.get("url") or "").rstrip("/")
        if not url:
            raise Bad("請填OneBot的HTTP位址")
        if "?" in url or "#" in url:
            raise Bad("HTTP位址不要帶?或#後面的參數；Access Token另外填，會放在標頭送")
        host = _http_url(url, is_admin, "HTTP位址")
        token = _optional_secret(body, "token", old, "Access Token", ONEBOT_TOKEN_RX, "不能有空白或中文")
        target = _text(body.get("target"), 20, "接收的QQ號或群號", required=True)
        if not QQ_RX.fullmatch(target):
            raise Bad("QQ號與群號是5到12位數字")
        return ({**pub, "host": host, "target": target, "group": body.get("group") is True, "auth": bool(token)},
                {"url": url, **({"token": token} if token else {})})
    if kind == "dingtalk":
        raw = _text(body.get("url"), 500, "Webhook網址")
        if raw and not DING_TOKEN_RX.fullmatch(raw):
            raw = _query_token(raw, DING_HOST, "/robot/send", "access_token", "釘釘群機器人", f"https://{DING_HOST}/robot/send?access_token=…")
        token = _secret(raw, old.get("token"), "Webhook網址", DING_TOKEN_RX, "請從群機器人的設定重新複製")
        secret = _optional_secret(body, "secret", old, "加簽密鑰", DING_SECRET_RX, "是SEC開頭的那一串")
        return {**pub, "signed": bool(secret)}, {"token": token, **({"secret": secret} if secret else {})}
    raw = _text(body.get("url"), 500, "Webhook網址")
    if raw:
        host, m, q = _fixed_webhook(raw, FEISHU_HOSTS, FEISHU_HOOK_RX, "飛書群機器人", "https://open.feishu.cn/open-apis/bot/v2/hook/…")
        if q:
            raise Bad("飛書的Webhook網址不會帶?後面的參數，請從群機器人重新複製")
        sec = {"host": host, "hook": m.group(1)}
    elif old.get("hook"):
        sec = {"host": old["host"], "hook": old["hook"]}
    else:
        raise Bad("請填Webhook網址")
    secret = _optional_secret(body, "secret", old, "簽名校驗密鑰", FEISHU_SECRET_RX, "從機器人的安全設定複製那一串英數字")
    return {**pub, "host": sec["host"], "signed": bool(secret)}, {**sec, **({"secret": secret} if secret else {})}


def serverchan_url(key):
    """Server醬三種版本的入口（照官方SDK的判斷）：Max與Server醬³的子網域是Key裡的使用者編號。"""
    m = SC_KEY_RX.fullmatch(key)
    if m and m.group(2):
        return f"https://{m.group(2)}.max.ft07.com/{key}.send"
    if m and m.group(1):
        return f"https://{m.group(1)}.push.ft07.com/send/{key}.send"
    return f"https://sctapi.ftqq.com/{key}.send"


def dingtalk_sign(secret, ts_ms):
    """釘釘加簽：以密鑰對「毫秒時間戳＋換行＋密鑰」做HMAC-SHA256，Base64後再URL編碼。"""
    digest = hmac.new(secret.encode(), f"{ts_ms}\n{secret}".encode(), hashlib.sha256).digest()
    return urllib.parse.quote_plus(base64.b64encode(digest).decode())


def feishu_sign(secret, ts):
    """飛書簽名校驗：以「秒時間戳＋換行＋密鑰」當HMAC-SHA256的金鑰、對空字串簽，再Base64。"""
    return base64.b64encode(hmac.new(f"{ts}\n{secret}".encode(), b"", hashlib.sha256).digest()).decode()


def _cut(text, n):
    return text if len(text) <= n else text[:n - 1] + "…"


def _cut_bytes(text, n):
    """依UTF-8位元組截斷（企業微信、釘釘、飛書的上限算位元組），不切壞字。"""
    raw = text.encode()
    return text if len(raw) <= n else raw[:n - 3].decode("utf-8", "ignore") + "…"


def push_payload(kind, title, content, chat_id=None):
    """Telegram與自訂Webhook要送的內容（Telegram一則最多4096字，留一點空間給標題）。"""
    if kind == "telegram":
        text = f"{title}\n\n{content}"
        return {"chat_id": chat_id, "text": text[:4000] + ("…" if len(text) > 4000 else ""), "disable_web_page_preview": True}
    return {"title": title, "content": content, "source": "xConsole"}


def push_request(pub, sec, title, content, now):
    """一則推送 → (網址, JSON內容, 標頭)。能放標頭或內容的機密就不放網址；放網址的是對方API的規定，這個網址不寫進任何記錄。"""
    kind = pub["kind"]
    # 關鍵詞放在截斷之後，內容再長也不會被截掉
    tagged = f"{title}\n\n{_cut_bytes(content, 17000)}\n\n（{KEYWORD}定時任務）"
    if kind == "telegram":
        return f"https://api.telegram.org/bot{sec['token']}/sendMessage", push_payload("telegram", title, content, pub["chat_id"]), {}
    if kind == "webhook":
        return sec["url"], push_payload("webhook", title, content), ({"Authorization": f"Bearer {sec['bearer']}"} if sec.get("bearer") else {})
    if kind == "serverchan":
        return serverchan_url(sec["key"]), {"title": _cut(" ".join(title.split()), 32), "desp": _cut(content, 30000)}, {}
    if kind == "pushplus":
        return ("https://www.pushplus.plus/send",
                {"token": sec["token"], "title": _cut(title, 100), "content": _cut(content, 20000), "template": "markdown"}, {})
    if kind == "wecom":
        return (f"https://{WECOM_HOST}/cgi-bin/webhook/send?key={sec['key']}",
                {"msgtype": "markdown", "markdown": {"content": _cut_bytes(f"**{title}**\n\n{content}", 4096)}}, {})
    if kind == "qmsg":
        return (f"https://qmsg.zendee.cn/v3/jsend/{sec['key']}",
                {"msg": _cut(f"{title}\n\n{content}", 1800), **({"group": pub["target"]} if pub.get("group") else {})}, {})
    if kind == "onebot":
        action, field = ("send_group_msg", "group_id") if pub.get("group") else ("send_private_msg", "user_id")
        # auto_escape：結果當純文字送，模型寫出的CQ碼（例如@全體成員）不會被機器人執行
        return (f"{sec['url']}/{action}", {field: int(pub["target"]), "message": _cut(f"{title}\n\n{content}", 3000), "auto_escape": True},
                {"Authorization": f"Bearer {sec['token']}"} if sec.get("token") else {})
    if kind == "dingtalk":
        url = f"https://{DING_HOST}/robot/send?access_token={sec['token']}"
        if sec.get("secret"):
            ts = int(now * 1000)
            url += f"&timestamp={ts}&sign={dingtalk_sign(sec['secret'], ts)}"
        return url, {"msgtype": "markdown", "markdown": {"title": _cut(title, 60), "text": _cut_bytes("#### " + tagged, 18000)}}, {}
    body = {"msg_type": "text", "content": {"text": _cut_bytes(tagged, 18000)}}
    if sec.get("secret"):
        ts = int(now)
        body = {"timestamp": str(ts), "sign": feishu_sign(sec["secret"], ts), **body}
    return f"https://{sec['host']}/open-apis/bot/v2/hook/{sec['hook']}", body, {}


def _say(d, *keys):
    for k in keys:
        if d.get(k) not in (None, ""):
            return str(d[k])[:200]
    return ""


def _err_onebot(code, d):
    if code == 401:
        return "機器人有設Access Token，這裡沒填"
    if code == 403:
        return "Access Token不對"
    if code == 404:
        return "這個位址不是OneBot的HTTP接口（找不到send_private_msg），請確認填的是HTTP服務的位址與埠"
    if code != 200:
        return f"OneBot機器人回{code}"
    if d.get("status") in ("ok", "async"):
        return None
    return f"機器人沒送出（retcode {d.get('retcode')}），請看機器人那邊的記錄；常見原因是QQ號或群號不對、機器人不在那個群"


def _err_serverchan(code, d):
    if code == 200 and d.get("code") == 0:
        return None
    msg = _say(d, "message", "info")
    if code in (401, 403, 404) or re.search(r"key|token", msg, re.I):
        return f"SendKey不對或已失效（Server醬回：{msg or code}）"
    return f"Server醬回{code}：{msg}" if msg else f"Server醬回{code}"


def _err_pushplus(code, d):
    c = d.get("code")
    if code == 200 and c == 200:
        return None
    return {903: "Token不對（要用「一對一推送」的Token）", 900: "PushPlus帳號被限制發送（太頻繁或超過每天的次數）",
            905: "PushPlus帳號還沒實名認證，認證後才能發", 888: "PushPlus的積分不足"}.get(c) or f"PushPlus回{c or code}：{_say(d, 'msg')}"


def _err_wecom(code, d):
    c = d.get("errcode")
    if code == 200 and c == 0:
        return None
    return {93000: "Webhook網址不對，或機器人已經被移出群", 45009: "發太頻繁了（企業微信每個機器人每分鐘最多20則）"}.get(c) \
        or f"企業微信回{c if c is not None else code}：{_say(d, 'errmsg')}"


def _err_qmsg(code, d):
    if code == 200 and d.get("success") is True:
        return None
    msg = _say(d, "reason", "message")
    if code in (401, 403, 404) or re.search(r"key", msg, re.I):
        return f"KEY不對或已失效（Qmsg醬回：{msg or code}）"
    return f"Qmsg醬回：{msg}（同一個KEY每3秒最多發一則、每天最多500則）" if msg else f"Qmsg醬回{code}"


def _err_dingtalk(code, d):
    c, msg = d.get("errcode"), _say(d, "errmsg")
    if code == 200 and c == 0:
        return None
    low = msg.lower()
    if "keywords" in low:
        return f"機器人的關鍵詞沒對上：到釘釘群機器人的安全設定，自訂關鍵詞加上「{KEYWORD}」"
    if "sign" in low:
        return "加簽密鑰不對，或主控台這台的時間跟實際差超過1小時"
    if "whitelist" in low:
        return "主控台對外的IP不在機器人的IP白名單裡"
    if c == 300001 or "token" in low:
        return "Webhook網址的access_token不對，或機器人已經被刪掉"
    if c == 410100:
        return "發太頻繁了（釘釘每個機器人每分鐘最多20則）"
    return f"釘釘回{c if c is not None else code}：{msg}"


def _err_feishu(code, d):
    c = d.get("code")
    if code == 200 and c == 0:
        return None
    return {19024: f"機器人的關鍵詞沒對上：到飛書群機器人的安全設定，自訂關鍵詞加上「{KEYWORD}」",
            19021: "簽名校驗密鑰不對，或主控台這台的時間跟實際差超過1小時", 19022: "主控台對外的IP不在機器人的IP白名單裡",
            11232: "發太頻繁了（飛書每個機器人每秒最多5則、每分鐘最多100則）",
            19001: "Webhook網址不對，或機器人已經被移除"}.get(c) or f"飛書回{c if c is not None else code}：{_say(d, 'msg')}"


def push_error(kind, code, data):
    """對方的回應 → 講人話的錯誤；成功回None。各家成功與失敗的寫法照官方文件。"""
    d = data if isinstance(data, dict) else {}
    if kind == "telegram":
        if code == 200 and d.get("ok"):
            return None
        return "Telegram不認這個Bot Token" if code in (401, 404) else f"Telegram回{code}：{_say(d, 'description')}"
    if kind == "webhook":
        return None if 200 <= code < 300 else f"Webhook回{code}"
    return {"onebot": _err_onebot, "serverchan": _err_serverchan, "pushplus": _err_pushplus, "wecom": _err_wecom,
            "qmsg": _err_qmsg, "dingtalk": _err_dingtalk, "feishu": _err_feishu}[kind](code, d)


def mask(text, sec):
    """錯誤訊息寫進紀錄、稽核、回應之前，把這個管道的每一個機密換掉（對方可能把收到的令牌寫在錯誤裡）。"""
    for k, v in (sec or {}).items():
        if k != "host" and isinstance(v, str) and len(v) >= 6:
            for form in (v, urllib.parse.quote(v, safe=""), urllib.parse.quote(v), urllib.parse.quote_plus(v)):
                text = text.replace(form, "＊＊＊")
    return text


def telegram_chats(updates):
    """getUpdates 的回應 → 最近傳過訊息給機器人的對象 [{id, name, type}]（使用者按「查找」挑一個）。"""
    out, seen = [], set()
    for u in reversed((updates or {}).get("result") or []):
        msg = u.get("message") or u.get("channel_post") or u.get("my_chat_member") or {}
        c = msg.get("chat") or {}
        cid = c.get("id")
        if cid is None or cid in seen:
            continue
        seen.add(cid)
        name = c.get("title") or " ".join(x for x in (c.get("first_name"), c.get("last_name")) if x) or c.get("username") or str(cid)
        out.append({"id": str(cid), "name": name, "type": c.get("type") or ""})
    return out[:20]


def unattended_system(now, extra=""):
    """沒有人在電腦前時的系統提示：帶現在時間、不寒暄不反問、適合手機看。"""
    lt = time.localtime(now)
    head = (f"現在是{time.strftime('%Y-%m-%d %H:%M', lt)}（星期{WEEKDAYS[lt.tm_wday]}）。這是排定時間自動執行的任務，"
            "旁邊沒有人可以回答問題：不要寒暄、不要反問、不要說「我無法」，直接把事情做完並交出結果。"
            "結果會推送到手機，用條列、段落短一點；引用網路資料要附來源網址。用任務描述的語言回答，中文一律用繁體中文（台灣用語）。")
    return head + (f"\n\n使用者另外的指示：{extra}" if extra else "")


def strip_think(text):
    """有的模型把思考寫在<think>裡：推送與存檔只留正文。"""
    return re.sub(r"<think>.*?(</think>|$)", "", text or "", flags=re.S).strip()
