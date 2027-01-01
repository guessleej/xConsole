"""聯網搜尋：可以選好幾個搜尋引擎，前面的連不上就換下一個（/api/settings/search、對話與Agent的web_search）。

連外一律走chattools的位址檢查：DNS只解析一次、只連公開位址、驗憑證、不跟轉址；只有管理者自己填的「自訂」可以在內網。
搜尋字只放在查詢參數或本文，金鑰只走標頭。對方要求人機驗證或限流就換下一個引擎，不嘗試繞過。
"""
import json
import re
import threading
import time
import urllib.parse
import xml.etree.ElementTree as ET
from html.parser import HTMLParser

import chattools

LIMIT = 8
COOLDOWN = 600                         # 被限流的引擎先休息多久
REPLY_MAX = 2 * 1024 * 1024

# official：有沒有正式的程式介面；key：要不要金鑰。順序＝畫面上的順序
ENGINES = [
    {"id": "custom", "name": "自訂（SearXNG）", "key": False, "official": True,
     "why": "自己架的搜尋服務，搜尋字不離開你的網路；一台SearXNG可以同時查Google、Bing等多家"},
    {"id": "brave", "name": "Brave Search", "key": True, "official": True,
     "why": "Brave提供的正式程式介面，要到它的網站申請金鑰"},
    {"id": "google", "name": "Google（經Serper）", "key": True, "official": True,
     "why": "Google自己的搜尋程式介面在2027年1月1日停止服務，改由Serper這家公司代查Google，要到它的網站申請金鑰"},
    {"id": "bing", "name": "Bing", "key": False, "official": False,
     "why": "用Bing公開的RSS結果，免金鑰；微軟註明只供個人、非商業使用，公司或機關請改用有金鑰的引擎"},
    {"id": "duckduckgo", "name": "DuckDuckGo", "key": False, "official": False,
     "why": "讀DuckDuckGo的純文字結果頁，免金鑰；它沒有正式的程式介面，隨時可能擋下"},
]
IDS = [e["id"] for e in ENGINES]
NAMES = {e["id"]: e["name"] for e in ENGINES}
KEYED = {e["id"] for e in ENGINES if e["key"]}


class Busy(chattools.FetchError):
    """對方限流或要求人機驗證：先不要再問它。"""


def _clean(title, url, snippet):
    url = str(url or "").strip()
    if not re.match(r"https?://", url):
        return None

    def strip(s):
        return re.sub(r"\s+", " ", re.sub(r"</?(?:strong|b|em)>", "", str(s or ""))).strip()
    return {"title": strip(title)[:200], "url": url[:500], "snippet": strip(snippet)[:400]}


def _get(method, url, headers=None, payload=None, timeout=12):
    code, raw = chattools.request_bytes(method, url, payload, headers, timeout, limit=REPLY_MAX)
    if code in (202, 403, 429):
        raise Busy("對方要求人機驗證或限制次數" if code != 403 else "對方拒絕（金鑰不對或被擋）")
    if code in (401, 422):
        raise chattools.FetchError("金鑰不對")
    if code != 200:
        raise chattools.FetchError(f"對方回{code}")
    return raw


def _json(raw):
    try:
        return json.loads(raw)
    except ValueError as exc:
        raise chattools.FetchError("對方回的不是JSON") from exc


def brave(q, key):
    url = "https://api.search.brave.com/res/v1/web/search?" + urllib.parse.urlencode({"q": q, "count": LIMIT})
    return chattools.parse_results(_json(_get("GET", url, {"X-Subscription-Token": key})), LIMIT)


def google(q, key):
    d = _json(_get("POST", "https://google.serper.dev/search", {"X-API-KEY": key}, {"q": q, "gl": "tw", "hl": "zh-tw", "num": LIMIT}))
    return [x for r in (d.get("organic") or []) if isinstance(r, dict) and (x := _clean(r.get("title"), r.get("link"), r.get("snippet")))]


def parse_rss(raw):
    if re.search(rb"<!(?:DOCTYPE|ENTITY)", raw[:4096], re.I):
        raise chattools.FetchError("對方回的內容格式不對")
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as exc:
        raise Busy("對方沒有回搜尋結果（可能要求人機驗證）") from exc
    return [x for it in root.iter("item") if (x := _clean(it.findtext("title"), it.findtext("link"), it.findtext("description")))]


def bing(q, _key):
    return parse_rss(_get("GET", "https://www.bing.com/search?" + urllib.parse.urlencode({"q": q, "format": "rss", "mkt": "zh-TW"})))


class _Ddg(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.rows, self.into, self.blocked = [], None, False

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        cls = (a.get("class") or "").split()
        if any(c.startswith("anomaly-modal") for c in cls):
            self.blocked = True
        if tag == "a" and "result__a" in cls:
            href = urllib.parse.urlsplit(a.get("href") or "")
            real = (urllib.parse.parse_qs(href.query).get("uddg") or [""])[0] if href.path == "/l/" else a.get("href") or ""
            self.rows.append({"title": "", "url": real, "snippet": ""})
            self.into = "title"
        elif tag == "a" and "result__snippet" in cls and self.rows:
            self.into = "snippet"

    def handle_endtag(self, tag):
        if tag == "a":
            self.into = None

    def handle_data(self, data):
        if self.into:
            self.rows[-1][self.into] += data


def parse_ddg(html):
    p = _Ddg()
    p.feed(html)
    if p.blocked:
        raise Busy("對方要求人機驗證")
    # 廣告的網址指回它自己的轉址服務，不是搜尋結果
    return [x for r in p.rows if (x := _clean(r["title"], r["url"], r["snippet"])) and "duckduckgo.com/y.js" not in x["url"]]


def duckduckgo(q, _key):
    return parse_ddg(_get("GET", "https://html.duckduckgo.com/html/?" + urllib.parse.urlencode({"q": q, "kl": "tw-tzh"})).decode("utf-8", "replace"))


CALLS = {"brave": brave, "google": google, "bing": bing, "duckduckgo": duckduckgo}


class Search:
    """config()→設定（engines：照順序的引擎；url、header：自訂端點）；key_of(引擎)→金鑰原文。"""

    def __init__(self, config, key_of):
        self.config, self.key_of = config, key_of
        self.rest, self.lock = {}, threading.Lock()

    def order(self):
        """設定好、現在能用的引擎，照管理者排的順序。舊設定只有自訂端點，沒有engines這個鍵。"""
        c = self.config()
        custom = bool(c.get("url")) and chattools.search_config_ok(c["url"])
        want = c.get("engines")
        want = want if isinstance(want, list) else ["custom"]
        return [e for e in want if e in IDS and (custom if e == "custom" else e not in KEYED or bool((c.get("keys") or {}).get(e)))]

    def one(self, eng, q):
        """只問一個引擎。"""
        if eng == "custom":
            return chattools.search(self.config(), q, self.key_of("custom"))[:LIMIT]
        return CALLS[eng](q, self.key_of(eng))[:LIMIT]

    def run(self, query):
        """照順序問，第一個有結果的就用它。回{results, engine, tried}；全部失敗丟FetchError。"""
        q = str(query or "").strip()[:300]
        if not q:
            raise chattools.FetchError("搜尋字是空的")
        order = self.order()
        if not order:
            raise chattools.FetchError("管理者還沒設定搜尋服務")
        now = time.monotonic()
        ready = [e for e in order if self.rest.get(e, 0) <= now] or order
        tried, answered = [], ""
        for e in ready:
            try:
                rows = self.one(e, q)
            except chattools.FetchError as exc:
                if isinstance(exc, Busy):
                    with self.lock:
                        self.rest[e] = time.monotonic() + COOLDOWN
                tried.append({"engine": NAMES[e], "error": str(exc)})
                continue
            if rows:
                return {"results": rows, "engine": NAMES[e], "tried": tried}
            answered = answered or NAMES[e]
            tried.append({"engine": NAMES[e], "error": "沒有找到結果"})
        if answered:
            return {"results": [], "engine": answered, "tried": tried}
        raise chattools.FetchError("每個搜尋引擎都沒有回應：" + "；".join(f"{t['engine']}{t['error']}" for t in tried))
