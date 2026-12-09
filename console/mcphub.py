"""MCP（Model Context Protocol）服務：把外部 MCP 服務的工具交給對話、Agent 與定時任務呼叫。

設定：跟 Claude Desktop 相容的 mcpServers JSON（也收 servers 或不包外層的物件），每個服務另有四個 xConsole 的鍵：
disabled（停用）、autoApprove（呼叫前不詢問）、shared（一般使用者可以用）、timeout（每次呼叫的秒數上限）。
只有管理員能設定：stdio 的服務在主控台這台起行程，等於執行程式。

傳輸：
- stdio：換行分隔的 JSON-RPC；行程只拿最少的環境變數，不把主控台自己的環境整包給它。
- Streamable HTTP：POST 回 JSON 或 SSE，帶 Mcp-Session-Id 與 MCP-Protocol-Version；連不上時退回舊版 HTTP+SSE。
  一律驗憑證（自建 CA 就匯入對方的 CA，不關驗證）、不跟轉址（免得把 Authorization 帶到別處）；
  http 只准本機與內網，連結本機（雲端中繼資料）一律不連。

機密：env 的值與 HTTP 標頭的值由呼叫端整筆加密落地；畫面與匯出只回 SECRET_MARK，存檔時看到它就沿用舊值。
這個檔只碰協定與行程，存檔、權限、稽核在 xconsole_server.py 的 mcp_* 函式。
"""
import base64
import binascii
import hashlib
import http.client
import ipaddress
import itertools
import json
import os
import re
import shutil
import signal
import socket
import ssl
import subprocess
import sys
import threading
import time
import urllib.parse
from collections import deque

PROTOCOL = "2025-06-18"
CLIENT = {"name": "xConsole", "version": "1"}
SECRET_MARK = "（已設定）"
SERVERS_MAX = 50
HOST_GUARD = None                # 主控台放進來的外部API白名單檢查（清單 #24）：回擋下的原因或None
TOOLS_MAX = 128                  # 一個服務最多交給模型幾個工具：工具一多，小模型就挑不對
CONNECT_TIMEOUT = 120            # 第一次 npx／uvx 要先下載套件，一兩分鐘是常態
CALL_TIMEOUT = 120
TEXT_MAX = 30000                 # 回給模型的文字上限
IMAGE_MAX = 4 * 1024 * 1024      # 一張圖解開後的大小上限
IMAGES_MAX = 4
IMAGE_MIME = ("image/png", "image/jpeg", "image/webp")
LOG_KEEP = 200
LINE_MAX = 16 * 1024 * 1024      # stdio 一則訊息的上限：服務一直吐也不會吃光記憶體
CRASH_WINDOW = 300
CRASH_MAX = 3                    # 5 分鐘內掛掉 3 次就不再自動重啟，等管理員看日誌
NAME_RX = re.compile(r"[\w .-]{1,48}")
ENV_RX = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,127}")
HEADER_RX = re.compile(r"[A-Za-z0-9-]{1,64}")
RESERVED_HEADERS = {"host", "content-type", "content-length", "accept", "mcp-session-id", "mcp-protocol-version",
                    "connection", "transfer-encoding"}
# 金鑰放在網址裡會留在各處的存取記錄：這幾個查詢參數名稱一律請管理員改寫進 headers
URL_SECRET_RX = re.compile(r"(^|[_-])(key|apikey|api_key|token|access_token|secret|password|passwd|auth|signature|sig)$", re.I)
STATE_NAMES = {"ready": "已連線", "starting": "連線中", "error": "連線失敗", "disabled": "已停用"}
# 給 stdio 服務的環境變數：照 MCP 官方 SDK 的預設清單，主控台自己環境裡的其他東西不外流
SAFE_ENV = ("APPDATA", "HOMEDRIVE", "HOMEPATH", "LOCALAPPDATA", "PATH", "PATHEXT", "PROCESSOR_ARCHITECTURE", "SYSTEMDRIVE",
            "SYSTEMROOT", "TEMP", "TMP", "USERNAME", "USERPROFILE", "PROGRAMFILES", "PROGRAMDATA", "COMSPEC", "WINDIR",
            "HOME", "LOGNAME", "SHELL", "TERM", "USER", "LANG", "LC_ALL", "TMPDIR")
RUNTIMES = {
    "npx": ("Node.js", "https://nodejs.org/"),
    "node": ("Node.js", "https://nodejs.org/"),
    "uvx": ("uv", "https://docs.astral.sh/uv/getting-started/installation/"),
    "uv": ("uv", "https://docs.astral.sh/uv/getting-started/installation/"),
    "docker": ("Docker", "https://docs.docker.com/get-docker/"),
    "python": ("Python", "https://www.python.org/downloads/"),
    "python3": ("Python", "https://www.python.org/downloads/"),
}


# 主控台一鍵裝的Node.js與uv（mcprt）放的資料夾，啟動時由主控台填上
EXTRA_PATHS = []


class Bad(ValueError):
    pass


class McpError(Exception):
    def __init__(self, msg, timeout=False, dead=False):
        super().__init__(msg)
        self.msg, self.timeout, self.dead = msg, timeout, dead


class _Expired(Exception):
    """Streamable HTTP 的工作階段被對方丟掉（404）：重新握手後同一個請求再送一次。"""


# ---------------------------------------------------------------- 設定

def _text(v, limit, what, required=False):
    if v is None or v == "":
        if required:
            raise Bad(f"{what}要填")
        return ""
    if not isinstance(v, str):
        raise Bad(f"{what}要是文字")
    if len(v) > limit or "\x00" in v:
        raise Bad(f"{what}太長或含有不允許的字元")
    return v


def _secret_map(raw, old, what, key_rx, max_n, reserved=()):
    """env 與 headers：值是 SECRET_MARK 就沿用舊值；舊的沒有這個鍵就要重填。"""
    if raw is None:
        return {}
    if not isinstance(raw, dict) or len(raw) > max_n:
        raise Bad(f"{what}要是「名稱: 值」的物件，最多{max_n}個")
    out = {}
    for k, v in raw.items():
        k = str(k)
        if not key_rx.fullmatch(k):
            raise Bad(f"{what}的名稱「{k[:40]}」不合格式")
        if k.lower() in reserved:
            raise Bad(f"{what}「{k}」由主控台自己帶，不能改")
        if v == SECRET_MARK:
            if k not in (old or {}):
                raise Bad(f"{what}「{k}」還沒有值，請填上")
            out[k] = old[k]
            continue
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            v = str(v)
        v = _text(v, 8000, f"{what}「{k}」")
        if "\r" in v or "\n" in v:
            raise Bad(f"{what}「{k}」不能換行")
        out[k] = v
    return out


def _bool(v):
    return v is True or v == "true"


def check_url(url):
    """回錯誤訊息或 None。http 只准本機與內網（看得出來的就在這裡擋，解析出來的位址連線前再檢查一次）。"""
    u = urllib.parse.urlsplit(url)
    if u.scheme not in ("http", "https") or not u.hostname:
        return "網址要是 https:// 開頭（本機與內網可以用 http://）"
    if u.username or u.password:
        return "網址不能帶帳號密碼，改寫在 headers 的 Authorization"
    if u.fragment:
        return "網址不能有 # 之後的部分"
    try:
        u.port
    except ValueError:
        return "網址的埠不對"
    for k, _ in urllib.parse.parse_qsl(u.query, keep_blank_values=True):
        if URL_SECRET_RX.search(k):
            return f"金鑰不要放在網址裡（{k}=…會留在各處的存取記錄），改寫在 headers，例如 Authorization: Bearer 你的令牌"
    if u.scheme == "http":
        try:
            a = ipaddress.ip_address(u.hostname)
        except ValueError:
            return None                   # 主機名稱連線前才解析：解析到外部位址就不連（HttpClient._conn）
        if isinstance(a, ipaddress.IPv6Address) and a.ipv4_mapped:
            a = a.ipv4_mapped
        if not (a.is_private or a.is_loopback) or a.is_link_local:
            return "連外的 MCP 服務要用 https；http（不加密）只限本機與內網"
    return None


def clean_server(name, raw, old=None):
    """一個服務的設定 → 乾淨的設定（含機密原文，存檔前由呼叫端加密）。old＝改之前的那筆，沿用機密用。"""
    name = str(name or "").strip()
    if not NAME_RX.fullmatch(name):
        raise Bad("服務名稱只能用中英文、數字、空白、底線、點與連字號，最多48字")
    if not isinstance(raw, dict):
        raise Bad(f"「{name}」的設定要是物件")
    old = old or {}
    typ = str(raw.get("type") or raw.get("transport") or "").lower().replace("_", "-")
    url = raw.get("url") or raw.get("serverUrl")
    if typ in ("stdio", "") and raw.get("command"):
        kind = "stdio"
    elif url or typ in ("http", "streamable-http", "sse"):
        kind = "sse" if typ == "sse" else "http"
    else:
        raise Bad(f"「{name}」要有 command（本機程式）或 url（網路服務）")
    out = {"name": name, "kind": kind, "disabled": _bool(raw.get("disabled")), "autoApprove": _bool(raw.get("autoApprove")),
           "shared": _bool(raw.get("shared"))}
    tmo = raw.get("timeout")
    if tmo not in (None, ""):
        try:
            tmo = int(tmo)
        except (TypeError, ValueError):
            raise Bad(f"「{name}」的 timeout 要是秒數") from None
        if not 5 <= tmo <= 600:
            raise Bad(f"「{name}」的 timeout 要在 5～600 秒之間")
        out["timeout"] = tmo
    if kind == "stdio":
        cmd = _text(raw.get("command"), 400, f"「{name}」的 command", required=True).strip()
        if "\n" in cmd or "\r" in cmd:
            raise Bad(f"「{name}」的 command 不能換行")
        args = raw.get("args") or []
        if not isinstance(args, list) or len(args) > 64:
            raise Bad(f"「{name}」的 args 要是清單，最多 64 個")
        out["command"] = cmd
        out["args"] = [_text(a if isinstance(a, str) else str(a), 2000, f"「{name}」的參數") for a in args]
        cwd = _text(raw.get("cwd"), 1000, f"「{name}」的 cwd").strip()
        if cwd and not os.path.isabs(os.path.expanduser(cwd)):
            raise Bad(f"「{name}」的 cwd 要是完整路徑")
        if cwd:
            out["cwd"] = cwd
        out["env"] = _secret_map(raw.get("env"), old.get("env"), f"「{name}」的環境變數", ENV_RX, 64)
        return out
    url = _text(url, 2000, f"「{name}」的 url", required=True).strip()
    err = check_url(url)
    if err:
        raise Bad(f"「{name}」：{err}")
    if kind == "http" and urllib.parse.urlsplit(url).path.rstrip("/").endswith("/sse") and typ not in ("http", "streamable-http"):
        kind = out["kind"] = "sse"
    out["url"] = url
    out["headers"] = _secret_map(raw.get("headers"), old.get("headers"), f"「{name}」的標頭", HEADER_RX, 32, RESERVED_HEADERS)
    ca = raw.get("ca")
    if ca == SECRET_MARK:
        ca = old.get("ca") or ""
    ca = _text(ca, 64 * 1024, f"「{name}」的 CA 憑證").strip()
    if ca:
        if "BEGIN CERTIFICATE" not in ca:
            raise Bad(f"「{name}」的 CA 憑證要是 PEM（-----BEGIN CERTIFICATE-----）")
        try:
            ssl.create_default_context().load_verify_locations(cadata=ca)
        except (ssl.SSLError, ValueError):
            raise Bad(f"「{name}」的 CA 憑證讀不出來") from None
        out["ca"] = ca
    return out


def parse_config(text):
    """貼上的設定 → {名稱: 原始設定}。收 {"mcpServers": {…}}、{"servers": {…}}（VS Code）或不包外層的物件。"""
    if isinstance(text, str):
        try:
            obj = json.loads(text or "{}")
        except ValueError as exc:
            raise Bad(f"不是合法的 JSON（第{getattr(exc, 'lineno', '?')}行附近）") from None
    else:
        obj = text
    if not isinstance(obj, dict):
        raise Bad("設定要是 JSON 物件")
    if isinstance(obj.get("mcpServers"), dict):
        servers = obj["mcpServers"]
    elif isinstance(obj.get("servers"), dict):
        servers = obj["servers"]
    else:
        servers = obj
    if any(not isinstance(v, dict) for v in servers.values()):
        raise Bad("每個服務的設定都要是物件，例：{\"mcpServers\": {\"名稱\": {\"command\": \"npx\", \"args\": […]}}}")
    if len(servers) > SERVERS_MAX:
        raise Bad(f"最多{SERVERS_MAX}個服務")
    return {str(k): v for k, v in servers.items()}


def public_config(cfg):
    """給畫面與匯出看的設定：機密值一律換成 SECRET_MARK。"""
    out = {}
    if cfg["kind"] == "stdio":
        out.update(command=cfg["command"], args=list(cfg.get("args") or []))
        if cfg.get("cwd"):
            out["cwd"] = cfg["cwd"]
        if cfg.get("env"):
            out["env"] = {k: SECRET_MARK for k in cfg["env"]}
    else:
        if cfg["kind"] == "sse":
            out["type"] = "sse"
        out["url"] = cfg["url"]
        if cfg.get("headers"):
            out["headers"] = {k: SECRET_MARK for k in cfg["headers"]}
        if cfg.get("ca"):
            out["ca"] = cfg["ca"]
    for k in ("disabled", "autoApprove", "shared"):
        if cfg.get(k):
            out[k] = True
    if cfg.get("timeout"):
        out["timeout"] = cfg["timeout"]
    return out


def export_config(cfgs):
    return json.dumps({"mcpServers": {c["name"]: public_config(c) for c in cfgs}}, ensure_ascii=False, indent=2)


def secret_values(cfg):
    return [v for v in list((cfg.get("env") or {}).values()) + list((cfg.get("headers") or {}).values()) if len(v) >= 6]


# ---------------------------------------------------------------- 給模型的工具

def _clean(s):
    """只留 [A-Za-z0-9_-]；整個名稱都是中文時換成原名的雜湊，不同的中文名稱才不會都變成同一個。"""
    c = re.sub(r"_+", "_", re.sub(r"[^A-Za-z0-9_-]", "_", str(s))).strip("_")
    return c or "s" + hashlib.sha1(str(s).encode()).hexdigest()[:6]


def tool_name(server, tool):
    """給模型的工具名：mcp__服務__工具，只留 [A-Za-z0-9_-]，最多 64 字（OpenAI 與 llama.cpp 的上限）。
    太長就截斷並補上原名的雜湊。"""
    name = f"mcp__{_clean(server)}__{_clean(tool)}"
    if len(name) > 64:
        name = name[:57] + "_" + hashlib.sha1(f"{server}/{tool}".encode()).hexdigest()[:6]
    return name


def tool_schema(name, server, tool):
    p = tool.get("inputSchema")
    p = dict(p) if isinstance(p, dict) else {}
    if p.get("type") != "object":
        p = {"type": "object", "properties": {}}
    if not isinstance(p.get("properties"), dict):
        p["properties"] = {}
    p.pop("$schema", None)
    desc = f"[MCP・{server}] {str(tool.get('description') or tool.get('title') or tool.get('name') or '')}"
    return {"type": "function", "function": {"name": name, "description": desc[:1024], "parameters": p}}


def convert_result(res):
    """tools/call 的結果 → {"text", "images"(data URL), "is_error"}。圖只收 PNG、JPEG、WebP，其他種類寫一句說明。"""
    texts, images = [], []
    for c in (res.get("content") if isinstance(res, dict) else None) or []:
        if not isinstance(c, dict):
            continue
        t = c.get("type")
        if t == "text":
            texts.append(str(c.get("text") or ""))
        elif t == "image":
            mime, data = str(c.get("mimeType") or ""), str(c.get("data") or "")
            try:
                size = len(base64.b64decode(data, validate=True))
            except (binascii.Error, ValueError):
                size = -1
            if mime in IMAGE_MIME and 0 < size <= IMAGE_MAX and len(images) < IMAGES_MAX:
                images.append(f"data:{mime};base64,{data}")
            else:
                texts.append("（工具回了一張圖，格式不支援或太大，沒有顯示）")
        elif t == "resource":
            r = c.get("resource") or {}
            texts.append(f"[{r.get('uri') or '資源'}]\n{r['text']}" if isinstance(r.get("text"), str)
                         else f"（工具回了一個檔案：{r.get('uri') or ''}）")
        elif t == "resource_link":
            texts.append(f"（資源連結：{c.get('name') or ''} {c.get('uri') or ''}）")
        elif t == "audio":
            texts.append("（工具回了一段聲音，這裡不播放）")
    if not texts and isinstance(res, dict) and res.get("structuredContent") is not None:
        texts.append(json.dumps(res["structuredContent"], ensure_ascii=False))
    text = "\n".join(texts)
    if len(text) > TEXT_MAX:
        text = text[:TEXT_MAX] + "\n……（內容太長，後面省略了）"
    return {"text": text, "images": images, "is_error": bool(isinstance(res, dict) and res.get("isError"))}


# ---------------------------------------------------------------- JSON-RPC

class _Rpc:
    """請求與回應的配對（stdio 與舊版 SSE 由背景執行緒收訊息；Streamable HTTP 在送出的那條連線上收）。"""

    def __init__(self, log, on_dead, on_change):
        self.log, self.on_dead, self.on_change = log, on_dead, on_change
        self._ids = itertools.count(1)
        self._pending = {}
        self._plock = threading.Lock()
        self.dead = None
        self.closing = False

    def _send(self, msg, timeout):
        raise NotImplementedError

    def request(self, method, params, timeout):
        if self.dead:
            raise McpError(self.dead, dead=True)
        rid = next(self._ids)
        slot = {"ev": threading.Event()}
        with self._plock:
            self._pending[rid] = slot
        try:
            self._send({"jsonrpc": "2.0", "id": rid, "method": method, **({} if params is None else {"params": params})}, timeout)
            if not slot["ev"].wait(timeout):
                self.notify("notifications/cancelled", {"requestId": rid, "reason": "timeout"})
                raise McpError(f"等了{int(timeout)}秒服務沒有回應", timeout=True)
        finally:
            with self._plock:
                self._pending.pop(rid, None)
        if "dead" in slot:
            raise McpError(slot["dead"], dead=True)
        msg = slot["msg"]
        if isinstance(msg.get("error"), dict):
            raise McpError(f"服務回錯誤：{str(msg['error'].get('message') or msg['error'].get('code'))[:300]}")
        return msg.get("result") if isinstance(msg.get("result"), dict) else {}

    def notify(self, method, params=None):
        try:
            self._send({"jsonrpc": "2.0", "method": method, **({} if params is None else {"params": params})}, 15)
        except (McpError, OSError, _Expired):
            pass

    def _deliver(self, msg):
        if isinstance(msg, list):
            for m in msg[:100]:
                self._deliver(m)
            return
        if not isinstance(msg, dict):
            return
        if "method" in msg:
            if "id" in msg:
                self._answer(msg)
            elif msg["method"] == "notifications/tools/list_changed":
                self.on_change()
            elif msg["method"] == "notifications/message":
                p = msg.get("params") or {}
                self.log(f"[{p.get('level') or 'info'}] {json.dumps(p.get('data'), ensure_ascii=False)[:400]}")
            return
        with self._plock:
            slot = self._pending.get(msg.get("id"))
        if slot is not None:
            slot["msg"] = msg
            slot["ev"].set()

    def _answer(self, req):
        """服務反過來問主控台：只回 ping；其他（取樣、要使用者填資料）主控台不提供，照規格回「沒有這個方法」。"""
        m = req.get("method")
        if m == "ping":
            reply = {"jsonrpc": "2.0", "id": req["id"], "result": {}}
        elif m == "roots/list":
            reply = {"jsonrpc": "2.0", "id": req["id"], "result": {"roots": []}}
        else:
            reply = {"jsonrpc": "2.0", "id": req["id"], "error": {"code": -32601, "message": f"xConsole does not support {m}"}}
        try:
            self._send(reply, 15)
        except (McpError, OSError, _Expired):
            pass

    def _fail_all(self, reason):
        if self.dead:
            return
        self.dead = reason
        with self._plock:
            slots = list(self._pending.values())
        for s in slots:
            s["dead"] = reason
            s["ev"].set()
        if not self.closing:
            self.on_dead(reason)

    def close(self):
        self.closing = True
        self._fail_all("已關閉")


def _which(cmd, path):
    """找指令：照服務的 PATH 找，再找幾個常見的安裝位置（systemd 服務帳號的 PATH 常常沒有 ~/.local/bin 與 Homebrew）。"""
    if os.path.isabs(cmd):
        return cmd if os.path.isfile(cmd) else None
    home = os.path.expanduser("~")
    extra = [os.path.join(home, ".local", "bin"), os.path.join(home, ".cargo", "bin"), "/usr/local/bin", "/opt/homebrew/bin"]
    if os.name == "nt":
        extra += [os.path.join(os.environ.get("APPDATA") or "", "npm"), os.path.join(os.environ.get("ProgramFiles") or "", "nodejs"),
                  os.path.join(os.environ.get("LOCALAPPDATA") or "", "Programs", "Python")]
    return shutil.which(cmd, path=os.pathsep.join([path or ""] + EXTRA_PATHS + extra))


def child_env(cfg):
    env = {k: os.environ[k] for k in SAFE_ENV if k in os.environ}
    env.update(cfg.get("env") or {})
    return env


class StdioClient(_Rpc):
    def __init__(self, cfg, log, on_dead, on_change):
        super().__init__(log, on_dead, on_change)
        self.cfg = cfg
        self.proc = None
        self.last_err = None
        self._err_t = None
        self._wlock = threading.Lock()

    def open(self):
        env = child_env(self.cfg)
        exe = _which(self.cfg["command"], env.get("PATH"))
        if not exe:
            rt = RUNTIMES.get(os.path.basename(self.cfg["command"]).lower().removesuffix(".exe").removesuffix(".cmd"))
            hint = (f"：主控台這台還沒有{rt[0]}，到「設定 › MCP服務」按「一鍵安裝{rt[0]}」" if rt and rt[0] in ("Node.js", "uv")
                    else f"：請先在主控台這台安裝{rt[0]}（{rt[1]}）" if rt else "：請確認主控台這台裝了這個程式，或改寫完整路徑")
            raise McpError(f"找不到{self.cfg['command']}{hint}")
        # npx 要找得到 node、uvx 要找得到 python：把找到的那個資料夾放進子行程的 PATH 最前面
        env["PATH"] = os.pathsep.join(x for x in (os.path.dirname(exe), env.get("PATH")) if x)
        cwd = os.path.expanduser(self.cfg.get("cwd") or "") or None
        if cwd and not os.path.isdir(cwd):
            raise McpError(f"工作資料夾 {cwd} 不存在")
        kw = {}
        if os.name == "nt":
            kw["creationflags"] = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
        else:
            kw["start_new_session"] = True       # 自己一個行程群組：停止時連同它開的子行程一起收掉
        try:
            self.proc = subprocess.Popen([exe, *self.cfg.get("args", [])], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                         stderr=subprocess.PIPE, cwd=cwd, env=env, **kw)
        except OSError as exc:
            raise McpError(f"啟動不了{self.cfg['command']}：{exc.strerror or type(exc).__name__}") from None
        self.log(f"已啟動行程 {self.proc.pid}：{os.path.basename(exe)} {' '.join(self.cfg.get('args', []))[:300]}")
        threading.Thread(target=self._read, daemon=True, name="mcp-stdout").start()
        self.last_err = None
        self._err_t = threading.Thread(target=self._read_err, daemon=True, name="mcp-stderr")
        self._err_t.start()

    def _send(self, msg, timeout):
        data = (json.dumps(msg, ensure_ascii=False) + "\n").encode()
        with self._wlock:
            if self.dead:
                raise McpError(self.dead, dead=True)
            try:
                self.proc.stdin.write(data)
                self.proc.stdin.flush()
            except (OSError, ValueError):
                raise McpError("服務的行程已經結束", dead=True) from None

    def _read(self):
        out = self.proc.stdout
        while True:
            try:
                line = out.readline(LINE_MAX)
            except (OSError, ValueError):
                line = b""
            if not line:
                break
            if len(line) >= LINE_MAX and not line.endswith(b"\n"):
                self.log("服務送來的訊息超過16 MB，已中斷連線")
                self.kill()
                break
            s = line.decode("utf-8", "replace").strip()
            if not s:
                continue
            try:
                msg = json.loads(s)
            except ValueError:
                self.log(f"(stdout) {s[:400]}")        # 有的服務把啟動訊息印在 stdout，違反規格但不致命
                continue
            self._deliver(msg)
        code = self.proc.poll()
        if code is None:
            try:
                code = self.proc.wait(3)
            except subprocess.TimeoutExpired:
                code = None
        if self._err_t:
            self._err_t.join(1)
        # 行程自己印的最後一行錯誤通常就是原因（例：路徑不是Git版本庫），一起帶出去，不要只講結束碼
        why = f"：{self.last_err}" if self.last_err else ""
        self._fail_all((f"服務的行程結束了（結束碼{code}）" if code is not None else "服務關掉了輸出") + why)

    def _read_err(self):
        for line in iter(lambda: self.proc.stderr.readline(64 * 1024), b""):
            s = line.decode("utf-8", "replace").rstrip()
            if s:
                self.log(s[:500])
                if re.search(r"error|exception|not found|找不到|錯誤", s, re.I):
                    self.last_err = s[:300]

    def kill(self):
        p = self.proc
        if not p or p.poll() is not None:
            return
        try:
            if os.name == "nt":
                subprocess.run(["taskkill", "/T", "/F", "/PID", str(p.pid)], capture_output=True, timeout=10,
                               creationflags=subprocess.CREATE_NO_WINDOW)
            else:
                os.killpg(p.pid, signal.SIGKILL)
        except (OSError, subprocess.SubprocessError):
            p.kill()

    def close(self):
        """照規格先關 stdin 讓它自己結束，等不到再送終止、最後強制結束整個行程群組。"""
        super().close()
        p = self.proc
        if not p:
            return
        try:
            p.stdin.close()
        except OSError:
            pass
        try:
            p.wait(2)
            return
        except subprocess.TimeoutExpired:
            pass
        try:
            if os.name == "nt":
                p.terminate()
            else:
                os.killpg(p.pid, signal.SIGTERM)
            p.wait(3)
        except (OSError, subprocess.TimeoutExpired):
            self.kill()


def _private_ok(ip):
    a = ipaddress.ip_address(ip)
    if isinstance(a, ipaddress.IPv6Address) and a.ipv4_mapped:
        a = a.ipv4_mapped
    return (a.is_private or a.is_loopback) and not a.is_link_local


def _reachable(ip):
    a = ipaddress.ip_address(ip)
    if isinstance(a, ipaddress.IPv6Address) and a.ipv4_mapped:
        a = a.ipv4_mapped
    return not (a.is_link_local or a.is_multicast or a.is_unspecified or a.is_reserved)


class _Pinned(http.client.HTTPConnection):
    """連到檢查過的位址（不再解析一次）；https 照原本的主機名稱驗憑證。"""

    def __init__(self, host, ip, port, timeout, ctx):
        super().__init__(host, port, timeout=timeout)
        self._ip, self._ctx = ip, ctx

    def connect(self):
        sock = socket.create_connection((self._ip, self.port), self.timeout)
        self.sock = self._ctx.wrap_socket(sock, server_hostname=self.host) if self._ctx else sock


def _sse_events(resp):
    """讀 text/event-stream：一次吐一個 (事件名稱, 資料)。"""
    event, data = "", []
    while True:
        try:
            raw = resp.readline(LINE_MAX)
        except (OSError, http.client.HTTPException, ValueError):
            return
        if not raw:
            return
        line = raw.decode("utf-8", "replace").rstrip("\r\n")
        if not line:
            if data:
                yield event or "message", "\n".join(data)
            event, data = "", []
        elif line.startswith(":"):
            continue
        else:
            field, _, val = line.partition(":")
            val = val[1:] if val.startswith(" ") else val
            if field == "event":
                event = val
            elif field == "data":
                data.append(val)


class HttpClient(_Rpc):
    """Streamable HTTP，對方不認得就退回舊版 HTTP+SSE（GET 收事件、POST 送到 endpoint 事件給的位址）。"""

    def __init__(self, cfg, log, on_dead, on_change):
        super().__init__(log, on_dead, on_change)
        self.cfg = cfg
        self.mode = "sse" if cfg["kind"] == "sse" else "http"
        self.session = None
        self.version = None
        self.endpoint = None
        self._stream = None
        self.reinit = None              # Hub 給的：工作階段過期時重新握手

    def _ctx(self):
        ctx = ssl.create_default_context()
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        if self.cfg.get("ca"):
            ctx.load_verify_locations(cadata=self.cfg["ca"])         # 加上對方的 CA，不是關掉驗證
        return ctx

    def _conn(self, url, timeout):
        u = urllib.parse.urlsplit(url)
        port = u.port or (443 if u.scheme == "https" else 80)
        blocked = HOST_GUARD and HOST_GUARD(u.hostname)
        if blocked:
            raise McpError(blocked)
        try:
            ips = sorted({i[4][0] for i in socket.getaddrinfo(u.hostname, port, proto=socket.IPPROTO_TCP)})
        except (OSError, UnicodeError):
            raise McpError(f"解析不到 {u.hostname}") from None
        if not ips or not all(_reachable(i) for i in ips):
            raise McpError(f"{u.hostname} 指向連結本機或保留位址，不連")
        if u.scheme == "http" and not all(_private_ok(i) for i in ips):
            raise McpError(f"{u.hostname} 解析到外部位址：http（不加密）只限本機與內網，請改用 https")
        conn = _Pinned(u.hostname, ips[0], port, timeout, self._ctx() if u.scheme == "https" else None)
        return conn, (u.path or "/") + (f"?{u.query}" if u.query else "")

    def _headers(self, accept):
        h = {"User-Agent": "xConsole-MCP", "Accept": accept, **self.cfg.get("headers", {})}
        if self.session:
            h["Mcp-Session-Id"] = self.session
        if self.version:
            h["MCP-Protocol-Version"] = self.version
        return h

    def _open(self, method, url, body, accept, timeout):
        conn, path = self._conn(url, timeout)
        hdr = self._headers(accept)
        if body is not None:
            hdr["Content-Type"] = "application/json"
        try:
            conn.request(method, path, body=body, headers=hdr)
            r = conn.getresponse()
        except ssl.SSLCertVerificationError as exc:
            conn.close()
            raise McpError(f"{urllib.parse.urlsplit(url).hostname} 的憑證驗證不過（{exc.verify_message or exc.reason}）。"
                           "自建CA的服務請在設定裡貼上對方的CA憑證") from None
        except (OSError, http.client.HTTPException) as exc:
            conn.close()
            raise McpError(f"連不到 {urllib.parse.urlsplit(url).hostname}：{type(exc).__name__}") from None
        if 300 <= r.status < 400:
            conn.close()
            raise McpError(f"服務回轉址（{r.status}）：為了不把標頭帶到別的位址，不跟轉址；請直接填最後的網址")
        if r.status in (401, 403):
            conn.close()
            raise McpError(f"服務拒絕連線（{r.status}）：檢查 headers 裡的令牌")
        return conn, r

    def _send(self, msg, timeout):
        body = json.dumps(msg, ensure_ascii=False).encode()
        if self.mode == "sse":
            conn, r = self._open("POST", self.endpoint, body, "application/json", timeout)
            try:
                r.read(64 * 1024)
                if r.status >= 400:
                    raise McpError(f"服務回{r.status}")
            finally:
                conn.close()
            return
        conn, r = self._open("POST", self.cfg["url"], body, "application/json, text/event-stream", timeout)
        try:
            if r.status == 404 and self.session and msg.get("method") != "initialize":
                raise _Expired()
            if r.status >= 400:
                raise McpError(f"服務回{r.status}", dead=r.status in (400, 404, 405) and msg.get("method") == "initialize")
            sid = r.getheader("Mcp-Session-Id")
            if sid and msg.get("method") == "initialize":
                self.session = sid.strip()[:200]
            if r.status == 202 or "id" not in msg or "method" not in msg:
                r.read(64 * 1024)
                return
            ctype = (r.getheader("Content-Type") or "").split(";")[0].strip().lower()
            if ctype == "text/event-stream":
                for _, data in _sse_events(r):
                    try:
                        m = json.loads(data)
                    except ValueError:
                        continue
                    self._deliver(m)
                    if isinstance(m, dict) and m.get("id") == msg["id"] and "method" not in m:
                        return
                raise McpError("服務在回應之前就關掉了連線")
            raw = r.read(LINE_MAX)
            try:
                self._deliver(json.loads(raw or b"null"))
            except ValueError:
                raise McpError("服務的回應不是 JSON") from None
        finally:
            conn.close()

    def request(self, method, params, timeout):
        try:
            return super().request(method, params, timeout)
        except _Expired:
            if not self.reinit:
                raise McpError("服務的工作階段過期了") from None
            self.log("工作階段過期，重新握手")
            self.session = None
            self.reinit()
            return super().request(method, params, timeout)

    def open(self):
        if self.mode == "sse":
            self._open_sse(self.cfg["url"])

    def fallback_sse(self):
        """Streamable HTTP 的 initialize 回 400／404／405：照規格改用舊版 SSE 連同一個網址。"""
        self.log("服務不是 Streamable HTTP，改用舊版 SSE")
        self.mode, self.dead = "sse", None
        self._open_sse(self.cfg["url"])

    def _open_sse(self, url):
        conn, r = self._open("GET", url, None, "text/event-stream", CONNECT_TIMEOUT)
        if r.status >= 400 or not (r.getheader("Content-Type") or "").startswith("text/event-stream"):
            conn.close()
            raise McpError(f"服務回{r.status}，不是 MCP 的 SSE 端點")
        got = threading.Event()
        base = urllib.parse.urlsplit(url)

        def pump():
            try:
                for ev, data in _sse_events(r):
                    if ev == "endpoint" and not got.is_set():
                        ep = urllib.parse.urljoin(url, data.strip())
                        e = urllib.parse.urlsplit(ep)
                        # endpoint 只准同一台：不然對方一句話就能讓主控台把令牌送到別的主機
                        if (e.scheme, e.hostname, e.port) != (base.scheme, base.hostname, base.port):
                            self.log(f"服務給的訊息位址不在同一台（{e.hostname}），已拒絕")
                            break
                        self.endpoint = ep
                        got.set()
                    elif ev == "message":
                        try:
                            self._deliver(json.loads(data))
                        except ValueError:
                            continue
            finally:
                conn.close()
                got.set()
                self._fail_all("服務關掉了 SSE 連線")

        # 事件串流本來就會長時間沒有資料：不設讀取逾時。HTTP/1.0 的回應會把連線交給回應物件，socket 要從那裡拿
        sock = conn.sock or getattr(getattr(r.fp, "raw", None), "_sock", None)
        if sock is not None:
            sock.settimeout(None)
        self._stream = sock
        threading.Thread(target=pump, daemon=True, name="mcp-sse").start()
        if not got.wait(30) or not self.endpoint:
            raise McpError("服務沒有給訊息位址（endpoint 事件）")

    def close(self):
        super().close()
        if self._stream is not None:
            try:
                self._stream.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        if self.mode == "http" and self.session:
            try:
                conn, r = self._open("DELETE", self.cfg["url"], None, "application/json", 10)
                conn.close()
            except McpError:
                pass


# ---------------------------------------------------------------- 每個服務的狀態與行程

def _conn_key(cfg):
    return {k: v for k, v in cfg.items() if k not in ("autoApprove", "shared", "timeout")}


class _Server:
    def __init__(self, sid, cfg):
        self.sid, self.cfg = sid, cfg
        self.state = "disabled" if cfg.get("disabled") else "starting"
        self.error, self.info, self.instructions = "", "", ""
        self.tools = []
        self.log = deque(maxlen=LOG_KEEP)
        self.client = None
        self.gen = 0
        self.crashes = deque()
        self.ready = threading.Event()
        self.lock = threading.Lock()


class Hub:
    """主控台上所有 MCP 服務。configure() 交給它整份設定，它負責連線、斷線重連與呼叫。"""

    def __init__(self, clock=time.time):
        self._servers = {}
        self._lock = threading.Lock()
        self.clock = clock

    # ---- 設定
    def configure(self, entries):
        """entries：[(id, 設定)]。設定沒變的服務不重連；改了的重連；拿掉的關掉。"""
        want = dict(entries)
        with self._lock:
            gone = [s for k, s in self._servers.items() if k not in want]
            for s in gone:
                del self._servers[s.sid]
            todo = []
            for sid, cfg in want.items():
                s = self._servers.get(sid)
                if s is not None and _conn_key(s.cfg) == _conn_key(cfg):
                    with s.lock:
                        s.cfg = cfg                 # 只改了詢問、開放、逾時：不必重連
                    continue
                if s is not None:
                    gone.append(s)
                s = _Server(sid, cfg)
                self._servers[sid] = s
                todo.append(s)
        for s in gone:
            self._shutdown(s)
        for s in todo:
            if not s.cfg.get("disabled"):
                self._spawn(s)

    def restart(self, sid):
        s = self._servers.get(sid)
        if not s:
            return False
        self._shutdown(s)
        with s.lock:
            s.crashes.clear()
            s.state = "disabled" if s.cfg.get("disabled") else "starting"
        if not s.cfg.get("disabled"):
            self._spawn(s)
        return True

    def stop_all(self):
        with self._lock:
            servers = list(self._servers.values())
        for s in servers:
            self._shutdown(s)

    # ---- 連線
    def _log(self, s, line):
        for v in secret_values(s.cfg):
            line = line.replace(v, "[已遮罩]")
        s.log.append(f"{time.strftime('%m/%d %H:%M:%S')} {line}")

    def _spawn(self, s, wait=False):
        with s.lock:
            s.gen += 1
            gen = s.gen
            s.state, s.error = "starting", ""
            s.ready.clear()
        t = threading.Thread(target=self._connect, args=(s, gen), daemon=True, name=f"mcp-{s.sid}")
        t.start()
        if wait:
            s.ready.wait(CONNECT_TIMEOUT + 10)

    def _connect(self, s, gen):
        cfg = s.cfg

        def log(line):
            self._log(s, line)

        def dead(reason):
            self._died(s, gen, reason)

        def changed():
            threading.Thread(target=self._relist, args=(s, gen), daemon=True).start()
        cli = (StdioClient if cfg["kind"] == "stdio" else HttpClient)(cfg, log, dead, changed)
        try:
            cli.open()
            init = self._handshake(cli)
            tools = self._list(cli) if (init.get("capabilities") or {}).get("tools") is not None else []
        except McpError as exc:
            cli.close()
            with s.lock:
                if s.gen == gen:
                    s.state, s.error, s.tools = "error", exc.msg, []
                    s.ready.set()
            log(f"連線失敗：{exc.msg}")
            return
        with s.lock:
            if s.gen != gen:
                stale = True
            else:
                stale = False
                info = init.get("serverInfo") or {}
                s.client, s.tools, s.state, s.error = cli, tools, "ready", ""
                s.info = " ".join(str(info.get(k) or "") for k in ("name", "version")).strip()[:120]
                s.instructions = str(init.get("instructions") or "")[:2000]
                s.ready.set()
        if stale:
            cli.close()
            return
        log(f"已連線，{len(tools)}個工具（協定 {init.get('protocolVersion') or '?'}）")

    def _handshake(self, cli):
        params = {"protocolVersion": PROTOCOL, "capabilities": {}, "clientInfo": CLIENT}
        try:
            init = cli.request("initialize", params, CONNECT_TIMEOUT)
        except McpError as exc:
            if not (isinstance(cli, HttpClient) and cli.mode == "http" and exc.dead):
                raise
            cli.fallback_sse()
            init = cli.request("initialize", params, CONNECT_TIMEOUT)
        if isinstance(cli, HttpClient):
            cli.version = str(init.get("protocolVersion") or PROTOCOL)[:40]
            cli.reinit = lambda: self._handshake(cli)
        cli.notify("notifications/initialized")
        return init

    def _list(self, cli):
        tools, cursor = [], None
        for _ in range(20):
            r = cli.request("tools/list", {"cursor": cursor} if cursor else {}, CONNECT_TIMEOUT)
            for t in r.get("tools") or []:
                if isinstance(t, dict) and isinstance(t.get("name"), str) and t["name"]:
                    tools.append({"name": t["name"][:128], "title": str(t.get("title") or "")[:200],
                                  "description": str(t.get("description") or "")[:4000],
                                  "inputSchema": t.get("inputSchema") if isinstance(t.get("inputSchema"), dict) else {}})
            cursor = r.get("nextCursor")
            if not cursor or len(tools) >= TOOLS_MAX:
                break
        return tools[:TOOLS_MAX]

    def _relist(self, s, gen):
        cli = s.client
        if not cli or s.gen != gen:
            return
        try:
            tools = self._list(cli)
        except McpError:
            return
        with s.lock:
            if s.gen == gen:
                s.tools = tools
        self._log(s, f"工具清單更新了，現在{len(tools)}個")

    def _died(self, s, gen, reason):
        """行程掛掉或連線斷了：記下來，5分鐘內沒有掛太多次就過一下自動重連。"""
        now = self.clock()
        with s.lock:
            if s.gen != gen:
                return
            s.client = None
            s.crashes.append(now)
            while s.crashes and now - s.crashes[0] > CRASH_WINDOW:
                s.crashes.popleft()
            again = len(s.crashes) < CRASH_MAX and not s.cfg.get("disabled")
            s.state = "error"
            s.error = reason + ("，正在重新連線" if again else f"；{CRASH_WINDOW // 60}分鐘內斷了{len(s.crashes)}次，不再自動重連，請看服務日誌")
            s.ready.set()
        self._log(s, reason)
        if again:
            def later():
                time.sleep(min(15, 2 ** len(s.crashes) / 2))
                if s.gen == gen and s.state == "error":
                    self._spawn(s)
            threading.Thread(target=later, daemon=True).start()

    def _shutdown(self, s):
        with s.lock:
            s.gen += 1
            cli, s.client = s.client, None
            s.state = "disabled" if s.cfg.get("disabled") else "error"
            s.tools = []
            s.ready.set()
        if cli:
            cli.close()
            self._log(s, "已停止")

    # ---- 查詢與呼叫
    def get(self, sid):
        return self._servers.get(sid)

    def select(self, pred):
        """設定符合條件的服務id（權限由呼叫端決定條件）。"""
        with self._lock:
            return {s.sid for s in self._servers.values() if pred(s.cfg)}

    def status(self, sids=None, logs=False):
        with self._lock:
            servers = [s for s in self._servers.values() if sids is None or s.sid in sids]
        out = []
        for s in sorted(servers, key=lambda x: x.cfg["name"].lower()):
            with s.lock:
                row = {"id": s.sid, "name": s.cfg["name"], "kind": s.cfg["kind"], "state": s.state, "error": s.error,
                       "info": s.info, "autoApprove": bool(s.cfg.get("autoApprove")), "shared": bool(s.cfg.get("shared")),
                       "disabled": bool(s.cfg.get("disabled")),
                       "tools": [{"name": t["name"], "model_name": tool_name(s.cfg["name"], t["name"]), "title": t["title"],
                                  "description": t["description"][:300]} for t in (s.tools if s.state == "ready" else [])]}
                if logs:
                    row["log"] = list(s.log)
            out.append(row)
        return out

    def index(self, sids, auto_only=False):
        """這些服務現在能用的工具 → (OpenAI tools 清單, {給模型的名稱: {sid, server, tool, auto}})。"""
        tools, idx = [], {}
        with self._lock:
            servers = sorted((s for s in self._servers.values() if s.sid in sids), key=lambda x: x.cfg["name"].lower())
        for s in servers:
            with s.lock:
                if s.state != "ready" or (auto_only and not s.cfg.get("autoApprove")):
                    continue
                ts = list(s.tools)
                name, auto = s.cfg["name"], bool(s.cfg.get("autoApprove"))
            for t in ts:
                n = tool_name(name, t["name"])
                if n in idx:
                    n = n[:57] + "_" + hashlib.sha1(f"{s.sid}/{t['name']}".encode()).hexdigest()[:6]
                idx[n] = {"sid": s.sid, "server": name, "tool": t["name"], "auto": auto}
                tools.append(tool_schema(n, name, t))
        return tools, idx

    def call(self, sid, tool, args, timeout=None):
        """呼叫一個工具。回 convert_result 的結果；連不上、逾時、服務出錯丟 McpError。
        行程掛掉之後的第一次呼叫會先重連（5分鐘內斷太多次就不重連，免得一直重啟一支壞掉的程式）。"""
        s = self._servers.get(sid)
        if not s or s.cfg.get("disabled"):
            raise McpError("這個MCP服務已停用或已刪除")
        cli = self._ready(s)
        try:
            res = cli.request("tools/call", {"name": tool, "arguments": args if isinstance(args, dict) else {}},
                              timeout or s.cfg.get("timeout") or CALL_TIMEOUT)
        except McpError as exc:
            self._log(s, f"呼叫{tool}失敗：{exc.msg}")
            raise
        return convert_result(res)

    def _ready(self, s):
        with s.lock:
            state, cli = s.state, s.client
            over = len(s.crashes) >= CRASH_MAX and self.clock() - s.crashes[-1] <= CRASH_WINDOW
        if state == "ready" and cli and not cli.dead:
            return cli
        if state == "error" and not over:
            self._spawn(s)
        if state in ("starting", "error"):
            s.ready.wait(CONNECT_TIMEOUT + 10)
        with s.lock:
            if s.state == "ready" and s.client:
                return s.client
            raise McpError(f"「{s.cfg['name']}」{STATE_NAMES.get(s.state, s.state)}：{s.error or '還沒連上'}")


def runtimes():
    """主控台這台有沒有常用的 MCP 執行環境（範本會用到 npx、uvx、docker）。"""
    return {k: bool(_which(k, os.environ.get("PATH"))) for k in ("node", "npx", "uvx", "docker")} | {
        "python": bool(_which("python3", os.environ.get("PATH")) or _which("python", os.environ.get("PATH")))}


def templates(desktop):
    """常用服務的設定範本：都是開發者官方文件裡的寫法，來源都不是中國廠商。"""
    home = os.path.expanduser("~")
    docs = os.path.join(home, "Documents")
    folder = docs if os.path.isdir(docs) else home
    pw = ["-y", "@playwright/mcp@latest"] + ([] if desktop else ["--headless"])
    return [
        {"key": "files", "name": "檔案系統", "need": "npx", "by": "Anthropic（MCP 官方範例）",
         "note": "讓模型在指定的資料夾裡讀寫、搜尋、移動檔案；最後一個參數改成要開放的資料夾，可以寫好幾個",
         "link": "https://github.com/modelcontextprotocol/servers/tree/main/src/filesystem",
         "cfg": {"command": "npx", "args": ["-y", "@modelcontextprotocol/server-filesystem", folder]}},
        {"key": "browser", "name": "瀏覽器（Playwright）", "need": "npx", "by": "Microsoft",
         "note": "讓模型開網頁、點擊、填表、截圖；" + ("會開一個獨立的瀏覽器視窗" if desktop else "主控台沒有桌面，以無視窗模式執行")
                 + "。它連得到主控台這台連得到的內網，建議維持呼叫前詢問",
         "link": "https://github.com/microsoft/playwright-mcp", "cfg": {"command": "npx", "args": pw}},
        {"key": "git", "name": "Git 版本庫", "need": "uvx", "by": "Anthropic（MCP 官方範例）",
         "note": "讓模型查看版本紀錄、差異、建立提交；把 --repository 後面改成版本庫的資料夾",
         "link": "https://github.com/modelcontextprotocol/servers/tree/main/src/git",
         "cfg": {"command": "uvx", "args": ["mcp-server-git", "--repository", folder]}},
        {"key": "blender", "name": "Blender", "need": "uvx", "by": "社群（ahujasid/blender-mcp）",
         "note": "讓模型在 Blender 裡建模、改材質、擺場景；還要在 Blender 裡裝 blender-mcp 外掛並按「Connect to MCP server」",
         "link": "https://github.com/ahujasid/blender-mcp", "cfg": {"command": "uvx", "args": ["blender-mcp"]}},
        {"key": "remote", "name": "網路上的 MCP 服務", "need": "", "by": "",
         "note": "服務商給的 MCP 網址（Streamable HTTP；結尾是 /sse 的舊版也可以）；需要令牌的寫在 headers 的 Authorization",
         "link": "", "cfg": {"url": "https://mcp.example.com/mcp", "headers": {"Authorization": "Bearer 你的令牌"}}},
    ]


def platform_name():
    return {"win32": "Windows", "darwin": "macOS"}.get(sys.platform, "Linux")
