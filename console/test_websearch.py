#!/usr/bin/env python3
"""聯網搜尋引擎的自我檢查：Bing RSS與DuckDuckGo結果頁的解析、廣告與非http網址略過、
照順序備援、被限流或要求人機驗證就換下一個並先休息、金鑰只走標頭、沒填金鑰的引擎不算數、
設定端點的權限與金鑰加密落地。
跑法：python3 test_websearch.py（隔離HOME，不連外）
"""
import json
import os
import sys
import tempfile

os.environ["HOME"] = tempfile.mkdtemp(prefix="xc-search-")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import chattools  # noqa: E402
import websearch as W  # noqa: E402
import xconsole_server as x  # noqa: E402

OK = True


def check(name, cond, detail=""):
    global OK
    print(f"[{'通過' if cond else '失敗'}] {name}" + (f"：{detail}" if detail and not cond else ""))
    OK = OK and bool(cond)


def fails(fn, kind=chattools.FetchError):
    try:
        fn()
    except kind as exc:
        return str(exc) or "（沒有訊息）"
    return ""


RSS = ('<?xml version="1.0" encoding="utf-8"?><rss version="2.0"><channel><title>x</title>'
       '<item><title>台灣 &lt;b&gt;天氣&lt;/b&gt;</title><link>https://a.example/1</link><description>今天\n多雲</description></item>'
       '<item><title>壞的</title><link>javascript:alert(1)</link><description>x</description></item></channel></rss>').encode()
DDG = '''<div class="result"><a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fb.example%2F2%3Fa%3D1&amp;rut=x">第二 <b>筆</b></a>
<a class="result__snippet" href="x">說明<b>重點</b></a></div>
<div class="result"><a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fduckduckgo.com%2Fy.js%3Fad_domain%3Dx">廣告</a></div>'''

check("RSS：標題去標籤、摘要收成一行、非http網址略過", W.parse_rss(RSS) == [{"title": "台灣 天氣", "url": "https://a.example/1", "snippet": "今天 多雲"}], W.parse_rss(RSS))
check("RSS：有DOCTYPE／ENTITY就拒收（實體展開攻擊）", "格式不對" in fails(lambda: W.parse_rss(b'<!DOCTYPE x [<!ENTITY a "b">]><rss/>')))
check("RSS：回來的是網頁（人機驗證）就當成被擋", bool(fails(lambda: W.parse_rss(b"<html><body>captcha<br></body>"), W.Busy)))
check("結果頁：還原真正的網址、廣告不算", W.parse_ddg(DDG) == [{"title": "第二 筆", "url": "https://b.example/2?a=1", "snippet": "說明重點"}], W.parse_ddg(DDG))
check("結果頁：出現人機驗證就換下一家，不嘗試繞過", bool(fails(lambda: W.parse_ddg('<div class="anomaly-modal__title">x</div>'), W.Busy)))

# ---- 順序與備援
CFG = {"url": "", "engines": ["google", "brave", "duckduckgo", "bing"], "keys": {"brave": "sealed"}}
CALLED = []


def fake(name, out):
    def go(q, key):
        CALLED.append((name, key))
        if isinstance(out, Exception):
            raise out
        return out
    return go


S = W.Search(lambda: CFG, lambda e: {"brave": "BKEY"}.get(e, ""))
check("沒填金鑰的Google不算數，其他照順序", S.order() == ["brave", "duckduckgo", "bing"], S.order())
check("舊設定只有自訂端點：沿用", W.Search(lambda: {"url": "https://s.example/?q={q}"}, lambda e: "").order() == ["custom"])
check("什麼都沒設：空的", W.Search(lambda: {}, lambda e: "").order() == [])
real = dict(W.CALLS)
ROW = [{"title": "t", "url": "https://c.example", "snippet": ""}]
W.CALLS.update(brave=fake("brave", W.Busy("限制次數")), duckduckgo=fake("ddg", []), bing=fake("bing", ROW))
got = S.run("  天氣 ")
check("前兩家沒結果：用第三家，並說明前面為什麼沒用上", got["engine"] == "Bing" and got["results"] == ROW and [t["engine"] for t in got["tried"]] == ["Brave Search", "DuckDuckGo"], got)
check("金鑰只交給自己那一家", CALLED == [("brave", "BKEY"), ("ddg", ""), ("bing", "")], CALLED)
CALLED.clear()
S.run("天氣")
check("被限流的那家先休息，不再一直問它", [c[0] for c in CALLED] == ["ddg", "bing"], CALLED)
W.CALLS.update(bing=fake("bing", chattools.FetchError("連不上")), duckduckgo=fake("ddg", chattools.FetchError("連不上")))
S.rest.clear()
msg = fails(lambda: S.run("天氣"))
check("全部失敗：逐家講原因", all(w in msg for w in ("Brave Search", "DuckDuckGo", "Bing")), msg)
W.CALLS.update(duckduckgo=fake("ddg", []))
check("有人回應但沒找到：回空的，不是錯誤", S.run("天氣")["results"] == [])
check("空的搜尋字擋下", "空的" in fails(lambda: S.run("  ")))
W.CALLS.update(real)

SENT = {}


def capture(method, url, payload=None, headers=None, timeout=20, allow=None, limit=0):
    SENT.update(method=method, url=url, payload=payload, headers=headers)
    return SENT.get("code", 200), SENT.get("raw", b'{"web":{"results":[]},"organic":[{"title":"t","link":"https://d.example","snippet":"s"}]}')


orig, chattools.request_bytes = chattools.request_bytes, capture
W.brave("客戶名單", "SECRETKEY-1")
check("Brave：金鑰在標頭、不在網址", SENT["headers"] == {"X-Subscription-Token": "SECRETKEY-1"} and "SECRETKEY" not in SENT["url"], SENT)
rows = W.google("天氣", "SECRETKEY-2")
check("Google：金鑰在標頭、搜尋字在本文", SENT["headers"] == {"X-API-KEY": "SECRETKEY-2"} and "SECRETKEY" not in SENT["url"] + json.dumps(SENT["payload"]) and rows[0]["url"] == "https://d.example", SENT)
SENT["code"] = 429
check("429＝限流（先休息）", bool(fails(lambda: W.bing("x", ""), W.Busy)))
SENT["code"] = 401
check("401＝金鑰不對", "金鑰不對" in fails(lambda: W.brave("x", "k")))
chattools.request_bytes = orig

# ---- 設定
err, det = x.search_save({"order": ["brave", "bing"], "keys": {"brave": "brave-key-PLAIN-0001"}})
raw = json.dumps(x.fleet())
check("設定：金鑰加密落地、回給畫面與稽核都沒有金鑰", err is None and "PLAIN" not in raw + json.dumps(x.search_public()) + json.dumps(det) and x.search_key("brave") == "brave-key-PLAIN-0001", det)
check("  選了的順序記住、brave標成已設定", x.search_public()["order"] == ["brave", "bing"] and [e["key_set"] for e in x.search_public()["engines"] if e["id"] == "brave"] == [True])
x.search_save({"order": ["bing", "brave"]})
check("  沒帶金鑰＝保留", x.search_key("brave") == "brave-key-PLAIN-0001" and x.SEARCH.order() == ["bing", "brave"])
x.search_save({"clear_keys": ["brave"]})
check("  清除金鑰：那家就不算數", x.search_key("brave") == "" and x.SEARCH.order() == ["bing"])
for why, bad in (("不認得的引擎", {"order": ["yahoo"]}), ("重複", {"order": ["bing", "bing"]}), ("不是清單", {"order": "bing"}),
                 ("免金鑰的引擎給金鑰", {"keys": {"bing": "x"}}), ("金鑰有換行（標頭注入）", {"keys": {"brave": "a\r\nX: b"}})):
    check(f"  擋下：{why}", x.search_save(bad)[0], x.search_save(bad))
x.search_save({"order": []})
check("  全部取消勾選：對話就沒有聯網搜尋", x.SEARCH.order() == [])

print("全部通過" if OK else "有項目失敗")
sys.exit(0 if OK else 1)
