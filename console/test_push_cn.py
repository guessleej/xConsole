#!/usr/bin/env python3
"""定時任務的中國推送管道（LocModel 3.6.2比對5.7）：微信Server醬、PushPlus、企業微信群機器人、QQ Qmsg醬、QQ OneBot、釘釘群機器人、飛書群機器人。驗：
- 設定檢查：必填與選填、格式、只留這個方式用到的欄位、改設定時機密沒重填沿用舊的、選填密鑰可清除
- 網域：使用者貼的Webhook網址只認官方網域、https、預設埠；偽造的網址（相似網域、帳密、別的埠、http、多帶參數）一律拒收
- 請求格式照官方文件；釘釘加簽、飛書簽名校驗由假伺服器用獨立寫的演算法驗；錯誤講人話（SendKey不對、關鍵詞沒對上）
- 安全：機密加密落地（資料庫找不到明文）、不進稽核與錯誤回應（對方把令牌寫在錯誤裡也遮掉）、連外驗憑證、
  固定網域的服務只連網際網路、OneBot比照自訂Webhook（一般帳號只能https且只連網際網路，管理員可連內網但不准本機）、
  每個人只看得到自己的管道、沒登入不能設
- 畫面：服務所在地與「中國來源」紅底標籤、預設仍是Telegram、視窗不能點背景關、Enter擋輸入法
全部用本機假伺服器（自簽憑證、假的DNS），不對真的服務送任何訊息。跑法：python3 test_push_cn.py
"""
import base64
import hashlib
import hmac
import json
import os
import re
import socket
import ssl
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TMP = tempfile.mkdtemp(prefix="xc-pushcn-")
os.environ["XCONSOLE_HOME"] = TMP
os.environ["HOME"] = TMP
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(os.path.dirname(HERE), "agent")]
import chattools  # noqa: E402
import schedules as SC  # noqa: E402
import tls  # noqa: E402
import xconsole_server as x  # noqa: E402

OK = True


def check(name, cond, detail=""):
    global OK
    print(f"[{'通過' if cond else '失敗'}] {name}" + (f"：{detail}" if detail != "" and not cond else ""))
    OK = OK and bool(cond)


def bad(fn, *a, **k):
    try:
        fn(*a, **k)
    except SC.Bad as exc:
        return str(exc)
    return None


def rnd(n):
    return base64.b32encode(os.urandom(n)).decode()[:n]


SC_KEY = "SCT" + "123456" + "T" + rnd(24)
SC3_KEY = "sctp12345t" + rnd(24).lower()
PP_TOKEN = os.urandom(16).hex()
WC_KEY = f"{os.urandom(4).hex()}-{os.urandom(2).hex()}-{os.urandom(2).hex()}-{os.urandom(2).hex()}-{os.urandom(6).hex()}"
QMSG_KEY = os.urandom(16).hex()
DING_TOKEN = os.urandom(32).hex()
DING_SECRET = "SEC" + os.urandom(32).hex()
FS_HOOK = os.urandom(4).hex() + "-" + os.urandom(12).hex()
FS_SECRET = rnd(20)
OB_TOKEN = "ob-" + os.urandom(12).hex()
WECOM_URL = f"https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key={WC_KEY}"
DING_URL = f"https://oapi.dingtalk.com/robot/send?access_token={DING_TOKEN}"
FS_URL = f"https://open.feishu.cn/open-apis/bot/v2/hook/{FS_HOOK}"
ALL_SECRETS = (SC_KEY, SC3_KEY, PP_TOKEN, WC_KEY, QMSG_KEY, DING_TOKEN, DING_SECRET, FS_HOOK, FS_SECRET, OB_TOKEN)

# ---------------------------------------------------------------- 設定檢查（純邏輯）
cc = SC.clean_channel
check("Server醬：三種版本的SendKey都收、格式不對擋下", not bad(cc, {"kind": "serverchan", "key": SC_KEY}) and not bad(cc, {"kind": "serverchan", "key": SC3_KEY})
      and not bad(cc, {"kind": "serverchan", "key": "scx-42-" + rnd(20)}) and "SendKey格式不對" in (bad(cc, {"kind": "serverchan", "key": "abc/../x"}) or "")
      and "請填SendKey" in (bad(cc, {"kind": "serverchan"}) or ""))
check("  三種版本各走官方入口（Max與Server醬³的子網域是Key裡的使用者編號）",
      SC.serverchan_url(SC_KEY).startswith("https://sctapi.ftqq.com/") and SC.serverchan_url(SC3_KEY).startswith("https://12345.push.ft07.com/send/")
      and SC.serverchan_url("scx-42-abcdEFGH").startswith("https://42.max.ft07.com/"))
pub, sec = cc({"kind": "serverchan", "key": SC_KEY, "url": "https://evil.example/", "token": "x" * 20, "chat_id": "1"})
check("  只留這個方式用到的欄位（多送的網址、令牌不存）", pub == {"kind": "serverchan", "name": "Server醬（微信）"} and sec == {"key": SC_KEY}, (pub, sec))
check("PushPlus：Token必填、只收英數字", not bad(cc, {"kind": "pushplus", "token": PP_TOKEN}) and bad(cc, {"kind": "pushplus", "token": "a b"})
      and bad(cc, {"kind": "pushplus"}))
check("企業微信：整段網址或只貼key都收，存的是key", cc({"kind": "wecom", "url": WECOM_URL})[1] == {"key": WC_KEY}
      and cc({"kind": "wecom", "url": WC_KEY})[1] == {"key": WC_KEY})
FORGED_WECOM = [
    f"https://qyapi.weixin.qq.com.evil.example/cgi-bin/webhook/send?key={WC_KEY}",
    f"https://evil.example/qyapi.weixin.qq.com/cgi-bin/webhook/send?key={WC_KEY}",
    f"https://qyapi.weixin.qq.com@evil.example/cgi-bin/webhook/send?key={WC_KEY}",
    f"https://user:pw@qyapi.weixin.qq.com/cgi-bin/webhook/send?key={WC_KEY}",
    f"http://qyapi.weixin.qq.com/cgi-bin/webhook/send?key={WC_KEY}",
    f"https://qyapi.weixin.qq.com:8443/cgi-bin/webhook/send?key={WC_KEY}",
    f"https://qyapi.weixin.qq.com/cgi-bin/webhook/send/../../x?key={WC_KEY}",
    f"https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key={WC_KEY}&debug=1",
    f"https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key={WC_KEY}#x",
    f"https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key={WC_KEY}&key=other-key-0000000000",
]
check("  偽造的網址（相似網域、帳密、http、別的埠、改路徑、多帶參數、片段）全部擋下",
      all(bad(cc, {"kind": "wecom", "url": u}) for u in FORGED_WECOM), [u for u in FORGED_WECOM if not bad(cc, {"kind": "wecom", "url": u})])
check("  主機名稱大小寫不影響", not bad(cc, {"kind": "wecom", "url": WECOM_URL.replace("qyapi.weixin.qq.com", "QYAPI.Weixin.QQ.com")}))
check("Qmsg醬：發到群要填群號，不發到群就不存群號", bad(cc, {"kind": "qmsg", "key": QMSG_KEY, "group": True}) is not None
      and cc({"kind": "qmsg", "key": QMSG_KEY, "group": False, "target": "123456"})[0] == {"kind": "qmsg", "name": "Qmsg醬（QQ）", "group": False}
      and cc({"kind": "qmsg", "key": QMSG_KEY, "group": True, "target": "987654321"})[0]["target"] == "987654321"
      and bad(cc, {"kind": "qmsg", "key": QMSG_KEY, "group": True, "target": "12ab"}))
check("OneBot：接收號必填、一般帳號只能https、管理員可以http、網址不准帶參數",
      bad(cc, {"kind": "onebot", "url": "https://bot.example.net"}) is not None
      and "只能用https" in (bad(cc, {"kind": "onebot", "url": "http://napcat.lan:3000", "target": "10001"}) or "")
      and not bad(cc, {"kind": "onebot", "url": "http://napcat.lan:3000", "target": "10001"}, None, True)
      and bad(cc, {"kind": "onebot", "url": "https://bot.example.net/?access_token=x", "target": "10001"}) is not None
      and bad(cc, {"kind": "onebot", "url": "ftp://bot.example.net", "target": "10001"}) is not None)
pub, sec = cc({"kind": "onebot", "url": "https://bot.example.net/", "target": "10001", "token": OB_TOKEN})
check("  Access Token存在機密、公開欄位只說有沒有設；結尾斜線拿掉", sec == {"url": "https://bot.example.net", "token": OB_TOKEN} and pub["auth"] is True
      and OB_TOKEN not in json.dumps(pub))
p2, s2 = cc({"kind": "onebot", "target": "10001", "group": True}, sec)
p3, s3 = cc({"kind": "onebot", "target": "10001", "clear_token": True}, sec)
check("  改設定沒重填就沿用舊的位址與Token；勾清除就拿掉", s2 == sec and p2["group"] is True and s3 == {"url": "https://bot.example.net"} and p3["auth"] is False)
check("釘釘：網址或只貼access_token都收；加簽密鑰要SEC開頭", cc({"kind": "dingtalk", "url": DING_URL})[1] == {"token": DING_TOKEN}
      and cc({"kind": "dingtalk", "url": DING_TOKEN, "secret": DING_SECRET})[1] == {"token": DING_TOKEN, "secret": DING_SECRET}
      and "SEC開頭" in (bad(cc, {"kind": "dingtalk", "url": DING_URL, "secret": "abc12345678901234567"}) or ""))
FORGED_DING = [DING_URL.replace("oapi.dingtalk.com", "oapi.dingtalk.com.evil.example"), DING_URL.replace("https://", "http://"),
               DING_URL.replace("/robot/send", "/robot/send2"), DING_URL + "&timestamp=1&sign=x", DING_URL.replace("oapi.dingtalk.com", "evil.example")]
check("  偽造的釘釘網址擋下", all(bad(cc, {"kind": "dingtalk", "url": u}) for u in FORGED_DING))
pub, sec = cc({"kind": "dingtalk", "url": DING_URL, "secret": DING_SECRET})
check("  改名不重填：網址與密鑰都沿用；勾清除只拿掉密鑰", cc({"kind": "dingtalk", "name": "新名"}, sec)[1] == sec
      and cc({"kind": "dingtalk", "clear_secret": True}, sec) == ({"kind": "dingtalk", "name": "釘釘群機器人", "signed": False}, {"token": DING_TOKEN}))
check("飛書：飛書與Lark國際版的網址都收，其他擋下", cc({"kind": "feishu", "url": FS_URL})[1] == {"host": "open.feishu.cn", "hook": FS_HOOK}
      and cc({"kind": "feishu", "url": FS_URL.replace("open.feishu.cn", "open.larksuite.com")})[0]["host"] == "open.larksuite.com"
      and all(bad(cc, {"kind": "feishu", "url": u}) for u in (FS_URL.replace("open.feishu.cn", "open.feishu.cn.evil.example"), FS_URL + "?x=1",
                                                            FS_URL.replace("/v2/", "/v1/"), FS_URL.replace("https", "http"), "https://open.feishu.cn/")))
check("  服務所在地：飛書是中國、Lark是新加坡，兩個都標中國來源",
      SC.chan_region({"kind": "feishu", "host": "open.feishu.cn"}) == ("中國（字節跳動飛書）", True)
      and SC.chan_region({"kind": "feishu", "host": "open.larksuite.com"}) == (SC.LARK_REGION, True))
check("每個中國的服務都標中國來源，Telegram與自訂Webhook不標", all(SC.CHAN_INFO[k][2] for k in ("serverchan", "pushplus", "wecom", "qmsg", "onebot", "dingtalk", "feishu"))
      and not SC.CHAN_INFO["telegram"][2] and not SC.CHAN_INFO["webhook"][2])

# ---------------------------------------------------------------- 簽名演算法（以官方文件的寫法另外實作一次對照）


def ding_ok(secret, ts, sign):
    raw = f"{ts}\n{secret}".encode("utf-8")
    want = base64.b64encode(hmac.new(secret.encode("utf-8"), raw, digestmod=hashlib.sha256).digest()).decode()
    return hmac.compare_digest(want, sign)


def feishu_ok(secret, ts, sign):
    key = f"{ts}\n{secret}".encode("utf-8")
    want = base64.b64encode(hmac.new(key, digestmod=hashlib.sha256).digest()).decode()
    return hmac.compare_digest(want, sign)


ts = 1764900000123
check("釘釘加簽：HMAC-SHA256、Base64、URL編碼", ding_ok(DING_SECRET, ts, urllib.parse.unquote_plus(SC.dingtalk_sign(DING_SECRET, ts)))
      and not ding_ok(DING_SECRET + "x", ts, urllib.parse.unquote_plus(SC.dingtalk_sign(DING_SECRET, ts)))
      and "+" not in SC.dingtalk_sign(DING_SECRET, ts) and "/" not in SC.dingtalk_sign(DING_SECRET, ts))
check("飛書簽名：以時間戳與密鑰當金鑰、對空字串簽", feishu_ok(FS_SECRET, 1764900000, SC.feishu_sign(FS_SECRET, 1764900000))
      and not feishu_ok(FS_SECRET, 1764900001, SC.feishu_sign(FS_SECRET, 1764900000)))

# ---------------------------------------------------------------- 請求格式
NOW = 1764900000.5
LONG = "長" * 9000
url, body, hdr = SC.push_request({"kind": "serverchan"}, {"key": SC_KEY}, "第一行\n第二行很長" * 10, LONG, NOW)
check("Server醬：title不換行、32字以內，desp放內容", url == f"https://sctapi.ftqq.com/{SC_KEY}.send" and "\n" not in body["title"] and len(body["title"]) <= 32
      and body["desp"] == LONG and not hdr)
url, body, hdr = SC.push_request({"kind": "pushplus"}, {"token": PP_TOKEN}, "標題", "內容", NOW)
check("PushPlus：Token放在內容不放網址、https、markdown", url == "https://www.pushplus.plus/send" and body["token"] == PP_TOKEN and PP_TOKEN not in url
      and body["template"] == "markdown")
url, body, _ = SC.push_request({"kind": "wecom"}, {"key": WC_KEY}, "標題", LONG, NOW)
check("企業微信：markdown、不超過4096位元組、網址照官方格式重組", url == WECOM_URL and body["msgtype"] == "markdown"
      and len(body["markdown"]["content"].encode()) <= 4096)
url, body, _ = SC.push_request({"kind": "qmsg", "group": True, "target": "987654321"}, {"key": QMSG_KEY}, "標題", LONG, NOW)
check("Qmsg醬：JSON入口、1800字以內、發到群帶群號", url == f"https://qmsg.zendee.cn/v3/jsend/{QMSG_KEY}" and len(body["msg"]) <= 1800 and body["group"] == "987654321")
check("  不發到群就不帶群號", "group" not in SC.push_request({"kind": "qmsg", "group": False}, {"key": QMSG_KEY}, "t", "c", NOW)[1])
url, body, hdr = SC.push_request({"kind": "onebot", "target": "10001", "group": False}, {"url": "https://bot.example.net", "token": OB_TOKEN}, "t", "[CQ:at,qq=all]", NOW)
check("OneBot：私聊走send_private_msg、Token走標頭、auto_escape（CQ碼不會被執行）", url == "https://bot.example.net/send_private_msg"
      and body == {"user_id": 10001, "message": "t\n\n[CQ:at,qq=all]", "auto_escape": True} and hdr == {"Authorization": f"Bearer {OB_TOKEN}"})
check("  發到群走send_group_msg", SC.push_request({"kind": "onebot", "target": "10001", "group": True}, {"url": "https://b.example"}, "t", "c", NOW)[0].endswith("/send_group_msg"))
url, body, _ = SC.push_request({"kind": "dingtalk"}, {"token": DING_TOKEN, "secret": DING_SECRET}, "標題", LONG, NOW)
q = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
check("釘釘：加簽帶毫秒時間戳、內容帶關鍵詞xConsole、不超過上限", q["access_token"] == [DING_TOKEN] and q["timestamp"] == [str(int(NOW * 1000))]
      and ding_ok(DING_SECRET, q["timestamp"][0], q["sign"][0]) and "xConsole" in body["markdown"]["text"] and len(body["markdown"]["text"].encode()) <= 18000)
check("  沒設加簽就不帶時間戳與簽名", "sign=" not in SC.push_request({"kind": "dingtalk"}, {"token": DING_TOKEN}, "t", "c", NOW)[0])
url, body, _ = SC.push_request({"kind": "feishu"}, {"host": "open.feishu.cn", "hook": FS_HOOK, "secret": FS_SECRET}, "標題", "內容", NOW)
check("飛書：秒時間戳與簽名放內容、文字帶關鍵詞xConsole", url == FS_URL and body["timestamp"] == str(int(NOW)) and feishu_ok(FS_SECRET, body["timestamp"], body["sign"])
      and "xConsole" in body["content"]["text"] and body["msg_type"] == "text")
check("截位元組不切壞字", SC._cut_bytes("一二三四五", 10) == "一二…" and SC._cut_bytes("abc", 10) == "abc")

# ---------------------------------------------------------------- 錯誤講人話
E = SC.push_error
check("各家成功的寫法都認得", all(E(k, c, d) is None for k, c, d in (
    ("serverchan", 200, {"code": 0}), ("pushplus", 200, {"code": 200}), ("wecom", 200, {"errcode": 0}), ("qmsg", 200, {"success": True, "code": 0}),
    ("onebot", 200, {"status": "ok", "retcode": 0}), ("onebot", 200, {"status": "async", "retcode": 1}), ("dingtalk", 200, {"errcode": 0}),
    ("feishu", 200, {"code": 0, "msg": "success"}))))
check("  失敗不當成功：HTTP 200但內容說失敗", all(E(k, 200, d) for k, d in (
    ("serverchan", {"code": 40001}), ("pushplus", {"code": 903}), ("wecom", {"errcode": 93000}), ("qmsg", {"success": False, "code": 500}),
    ("onebot", {"status": "failed", "retcode": 100}), ("dingtalk", {"errcode": 310000, "errmsg": "x"}), ("feishu", {"code": 19024}))))
check("  講人話：SendKey不對、Token不對、機器人被移出群、KEY不對",
      "SendKey不對" in E("serverchan", 200, {"code": 40001, "message": "[AUTH]错误的Key"}) and "Token不對" in E("pushplus", 200, {"code": 903})
      and "移出群" in E("wecom", 200, {"errcode": 93000, "errmsg": "invalid webhook url"}) and "KEY不對" in E("qmsg", 200, {"success": False, "message": "错误的KEY"}))
check("  釘釘：關鍵詞、加簽、IP白名單分開講", "關鍵詞沒對上" in E("dingtalk", 200, {"errcode": 310000, "errmsg": "keywords not in content"})
      and "加簽密鑰不對" in E("dingtalk", 200, {"errcode": 310000, "errmsg": "sign not match"})
      and "白名單" in E("dingtalk", 200, {"errcode": 310000, "errmsg": "ip 1.2.3.4 not in whitelist"}))
check("  飛書：關鍵詞、簽名、太頻繁", "關鍵詞沒對上" in E("feishu", 200, {"code": 19024}) and "簽名校驗密鑰不對" in E("feishu", 200, {"code": 19021})
      and "太頻繁" in E("feishu", 200, {"code": 11232}))
check("  OneBot：沒帶Token、Token不對、不是OneBot的位址", "沒填" in E("onebot", 401, None) and "不對" in E("onebot", 403, None) and "不是OneBot" in E("onebot", 404, None))
check("遮罩：錯誤裡出現機密（含URL編碼後的）一律換掉", SC.mask(f"錯誤的KEY：{QMSG_KEY}", {"key": QMSG_KEY}) == "錯誤的KEY：＊＊＊"
      and SC.mask(urllib.parse.quote(DING_SECRET + "/="), {"secret": DING_SECRET + "/="}) == "＊＊＊")

# ---------------------------------------------------------------- 本機假伺服器：HTTPS（官方網域的自簽憑證）與OneBot（http）
SEEN = []
MODE = {"ding_keyword": None, "fs_keyword": None}
FAKE_DNS = {   # 名稱 → 假裝解析到的位址（位址檢查照這個做，實際連到本機的假伺服器）
    "api.telegram.org": "8.8.8.1", "sctapi.ftqq.com": "8.8.8.2", "12345.push.ft07.com": "8.8.8.3", "www.pushplus.plus": "8.8.8.4",
    "qyapi.weixin.qq.com": "8.8.8.5", "qmsg.zendee.cn": "8.8.8.6", "oapi.dingtalk.com": "8.8.8.7", "open.feishu.cn": "8.8.8.8",
    "open.larksuite.com": "8.8.8.9", "bot.example.net": "8.8.4.4",
    "napcat.lan": "192.168.50.10", "intranet-bot.example.net": "192.168.50.11", "localbot.lan": "127.0.0.1",
}
SERVER_SECRETS = {"ding": DING_SECRET, "fs": FS_SECRET}


def respond(r):
    h, path, b = r["host"], r["path"], r["body"] or {}
    if h == "sctapi.ftqq.com" or h.endswith(".push.ft07.com"):
        key = path.rsplit("/", 1)[-1].removesuffix(".send")
        return {"code": 0, "message": "", "data": {}} if key in (SC_KEY, SC3_KEY) else {"code": 40001, "message": "[AUTH]错误的Key"}
    if h == "www.pushplus.plus":
        return {"code": 200, "msg": "请求成功", "data": "abc"} if b.get("token") == PP_TOKEN else {"code": 903, "msg": "无效的用户token"}
    if h == "qyapi.weixin.qq.com":
        return {"errcode": 0, "errmsg": "ok"} if r["query"].get("key") == [WC_KEY] else {"errcode": 93000, "errmsg": "invalid webhook url"}
    if h == "qmsg.zendee.cn":
        key = path.rsplit("/", 1)[-1]
        return {"success": True, "code": 0, "message": "操作成功", "data": 42} if key == QMSG_KEY else \
            {"success": False, "code": 500, "message": f"错误的KEY：{key}", "data": None}
    if h == "oapi.dingtalk.com":
        q = r["query"]
        if q.get("access_token") != [DING_TOKEN]:
            return {"errcode": 300001, "errmsg": "token is not exist"}
        if "sign" in q and (abs(int(q["timestamp"][0]) / 1000 - time.time()) > 3600 or not ding_ok(SERVER_SECRETS["ding"], q["timestamp"][0], q["sign"][0])):
            return {"errcode": 310000, "errmsg": "sign not match, more: [https://ding-doc.dingtalk.com/doc#/serverapi2/qf2nxq]"}
        if MODE["ding_keyword"] and MODE["ding_keyword"] not in b["markdown"]["text"]:
            return {"errcode": 310000, "errmsg": "keywords not in content, more: [https://ding-doc.dingtalk.com/doc#/serverapi2/qf2nxq]"}
        return {"errcode": 0, "errmsg": "ok"}
    if h in ("open.feishu.cn", "open.larksuite.com"):
        if path != f"/open-apis/bot/v2/hook/{FS_HOOK}":
            return {"code": 19001, "msg": "param invalid: incoming webhook access token invalid"}
        if "sign" in b and (abs(int(b["timestamp"]) - time.time()) > 3600 or not feishu_ok(SERVER_SECRETS["fs"], b["timestamp"], b["sign"])):
            return {"code": 19021, "msg": "sign match fail or timestamp is not within one hour from current time"}
        if MODE["fs_keyword"] and MODE["fs_keyword"] not in b["content"]["text"]:
            return {"code": 19024, "msg": "Key Words Not Found"}
        return {"StatusCode": 0, "StatusMessage": "success", "code": 0, "data": {}, "msg": "success"}
    if h in ("bot.example.net", "napcat.lan"):
        auth = r["headers"].get("Authorization")
        if auth is None:
            return 401, None
        if auth != f"Bearer {OB_TOKEN}":
            return 403, None
        if path not in ("/send_private_msg", "/send_group_msg"):
            return 404, None
        return {"status": "ok", "retcode": 0, "data": {"message_id": 7}}
    if h == "api.telegram.org":
        return {"ok": True, "result": {}}
    return 404, None


class Fake(BaseHTTPRequestHandler):
    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        u = urllib.parse.urlsplit(self.path)
        rec = {"host": (self.headers.get("Host") or "").split(":")[0], "path": u.path, "query": urllib.parse.parse_qs(u.query), "raw_path": self.path,
               "headers": dict(self.headers), "body": json.loads(raw or b"null"), "tls": isinstance(self.connection, ssl.SSLSocket)}
        SEEN.append(rec)
        out = respond(rec)
        code, data = out if isinstance(out, tuple) else (200, out)
        data = json.dumps(data).encode() if data is not None else b""
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


cert, key = tls.generate_self_signed([h for h, ip in FAKE_DNS.items() if not ip.startswith(("192.", "127."))], cn="fake-cn-push")
cdir = tempfile.mkdtemp(dir=TMP)
CA = os.path.join(cdir, "c.pem")
for n, d in (("c.pem", cert), ("k.pem", key)):
    with open(os.path.join(cdir, n), "wb") as fh:
        fh.write(d)
https_srv = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
https_srv.socket = tls.make_context(CA, os.path.join(cdir, "k.pem")).wrap_socket(https_srv.socket, server_side=True)
http_srv = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
for s in (https_srv, http_srv):
    threading.Thread(target=s.serve_forever, daemon=True).start()

RESOLVED = []


def fake_resolve(host, port, allow=chattools.ip_ok):
    ip = FAKE_DNS.get(host)
    if ip is None:
        raise chattools.FetchError(f"找不到{host}")
    RESOLVED.append((host, ip, allow))
    if not allow(ip):
        raise chattools.FetchError(f"{host}指向內網或本機位址（{ip}），為了安全不讀")
    return ip


_create = socket.create_connection


def fake_create(addr, *a, **k):
    ip, port = addr
    if ip in FAKE_DNS.values() and ip != "127.0.0.1":
        return _create(("127.0.0.1", https_srv.server_address[1] if port == 443 else http_srv.server_address[1]), *a, **k)
    return _create(addr, *a, **k)


chattools.resolve = fake_resolve
chattools.socket.create_connection = fake_create

# ---------------------------------------------------------------- 主控台
x.update_fleet(lambda c: c.update(nodes=[{"id": "n1", "name": "本機", "host": "127.0.0.1", "group": "g-a"}]))
x.set_credentials("admin", "pushcn-test-pw-1")
srv = ThreadingHTTPServer(("127.0.0.1", 0), x.Handler)
threading.Thread(target=srv.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{srv.server_address[1]}"
SLOT = {"id": "main", "busy": True, "state": "active", "model": "gemma", "kind": "llama", "unit": "u"}
x.call_node = lambda node_id, path, method="GET", body=None, timeout=40: (200, {"slots": [dict(SLOT)]}) if path == "/state" else (200, {"ok": True})
x.model_call_json = lambda m, req: (200, {"choices": [{"message": {"content": "今天的摘要：一切正常。"}}]})
x.fleet_state = lambda *a, **k: {"nodes": [{"id": "n1", "name": "本機", "online": True, "state": {"slots": [dict(SLOT)]}}]}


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


def login(name, role):
    _, out = admin.req("POST", "/api/users/create", {"username": name, "display": name, "role": role})
    c = Client()
    c.req("POST", "/api/login", {"username": name, "password": out["password"]})
    c.req("POST", "/api/account/password", {"old": out["password"], "new": "pushcn-pass-0001"})
    c.req("POST", "/api/login", {"username": name, "password": "pushcn-pass-0001"})
    return c


admin = Client()
admin.req("POST", "/api/login", {"username": "admin", "password": "pushcn-test-pw-1"})
user = login("p1@cloudinfo.com.tw", "user")
other = login("p2@cloudinfo.com.tw", "user")

st, _ = Client().req("POST", "/api/push/save", {"kind": "serverchan", "key": SC_KEY})
check("沒登入不能設推送管道", st == 401, st)
st, lst = user.req("GET", "/api/schedules")
kinds = {k["kind"]: k for k in lst.get("push_kinds") or []}
check("清單帶每種方式的服務所在地與是否中國來源", set(kinds) == set(SC.CHAN_KINDS) and kinds["wecom"]["cn"] and kinds["wecom"]["region"].startswith("中國")
      and not kinds["telegram"]["cn"], kinds.get("wecom"))

CH = {}
for k, body in (("serverchan", {"key": SC_KEY}), ("serverchan3", {"kind": "serverchan", "key": SC3_KEY}), ("pushplus", {"token": PP_TOKEN}),
                ("wecom", {"url": WECOM_URL}), ("qmsg", {"key": QMSG_KEY, "group": True, "target": "987654321"}),
                ("onebot", {"url": "https://bot.example.net", "token": OB_TOKEN, "target": "10001"}),
                ("dingtalk", {"url": DING_URL, "secret": DING_SECRET}), ("feishu", {"url": FS_URL, "secret": FS_SECRET})):
    st, out = user.req("POST", "/api/push/save", {"kind": k, **body})
    CH[k] = out
    check(f"一般帳號建得出{k}管道，回應不含機密、帶所在地與中國來源", st == 200 and out.get("secret_set") and out.get("cn") is True and out.get("region")
          and not any(s in json.dumps(out, ensure_ascii=False) for s in ALL_SECRETS), (st, out))

st, out = user.req("POST", "/api/push/save", {"kind": "wecom", "url": FORGED_WECOM[0]})
check("API也擋偽造的Webhook網址，錯誤訊息講該長什麼樣", st == 400 and "qyapi.weixin.qq.com/cgi-bin/webhook/send" in out.get("error", ""), out)
st, out = user.req("POST", "/api/push/save", {"kind": "onebot", "url": "http://napcat.lan:3000", "target": "10001"})
check("  一般帳號的OneBot不能用http://", st == 400 and "https" in out.get("error", ""), out)
st2, out2 = user.req("POST", "/api/push/save", {"kind": "unknown"})
check("  不認得的方式擋下", st2 == 400 and "推送方式不對" in out2.get("error", ""))

raw = b"".join(open(f, "rb").read() for f in (x.STORE.path, x.STORE.path + "-wal") if os.path.exists(f))
check("資料庫裡找不到任何SendKey、Token、KEY、Webhook令牌、簽名密鑰的明文", not [s for s in ALL_SECRETS if s.encode() in raw])

# 連外要驗憑證：假伺服器的自簽憑證還沒被信任時，一律送不出去
SEEN.clear()
st, out = user.req("POST", f"/api/push/{CH['pushplus']['id']}/test", {})
check("連外驗憑證：對方憑證不被信任就不送（不提供關閉驗證）", st == 502 and "憑證驗證不過" in out.get("error", "") and not SEEN, out)
check("  原始碼沒有關閉驗證的寫法", not re.search(r"CERT_NONE|check_hostname\s*=\s*False|_create_unverified_context",
                                              open(os.path.join(HERE, "chattools.py"), encoding="utf-8").read() + open(os.path.join(HERE, "schedules.py"), encoding="utf-8").read()))
_ctx = ssl.create_default_context
chattools.ssl.create_default_context = lambda *a, **k: _ctx(cafile=CA)

for k in ("serverchan", "serverchan3", "pushplus", "wecom", "qmsg", "onebot", "dingtalk", "feishu"):
    SEEN.clear()
    RESOLVED.clear()
    st, out = user.req("POST", f"/api/push/{CH[k]['id']}/test", {})
    r = SEEN[-1] if SEEN else {}
    check(f"測試訊息：{k}送到了，走https、只連網際網路", st == 200 and out.get("ok") and r.get("tls") and RESOLVED and RESOLVED[-1][2] is chattools.ip_ok,
          (st, out, r.get("host")))
    if k == "serverchan":
        check("  Server醬：送到sctapi.ftqq.com、JSON有title與desp", r["host"] == "sctapi.ftqq.com" and r["path"] == f"/{SC_KEY}.send" and "desp" in r["body"])
    if k == "serverchan3":
        check("  Server醬³：送到使用者編號的子網域", r["host"] == "12345.push.ft07.com" and r["path"] == f"/send/{SC3_KEY}.send")
    if k == "pushplus":
        check("  PushPlus：Token在內容裡、網址沒有", r["path"] == "/send" and r["body"]["token"] == PP_TOKEN and PP_TOKEN not in r["raw_path"])
    if k == "wecom":
        check("  企業微信：送到官方網址", r["host"] == "qyapi.weixin.qq.com" and r["path"] == "/cgi-bin/webhook/send" and r["body"]["msgtype"] == "markdown")
    if k == "qmsg":
        check("  Qmsg醬：發到設定的群", r["path"] == f"/v3/jsend/{QMSG_KEY}" and r["body"]["group"] == "987654321")
    if k == "onebot":
        check("  OneBot：私聊、Bearer在標頭、純文字", r["path"] == "/send_private_msg" and r["headers"].get("Authorization") == f"Bearer {OB_TOKEN}"
              and r["body"]["auto_escape"] is True and r["body"]["user_id"] == 10001)
    if k == "dingtalk":
        check("  釘釘：加簽由假伺服器另外算過、對得上", "sign" in r["query"] and ding_ok(DING_SECRET, r["query"]["timestamp"][0], r["query"]["sign"][0]))
    if k == "feishu":
        check("  飛書：簽名由假伺服器另外算過、對得上", feishu_ok(FS_SECRET, r["body"]["timestamp"], r["body"]["sign"]))

# 錯誤講人話、而且不帶機密
MODE["ding_keyword"] = "公司告警"
st, out = user.req("POST", f"/api/push/{CH['dingtalk']['id']}/test", {})
check("釘釘的關鍵詞沒對上：講清楚要加xConsole", st == 502 and "關鍵詞沒對上" in out.get("error", "") and "xConsole" in out["error"], out)
MODE["ding_keyword"] = "xConsole"
st, out = user.req("POST", f"/api/push/{CH['dingtalk']['id']}/test", {})
check("  關鍵詞設成xConsole就送得到", st == 200, out)
MODE["fs_keyword"] = "公司告警"
st, out = user.req("POST", f"/api/push/{CH['feishu']['id']}/test", {})
check("飛書的關鍵詞沒對上：講清楚要加xConsole", st == 502 and "關鍵詞沒對上" in out.get("error", ""), out)
MODE["fs_keyword"] = None
SERVER_SECRETS["ding"] = "SEC" + "0" * 64
st, out = user.req("POST", f"/api/push/{CH['dingtalk']['id']}/test", {})
check("釘釘的加簽密鑰不對：講人話", st == 502 and "加簽密鑰不對" in out.get("error", ""), out)
SERVER_SECRETS["ding"] = DING_SECRET
wrong_key = os.urandom(16).hex()
st, bq = user.req("POST", "/api/push/save", {"kind": "qmsg", "key": wrong_key})
st, out = user.req("POST", f"/api/push/{bq['id']}/test", {})
check("Qmsg醬回的錯誤把KEY寫在裡面：回給畫面前遮掉", st == 502 and "KEY不對" in out.get("error", "") and wrong_key not in out["error"], out)
wrong_sc = "SCT1T" + rnd(20)
st, bs = user.req("POST", "/api/push/save", {"kind": "serverchan", "key": wrong_sc})
st, out = user.req("POST", f"/api/push/{bs['id']}/test", {})
check("SendKey不對：講人話", st == 502 and "SendKey不對" in out.get("error", "") and wrong_sc not in out["error"], out)
st, out = user.req("POST", "/api/push/save", {"id": CH["onebot"]["id"], "kind": "onebot", "target": "10001", "clear_token": True})
st, out = user.req("POST", f"/api/push/{CH['onebot']['id']}/test", {})
check("OneBot清掉Token之後：講清楚機器人要Token", st == 502 and "Access Token" in out.get("error", ""), out)
user.req("POST", "/api/push/save", {"id": CH["onebot"]["id"], "kind": "onebot", "target": "10001", "token": OB_TOKEN})

# OneBot是自架的：比照自訂Webhook
st, ib = user.req("POST", "/api/push/save", {"kind": "onebot", "url": "https://intranet-bot.example.net", "token": OB_TOKEN, "target": "10001"})
SEEN.clear()
st, out = user.req("POST", f"/api/push/{ib['id']}/test", {})
check("一般帳號的OneBot不能送到內網（名稱解析到內網位址就不連）", st == 502 and "內網" in out.get("error", "") and not SEEN, out)
st, ab = admin.req("POST", "/api/push/save", {"kind": "onebot", "url": "http://napcat.lan:3000", "token": OB_TOKEN, "target": "20002", "group": True})
SEEN.clear()
st, out = admin.req("POST", f"/api/push/{ab['id']}/test", {})
check("管理員的OneBot可以送到內網的http位址（發到群）", st == 200 and SEEN and SEEN[-1]["path"] == "/send_group_msg" and SEEN[-1]["body"]["group_id"] == 20002
      and not SEEN[-1]["tls"], out)
st, lb = admin.req("POST", "/api/push/save", {"kind": "onebot", "url": "http://localbot.lan:3000", "target": "20002"})
st, out = admin.req("POST", f"/api/push/{lb['id']}/test", {})
check("  但不能送到本機（避免拿來敲主控台自己）", st == 502 and "內網或本機" in out.get("error", ""), out)

st, out = other.req("POST", f"/api/push/{CH['wecom']['id']}/test", {})
check("別人的管道測不到、改不到、刪不到", st == 404 and other.req("POST", f"/api/push/{CH['wecom']['id']}/delete", {})[0] == 404
      and other.req("POST", "/api/push/save", {"id": CH["wecom"]["id"], "kind": "wecom", "url": WECOM_URL})[0] == 404
      and not other.req("GET", "/api/schedules")[1]["channels"])

# 定時任務：結果同時推到每一個勾選的管道；刪掉管道就從任務拿掉
ids = [CH[k]["id"] for k in ("serverchan", "pushplus", "wecom", "qmsg", "onebot", "dingtalk", "feishu")]
st, saved = user.req("POST", "/api/schedules/save", {"name": "每日摘要", "prompt": "整理今天的重點", "rule": {"kind": "daily", "time": "08:30"},
                                                    "target": {"kind": "local", "node": "n1", "slot": "main"}, "channels": ids})
SEEN.clear()
x.sched_execute("p1@cloudinfo.com.tw", saved["id"], True)
run = x.sched_get("p1@cloudinfo.com.tw", saved["id"])["runs"][0]
check("定時任務跑完：七個中國的管道都推送成功", run.get("ok") and [p["ok"] for p in run.get("pushes") or []] == [True] * 7, run.get("pushes"))
check("  內容是任務結果、標題是任務名稱", any(r["host"] == "qmsg.zendee.cn" and "每日摘要" in r["body"]["msg"] and "一切正常" in r["body"]["msg"] for r in SEEN))
audit = json.dumps(x.STORE.audit_list(1000), ensure_ascii=False)
check("稽核記了存檔、測試與執行，但不含任何機密", all(a in audit for a in ("push.save", "push.test", "schedule.run"))
      and not [s for s in ALL_SECRETS + (wrong_key, wrong_sc) if s in audit])
st, out = user.req("POST", f"/api/push/{CH['feishu']['id']}/delete", {})
check("刪掉管道：從用到它的任務拿掉", st == 200 and CH["feishu"]["id"] not in x.sched_get("p1@cloudinfo.com.tw", saved["id"])["channels"])

# ---------------------------------------------------------------- 畫面
js = open(os.path.join(HERE, "static", "schedule.js"), encoding="utf-8").read()
check("畫面：七種中國的推送方式都有設定欄位", all(f"\n  {k}: {{" in js for k in ("serverchan", "pushplus", "wecom", "qmsg", "onebot", "dingtalk", "feishu")))
check("  清單與新增視窗標服務所在地與中國來源（用同一個cnChip）", "服務所在地：" in js and "function chanCnChip()" in js and "const c = cnChip();" in js
      and js.count("chanCnChip()") >= 4)
check("  預設仍是Telegram（主按鈕），中國的服務要另外按一次才會出現", 'el("button", "btn sm primary", "加Telegram")' in js
      and 'el("button", "btn sm", "加微信、QQ、釘釘、飛書")' in js)
check("  新增視窗講清楚訊息會送到中國、政府案不得使用", "定時任務的結果會送到中國的伺服器" in js and "政府案與含個資的內容不得使用" in js)
cn = js[js.index("function editCnChannel"):]
check("  設定視窗走schedDialog（不能點背景關），Enter送出走imeGuard", "schedDialog(" in cn and "imeGuard(" in cn and "addEventListener(\"click\"" not in cn
      and "e.key" not in cn)
check("  機密欄位用密碼框、存好只顯示已設定、選填密鑰可以清除", 'input.type = type === "text" ? "text" : "password"' in cn and "已設定（要換才重填）" in cn
      and "清除這個設定" in cn)

print("\n全部通過" if OK else "\n有項目失敗")
sys.exit(0 if OK else 1)
