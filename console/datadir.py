"""主控台的資料（對話、知識庫、記錄、附件、內部鏡像）放在哪：預設在系統碟的狀態資料夾，可以搬到別的磁碟。

加密金鑰、憑證、機器名單與權杖一律留在原本的狀態資料夾，不跟著搬：資料那顆碟被拿走，也解不開裡面的對話。
搬法：主控台照常服務時先在背景複製檔案並逐檔核對；最後切換時重新啟動，趁資料庫還沒打開，把資料庫完整複製、
檢查過，才把「資料在哪」指到新位置。中間任何一步沒成功，都還是用舊位置。舊的那一份由管理者按了才刪。
"""
import hashlib
import json
import os
import secrets
import shutil
import sqlite3
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

DBS = ("xconsole.db", "issues.db")
DIRS = ("skills", "issue-files", "mirror", "backups", "comfy", "sdremote")
POINTER, MOVE, MARK = "data-dir.json", "data-move.json", ".xconsole-data"
PART = ".xc-part"
SPARE = 2 << 30
ACTIVE = ("copying",)
FILES = threading.Lock()
SYSTEM = ("/bin", "/sbin", "/usr", "/etc", "/dev", "/proc", "/sys", "/boot", "/run", "/lib", "/System", "/Library", "/Applications", "/private/etc")


class Stop(Exception):
    pass


def patient(do, *args):
    """Windows：檔案正被開著時換不掉、正在換時也開不了。自己的執行緒排隊；被別的程式（例如防毒）占著就等一下再試。"""
    for left in range(19, -1, -1):
        try:
            with FILES:
                return do(*args)
        except PermissionError:
            if os.name != "nt" or not left:
                raise
            time.sleep(0.05)
    return None


def read_json(path):
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def _load(path):
    try:
        d = patient(read_json, path)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(path, obj):
    tmp = path + ".tmp"
    with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as fh:
        json.dump(obj, fh, ensure_ascii=False)
        fh.flush()
        os.fsync(fh.fileno())
    patient(os.replace, tmp, path)


def _under(path, base):
    p, b = (os.path.normcase(os.path.realpath(x)) for x in (path, base))
    return p == b or p.startswith(b.rstrip(os.sep) + os.sep)


def _up(path):
    """往上找第一個真的存在的資料夾；整顆碟都不在回None。"""
    while not os.path.isdir(path):
        up = os.path.dirname(path)
        if up == path:
            return None
        path = up
    return path


def _walk(root):
    """root底下的檔案：(相對位置, 大小, 修改時間)。符號連結不跟、也不搬。"""
    for dp, _, fns in os.walk(root):
        for n in fns:
            p = os.path.join(dp, n)
            if n.endswith(PART) or os.path.islink(p):
                continue
            try:
                st = os.stat(p)
            except FileNotFoundError:
                continue
            yield os.path.relpath(p, root), st.st_size, st.st_mtime


def _copy(src, dst, tick):
    """複製一個檔，寫完從新位置讀回來核對，一樣才換成正式檔名。"""
    os.makedirs(os.path.dirname(dst), mode=0o700, exist_ok=True)
    h, back = hashlib.sha256(), hashlib.sha256()
    with open(src, "rb") as a, open(os.open(dst + PART, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_BINARY", 0), 0o600), "wb") as b:
        for chunk in iter(lambda: a.read(1 << 20), b""):
            h.update(chunk)
            b.write(chunk)
            tick(len(chunk))
        b.flush()
        os.fsync(b.fileno())
    with open(dst + PART, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            back.update(chunk)
    if h.digest() != back.digest():
        os.remove(dst + PART)
        raise OSError(f"「{os.path.basename(src)}」寫過去之後讀回來不一樣，這顆硬碟可能有問題")
    shutil.copystat(src, dst + PART)
    patient(os.replace, dst + PART, dst)


def _sync(src, dst, tick, final=False):
    """把src的檔補到dst；一樣的跳過。final時dst多出來的拿掉。"""
    seen = set()
    for rel, size, mtime in _walk(src):
        seen.add(rel)
        to = os.path.join(dst, rel)
        try:
            st = os.stat(to)
            if st.st_size == size and abs(st.st_mtime - mtime) <= 2:
                tick(size)
                continue
        except FileNotFoundError:
            pass
        try:
            _copy(os.path.join(src, rel), to, tick)
        except FileNotFoundError:
            seen.discard(rel)
    if final:
        for rel, _, _ in list(_walk(dst)):
            if rel not in seen:
                os.remove(os.path.join(dst, rel))


def _counts(db):
    names = [r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
    return {n: db.execute('SELECT COUNT(*) FROM "{}"'.format(n.replace('"', '""'))).fetchone()[0] for n in names}


def _copy_db(src, dst):
    """完整複製一個資料庫（連同還沒併回主檔的部分），檢查結構與每張表的筆數都對才換上。"""
    part = dst + PART
    for x in (part, part + "-wal", part + "-shm"):
        if os.path.exists(x):
            os.remove(x)
    a = sqlite3.connect(src)
    b = sqlite3.connect(part)
    try:
        a.backup(b)
        b.execute("PRAGMA journal_mode=DELETE")
        if b.execute("PRAGMA integrity_check").fetchone()[0] != "ok" or _counts(a) != _counts(b):
            raise OSError(f"資料庫{os.path.basename(src)}複製過去之後檢查沒過")
    finally:
        a.close()
        b.close()
    try:
        os.chmod(part, 0o600)
    except OSError:
        pass                                        # exFAT這類格式沒有權限可設
    if os.path.exists(part + "-wal") and os.path.getsize(part + "-wal"):
        raise OSError(f"資料庫{os.path.basename(src)}還有沒寫完的部分")
    for x in (part + "-wal", part + "-shm", dst + "-wal", dst + "-shm"):
        if os.path.exists(x):
            os.remove(x)
    patient(os.replace, part, dst)


# ---------------------------------------------------------------- 啟動時

def begin(state):
    """主控台開資料庫之前先呼叫。回 (資料夾, 沒接上時的說明或None)。"""
    mv = _load(os.path.join(state, MOVE))
    if mv.get("phase") == "switch":
        _switch(state, mv)
    ptr = _load(os.path.join(state, POINTER))
    path = ptr.get("path")
    if not path:
        return state, None
    try:
        with open(os.path.join(path, MARK), encoding="utf-8") as fh:
            ok = fh.read().strip() == ptr.get("id")
    except OSError:
        ok = False
    return path, None if ok else f"放資料的硬碟沒有接上：{path}"


def _switch(state, mv):
    src, dst = mv["from"], mv["to"]
    try:
        os.makedirs(dst, mode=0o700, exist_ok=True)
        for d in DIRS:
            if os.path.isdir(os.path.join(src, d)):
                _sync(os.path.join(src, d), os.path.join(dst, d), lambda _n: None, final=True)
        for d in DBS:
            if os.path.exists(os.path.join(src, d)):
                _copy_db(os.path.join(src, d), os.path.join(dst, d))
        if dst == state:
            _save(os.path.join(state, POINTER), {})
        else:
            mark = secrets.token_hex(16)
            with open(os.path.join(dst, MARK), "w", encoding="utf-8") as fh:
                fh.write(mark)
            _save(os.path.join(state, POINTER), {"path": dst, "id": mark})
        mv.update(phase="switched", at=int(time.time()), error=None)
    except (OSError, sqlite3.Error) as ex:
        mv.update(phase="failed", error=_why(ex))
    _save(os.path.join(state, MOVE), mv)


def _why(ex):
    import errno
    if getattr(ex, "errno", None) == errno.ENOSPC:
        return "新位置的硬碟滿了。清出空間後再按一次「開始搬」，搬好的不用重來；資料還是用舊位置"
    return f"{getattr(ex, 'strerror', None) or ex}。資料還是用舊位置，沒有受影響"


HOLD_PAGE = """<!doctype html><html lang="zh-Hant"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>xConsole</title><style>body{font:16px/1.7 "Microsoft JhengHei",sans-serif;color:#16202a;background:#f4f7f9;margin:0;padding:12vh 20px}
main{max-width:620px;margin:auto;background:#fff;border-radius:14px;padding:28px;box-shadow:0 12px 32px rgba(22,32,42,.11)}h1{font-size:20px;margin:0 0 12px}
code{overflow-wrap:anywhere}</style><main><h1>放資料的硬碟沒有接上</h1><p>對話、知識庫與記錄放在<br><code>%s</code></p>
<p>把那顆硬碟接回來，這一頁會自己恢復，資料不會少。模型照常服務，不受影響。</p>
%s
<p lang="en">The drive that holds your chats and records is not connected. Reconnect it and this page will recover by itself.</p></main>
<script>setTimeout(() => location.reload(), 5000)</script></html>"""


HOLD_CLI = "<p>硬碟壞了、接不回來的話，請管理這台主機的人在啟動主控台的指令後面加上 <code>--data-reset</code>，改回用系統碟上的資料。</p>"
HOLD_APP = """<p>硬碟壞了、接不回來：<button id="r" style="font:inherit;padding:6px 14px;cursor:pointer">改用系統碟上的資料</button></p>
<script>document.getElementById("r").onclick = async () => {
  if (!confirm("系統碟上沒有留一份的話，對話與記錄會從空的開始。確定要改用系統碟嗎？")) return;
  await fetch("/reset", { method: "POST", body: (location.hash.match(/desktop=([\\w-]+)/) || [])[1] || "" }); location.reload(); };</script>"""


def hold(state, path, serve, key=None):
    """那顆碟沒接上：不開空的資料庫蓋過去，先掛一頁說明，等它回來才繼續，回最後用的資料夾。serve(處理器)回正在聽的伺服器清單。

    key：桌面版的鑰匙。只有應用程式自己的視窗有，所以那裡才給「改用系統碟」的按鈕。"""
    import html
    page = (HOLD_PAGE % (html.escape(path), HOLD_APP if key else HOLD_CLI)).encode()

    class Hold(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):  # noqa: N802
            self.send_response(503)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(page)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(page)

        def do_POST(self):  # noqa: N802
            got = self.rfile.read(min(int(self.headers.get("Content-Length") or 0), 200)).decode("ascii", "replace")
            if key and self.path == "/reset" and secrets.compare_digest(got.encode(), key.encode()):
                reset(state)
            self.do_GET()
    servers = serve(Hold)
    for s in servers:
        threading.Thread(target=s.serve_forever, daemon=True).start()
    while True:
        where, gone = begin(state)
        if not gone:
            break
        time.sleep(3)
    for s in servers:
        s.shutdown()
        s.server_close()
    return where


def reset(state):
    _save(os.path.join(state, POINTER), {})


# ---------------------------------------------------------------- 網頁上操作

def disks():
    """可以選的磁碟：[{path, free, total}]。"""
    if sys.platform == "darwin":
        tops = [os.path.join("/Volumes", n) for n in sorted(os.listdir("/Volumes"))]
        tops = [t for t in tops if not os.path.islink(t)]
    elif os.name == "nt":
        tops = [f"{c}:\\" for c in "CDEFGHIJKLMNOPQRSTUVWXYZ" if os.path.isdir(f"{c}:\\")]
    else:
        try:
            with open("/proc/mounts", encoding="utf-8") as fh:
                tops = [f[1].replace("\\040", " ") for f in map(str.split, fh) if f[0].startswith("/dev/")]
        except OSError:
            tops = []
        tops = [t for t in dict.fromkeys(tops) if t != "/" and not any(t == s or t.startswith(s + "/") for s in (*SYSTEM, "/snap", "/var/lib"))]
    out = []
    for t in tops:
        try:
            du = shutil.disk_usage(t)
        except OSError:
            continue
        if du.total > 10 << 30 and os.access(t, os.W_OK):
            out.append({"path": os.path.join(t, "xConsole-data"), "free": du.free, "total": du.total})
    return out


class Mover:
    def __init__(self, state, place):
        self.state, self.place = state, place
        self.lock, self.thread, self.stop = threading.Lock(), None, False
        mv = self.load()
        if mv["phase"] == "copying":                # 複製到一半關掉的：停在這裡，再按一次會接著搬
            self.save(mv, phase="failed", error="主控台重新啟動過，複製停在一半。再按一次「開始搬」會接著搬")

    def load(self):
        return {"phase": "none", **_load(os.path.join(self.state, MOVE))}

    def save(self, mv, **kw):
        mv.update(kw)
        _save(os.path.join(self.state, MOVE), mv)

    def size(self):
        n = sum(s for d in DIRS for _, s, _ in _walk(os.path.join(self.place, d)))
        return n + sum(os.path.getsize(p) for d in DBS for p in (os.path.join(self.place, d), os.path.join(self.place, d + "-wal")) if os.path.exists(p))

    def info(self):
        mv = self.load()
        return {"path": self.place, "default": self.state, "is_default": self.place == self.state, "size": self.size(),
                "free": shutil.disk_usage(self.place).free, "disks": [d for d in disks() if not _under(self.place, d["path"])],
                "move": {k: mv.get(k) for k in ("phase", "from", "to", "done", "total", "error", "freed")}}

    def check(self, raw):
        """回 (位置, 錯誤)。空的＝搬回預設位置。"""
        text = str(raw or "").strip()
        if not text:
            return (None, "資料本來就在預設位置") if self.place == self.state else (self.state, None)
        if len(text) > 300 or any(ord(c) < 32 for c in text):
            return None, "資料夾的位置格式不對"
        full = "請寫完整路徑，而且是磁碟裡的一個資料夾，例：/Volumes/Data/xConsole-data 或 D:\\xConsole-data"
        if not os.path.isabs(os.path.expanduser(text)):
            return None, full
        path = os.path.realpath(os.path.expanduser(text))
        home = os.path.realpath(os.path.expanduser("~"))
        root = next((r for r in (home, *(os.path.realpath(os.path.dirname(d["path"])) for d in disks())) if _under(path, r)), None)
        if root is None or not path.startswith(root):
            return None, "請選這台接著的磁碟（至少10 GB、主控台的帳號寫得進去），或家目錄裡的資料夾"
        if os.path.dirname(path) == path or os.path.ismount(path):
            return None, full
        win = os.environ.get("SystemRoot")
        if any(_under(path, s) for s in (*SYSTEM, *([win] if os.name == "nt" and win else []))):
            return None, "不能放在系統資料夾裡"
        if _under(path, self.place) or _under(self.place, path) or _under(path, self.state) or _under(self.state, path):
            return None, "新位置跟現在的位置重疊，請選另一個資料夾"
        mv = self.load()
        if os.path.lexists(path) and (not os.path.isdir(path) or os.listdir(path)) and not (mv["phase"] == "failed" and mv.get("to") == path):
            return None, "那個資料夾裡面已經有東西。為了不蓋掉它，請換一個空的資料夾"
        up = _up(path)
        if up is None or not os.access(up, os.W_OK):
            return None, "主控台的帳號寫不進這個位置，請先調整資料夾的權限"
        need, free = self.size(), shutil.disk_usage(up).free
        if free < need + SPARE:
            return None, f"新位置剩{free / (1 << 30):.1f} GiB，資料有{need / (1 << 30):.1f} GiB，再加上預留的2 GiB，放不下"
        return path, None

    def start(self, raw):
        with self.lock:
            mv = self.load()
            if mv["phase"] not in ("none", "failed", "done"):
                return 409, {"error": "上一次的搬家還沒有結束，先把它處理完"}
            path, err = self.check(raw)
            if err:
                return 400, {"error": err}
            self.stop = False
            self.save({}, phase="copying", **{"from": self.place, "to": path, "done": 0, "total": self.size(), "error": None, "at": int(time.time())})
            self.thread = threading.Thread(target=self._run, daemon=True, name="data-move")
            self.thread.start()
        return 202, self.info()

    def _run(self):
        mv, last = self.load(), 0.0

        def tick(n):
            nonlocal last
            mv["done"] += n
            if self.stop:
                raise Stop
            if time.time() - last > 1:
                last = time.time()
                self.save(mv)
        try:
            os.makedirs(mv["to"], mode=0o700, exist_ok=True)
            for d in DIRS:
                if os.path.isdir(os.path.join(mv["from"], d)):
                    _sync(os.path.join(mv["from"], d), os.path.join(mv["to"], d), tick)
            self.save(mv, phase="ready")
        except Stop:
            self._drop(mv["to"])
            self.save(mv, phase="none")
        except OSError as ex:
            self.save(mv, phase="failed", error=_why(ex))

    def _drop(self, where):
        """刪掉某一份資料。只刪這個模組自己放的那幾樣，同一個資料夾裡別的東西不動。"""
        freed = 0
        for d in DIRS:
            p = os.path.join(where, d)
            freed += sum(s for _, s, _ in _walk(p))
            shutil.rmtree(p, ignore_errors=True)
        for f in (*(d + x for d in DBS for x in ("", "-wal", "-shm", PART)), MARK):
            p = os.path.join(where, f)
            if os.path.isfile(p):
                freed += os.path.getsize(p)
                os.remove(p)
        if where != self.state:
            try:
                os.rmdir(where)
            except OSError:
                pass
        return freed

    def act(self, name):
        """回 (HTTP碼, 內容, 要不要重新啟動)。"""
        with self.lock:
            mv = self.load()
            phase = mv["phase"]
            if name == "cancel" and phase == "copying":
                self.stop = True
                return 200, {"ok": True}, False
            if name == "cancel" and phase in ("ready", "failed"):
                if mv["to"] != self.state:
                    self._drop(mv["to"])
                self.save(mv, phase="none")
                return 200, {"ok": True}, False
            if name == "switch" and phase == "ready":
                self.save(mv, phase="switch")
                return 200, {"ok": True}, True
            if name == "clean" and phase == "switched" and os.path.realpath(mv["to"]) == os.path.realpath(self.place) != os.path.realpath(mv["from"]):
                try:
                    self.save(mv, phase="done", freed=self._drop(mv["from"]))
                except OSError as ex:
                    return 409, {"error": f"有檔案刪不掉（{ex.strerror or ex}），可能正被別的程式開著。關掉那個程式再按一次"}, False
                return 200, {"ok": True, "freed": mv["freed"]}, False
            if name == "dismiss" and phase in ("switched", "done"):
                self.save(mv, phase="none")
                return 200, {"ok": True}, False
        return 409, {"error": "現在這一步不能做這個動作，請重新整理看最新進度"}, False


def serve_plain(port):
    return lambda handler: [ThreadingHTTPServer(("127.0.0.1", port), handler)]
