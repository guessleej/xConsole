"""Agent技能（SKILL.md格式的技能包），存在主控台。共用的由管理員管（內建、自己寫、從GitHub、zip或主控台上的資料夾匯入），
所有人的Agent都能用；一般使用者可以裝內建的、自己寫，只有自己看得到、用得到。

技能是文字指示，不是程式：系統提示只列名稱與說明，模型用use_skill讀全文、read_skill_file讀技能裡的其他檔。
技能裡的腳本不會在主控台執行；要跑得先寫進工作資料夾，再經run_command的核准與危險指令硬底線。
匯入的內容來自外面，一律當不可信的資料處理：zip擋路徑跳脫、符號連結與壓縮炸彈，檔數、大小都有上限；
GitHub只連github.com與它轉址過去的下載站，位址檢查與憑證驗證走chattools（擋內網）。
"""
import io
import json
import os
import re
import secrets
import shutil
import threading
import time
import urllib.parse
import zipfile

ZIP_MAX = 4 << 20             # 上傳的zip（JSON裡以base64送，6 MB的請求上限放得下）
GITHUB_MAX = 50 << 20         # GitHub整個repo的壓縮檔
FILE_MAX = 2 << 20            # 技能裡的單一檔案
SKILL_BYTES = 10 << 20        # 一個技能解開後的總量
SKILL_FILES = 300             # 一個技能最多幾個檔
IMPORT_BYTES = 40 << 20       # 一次匯入解開後的總量（一個repo可能有好幾個技能）
IMPORT_SKILLS = 60            # 一次匯入最多幾個技能
SCAN_ENTRIES = 20000          # zip的項目數或資料夾走訪的檔數上限：只看名字也要有底
RATIO_MAX = 200               # 解壓後比壓縮前大這麼多倍以上，當成壓縮炸彈
INSTALLED_MAX = 200
PERSONAL_MAX = 40             # 每個人自己的技能
WRITE_MAX = 40000             # 網頁上自己寫的技能，內文字數
PROMPT_SKILLS = 60            # 系統提示最多列幾個技能
DESC_MAX = 300
DOC_MAX = 60000               # use_skill回SKILL.md的字數上限
NAME_RX = re.compile(r"[^\W_][\w.-]{0,63}")
ID_RX = re.compile(r"[0-9a-f]{12}")
SKIP_DIRS = {"node_modules", "__pycache__", ".git", ".venv", "venv"}
GITHUB_HOSTS = {"github.com", "codeload.github.com"}
_GH_OWNER = r"[A-Za-z0-9][A-Za-z0-9-]{0,38}"
_GH_REPO = r"[A-Za-z0-9._-]{1,100}"
_GH_SEG = re.compile(r"[\w.@+-]{1,120}")


class SkillError(Exception):
    pass


def _clean_rel(name):
    """zip或資料夾裡的相對路徑：統一斜線，擋絕對路徑、磁碟代號、..、NUL。回None＝不收。"""
    p = str(name or "").replace("\\", "/")
    if not p or p.startswith("/") or re.match(r"^[A-Za-z]:", p) or "\x00" in p:
        return None
    parts = [x for x in p.split("/") if x not in ("", ".")]
    if not parts or ".." in parts or len(p) > 400:
        return None
    return "/".join(parts)


def _hidden(rel):
    return any(x.startswith(".") or x in SKIP_DIRS for x in rel.split("/"))


def parse_front(text):
    """SKILL.md開頭的YAML（---之間）：只取name與description，認得引號與 > | 的多行寫法。"""
    lines = text.lstrip("﻿").splitlines()
    if not lines or lines[0].strip() != "---":
        return {}
    out, key, buf = {}, None, []

    def flush():
        if key:
            out[key] = " ".join(x.strip() for x in buf if x.strip())
    for ln in lines[1:200]:
        if ln.strip() == "---":
            break
        m = re.match(r"^([A-Za-z_][\w-]*):\s*(.*)$", ln)
        if m and not ln[:1].isspace():
            flush()
            key, val = m.group(1).lower(), m.group(2).strip()
            if key not in ("name", "description"):
                key, buf = None, []
                continue
            buf = [] if val in (">", "|", ">-", "|-", ">+", "|+") else [val.strip("\"'")]
        elif key:
            buf.append(ln)
    flush()
    return out


def _skill_name(raw, fallback):
    for cand in (raw, fallback):
        s = re.sub(r"[^\w.-]+", "-", str(cand or "").strip()).strip("-.")[:64]
        if s and NAME_RX.fullmatch(s):
            return s
    return "skill-" + secrets.token_hex(3)


def roots_of(paths):
    """哪些資料夾是技能：裡面直接有SKILL.md的（不分大小寫）。技能裡面再包的技能不另外算。"""
    found = sorted({p.rsplit("/", 1)[0] if "/" in p else "" for p in paths if p.rsplit("/", 1)[-1].lower() == "skill.md"},
                   key=lambda r: (r.count("/"), r))
    out = []
    for r in found:
        if not any(r == o or r.startswith(o + "/") for o in out if o != "") and ("" not in out):
            out.append(r)
    return out


def github_source(url):
    """GitHub網址 → (壓縮檔網址, 只取這個子資料夾或"", 顯示用的來源)。
    收整個repo、/tree/<分支>/<資料夾>、/blob/<分支>/<資料夾>/SKILL.md 三種，其他一律不收。"""
    url = str(url or "").strip()
    try:
        u = urllib.parse.urlsplit(url)
    except ValueError as exc:
        raise SkillError("網址看不懂") from exc
    if u.scheme != "https" or (u.hostname or "").lower() not in ("github.com", "www.github.com") or u.port not in (None, 443) \
            or u.username or u.password or len(url) > 500:
        raise SkillError("請貼GitHub上的repo或資料夾網址，例：https://github.com/anthropics/skills")
    segs = [urllib.parse.unquote(x) for x in u.path.split("/") if x]
    if len(segs) < 2 or not re.fullmatch(_GH_OWNER, segs[0]) or not re.fullmatch(_GH_REPO, segs[1]):
        raise SkillError("網址要有帳號與repo名稱，例：https://github.com/anthropics/skills")
    owner, repo = segs[0], re.sub(r"\.git$", "", segs[1])
    ref, sub = "HEAD", []
    if len(segs) > 2:
        if segs[2] not in ("tree", "blob") or len(segs) < 4:
            raise SkillError("只收repo首頁、/tree/分支/資料夾，或/blob/分支/資料夾/SKILL.md")
        ref, sub = segs[3], segs[4:]
        if segs[2] == "blob":
            if not sub or sub[-1].lower() != "skill.md":
                raise SkillError("/blob/的網址要指到SKILL.md")
            sub = sub[:-1]
    if not all(_GH_SEG.fullmatch(x) and x not in (".", "..") for x in [ref, *sub]):
        raise SkillError("網址裡的分支或資料夾名稱有不收的字元")
    archive = f"https://github.com/{owner}/{repo}/archive/{urllib.parse.quote(ref, safe='')}.zip"
    return archive, "/".join(sub), f"https://github.com/{owner}/{repo}" + (f"/tree/{ref}/{'/'.join(sub)}" if sub or ref != "HEAD" else "")


def zip_entries(data, sub="", strip_top=False):
    """把zip讀成{相對路徑: 位元組}，只讀技能資料夾裡的檔。擋路徑跳脫、符號連結、加密項目與壓縮炸彈；檔數與大小都有上限。"""
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
        infos = zf.infolist()
    except (zipfile.BadZipFile, ValueError, OSError) as exc:
        raise SkillError("這不是有效的zip檔") from exc
    if len(infos) > SCAN_ENTRIES:
        raise SkillError(f"zip裡的項目超過{SCAN_ENTRIES}個，不匯入")
    names = {}
    for info in infos:
        if info.is_dir():
            continue
        rel = _clean_rel(info.filename)
        if rel is None:
            raise SkillError(f"zip裡有跳出資料夾的路徑（{info.filename[:120]}），不匯入")
        if (info.external_attr >> 16) & 0o170000 == 0o120000:
            continue                                   # 符號連結：解開後可能指到主控台的任何檔案
        if info.flag_bits & 0x1:
            continue                                   # 加密的項目讀不了
        if strip_top:
            rel = rel.split("/", 1)[1] if "/" in rel else ""
        if sub:
            if not rel.startswith(sub + "/"):
                continue
            rel = rel[len(sub) + 1:]
        if rel and not _hidden(rel):
            names[rel] = info
    roots = roots_of(names)
    if not roots:
        raise SkillError("裡面找不到SKILL.md：技能是一個含SKILL.md的資料夾" + (f"（找的是{sub}）" if sub else ""))
    if len(roots) > IMPORT_SKILLS:
        raise SkillError(f"一次最多匯入{IMPORT_SKILLS}個技能，這裡有{len(roots)}個；請改貼其中一個資料夾的網址")
    out, total = {}, 0
    for rel, info in names.items():
        if not any(r == "" or rel.startswith(r + "/") for r in roots):
            continue
        if info.file_size > FILE_MAX:
            continue
        if info.file_size > (256 << 10) and info.compress_size and info.file_size / info.compress_size > RATIO_MAX:
            raise SkillError(f"{rel}的壓縮比異常（可能是壓縮炸彈），不匯入")
        with zf.open(info) as fh:
            body = fh.read(FILE_MAX + 1)
        if len(body) > FILE_MAX:
            raise SkillError(f"{rel}解開後超過標示的大小，不匯入")
        total += len(body)
        if total > IMPORT_BYTES:
            raise SkillError(f"解開後超過{IMPORT_BYTES >> 20} MB，不匯入")
        out[rel] = body
    return out, roots


def dir_entries(path, root, deny=()):
    """主控台上的一個資料夾 → {相對路徑: 位元組}，只讀技能資料夾裡的檔。不跟著符號連結、跳過隱藏檔與套件資料夾。
    只收root（主控台帳號的家目錄）底下的資料夾：管理員打錯路徑也碰不到/etc這類系統位置。"""
    root = os.path.realpath(root)
    path = os.path.realpath(os.path.join(root, os.path.expanduser(str(path or "").strip())))
    if not path.startswith(root + os.sep):
        raise SkillError(f"只能匯入主控台帳號家目錄（{root}）底下的資料夾")
    if not os.path.isdir(path):
        raise SkillError("主控台這台沒有這個資料夾（請寫完整路徑）")
    for d in deny:
        d = os.path.realpath(d)
        if path == d or path.startswith(d + os.sep) or d.startswith(path + os.sep):
            raise SkillError("這個資料夾含xConsole自己的設定與金鑰，不能匯入")
    names, seen = {}, 0
    for dp, dns, fns in os.walk(path):
        dns[:] = [d for d in dns if not d.startswith(".") and d not in SKIP_DIRS and not os.path.islink(os.path.join(dp, d))]
        for f in fns:
            seen += 1
            if seen > SCAN_ENTRIES:
                raise SkillError(f"資料夾裡超過{SCAN_ENTRIES}個檔，請指到技能所在的那一層")
            full = os.path.join(dp, f)
            if f.startswith(".") or os.path.islink(full) or not os.path.isfile(full):
                continue
            names[os.path.relpath(full, path).replace(os.sep, "/")] = full
    roots = roots_of(names)
    if not roots:
        raise SkillError("這個資料夾裡找不到SKILL.md：技能是一個含SKILL.md的資料夾")
    if len(roots) > IMPORT_SKILLS:
        raise SkillError(f"一次最多匯入{IMPORT_SKILLS}個技能，這裡有{len(roots)}個；請指到其中一個技能資料夾")
    out, total = {}, 0
    for rel, full in names.items():
        if not any(r == "" or rel.startswith(r + "/") for r in roots):
            continue
        if os.path.getsize(full) > FILE_MAX:
            continue
        with open(full, "rb") as fh:
            body = fh.read(FILE_MAX + 1)
        total += len(body)
        if total > IMPORT_BYTES:
            raise SkillError(f"技能檔案加起來超過{IMPORT_BYTES >> 20} MB，不匯入")
        out[rel] = body
    return out, roots, path


def _text(body):
    if b"\x00" in body[:8192]:
        return None
    for enc in ("utf-8-sig", "cp950"):
        try:
            return body.decode(enc)
        except UnicodeDecodeError:
            continue
    return body.decode("utf-8", "replace")


class Skills:
    """技能存在 <root>/<id>/，清單在 <root>/index.json。主控台多執行緒，增刪改都在鎖裡。"""

    def __init__(self, root):
        self.root = root
        self.lock = threading.Lock()

    def _index_path(self):
        return os.path.join(self.root, "index.json")

    def _load(self):
        try:
            with open(self._index_path(), encoding="utf-8") as fh:
                rows = json.load(fh)
            return [r for r in rows if isinstance(r, dict) and ID_RX.fullmatch(str(r.get("id") or ""))]
        except (OSError, ValueError):
            return []

    def _save(self, rows):
        os.makedirs(self.root, mode=0o700, exist_ok=True)
        tmp = self._index_path() + f".{secrets.token_hex(4)}.tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(rows, fh, ensure_ascii=False, indent=1)
        os.replace(tmp, self._index_path())

    def items(self, only_enabled=False, user=""):
        """共用的，加上這個人自己的。自己的排前面：同名時用自己的那一份。"""
        with self.lock:
            rows = self._load()
        rows = [dict(r) for r in rows if (r.get("enabled") or not only_enabled) and r.get("owner", "") in ("", user)]
        return sorted(rows, key=lambda r: not r.get("owner"))

    def get(self, key, only_enabled=True, user=""):
        """用名稱或id找技能；別人的個人技能等於不存在。"""
        k = str(key or "").strip()
        for r in self.items(only_enabled, user):
            if r["id"] == k or r["name"] == k or r["name"].lower() == k.lower():
                return r
        return None

    def install(self, entries, roots, source, by, owner=""):
        """把讀好的檔案裝成技能。同一個擁有者的同名技能整個換新（保留啟用狀態）。owner空的＝共用。回裝好的清單。"""
        made = []
        for r in roots:
            pre = r + "/" if r else ""
            files = {k[len(pre):]: v for k, v in entries.items() if k.startswith(pre)}
            doc_key = next((k for k in files if k.lower() == "skill.md"), None)
            if not doc_key:
                continue
            if len(files) > SKILL_FILES:
                raise SkillError(f"技能「{r or '（根目錄）'}」超過{SKILL_FILES}個檔，不匯入")
            if sum(len(v) for v in files.values()) > SKILL_BYTES:
                raise SkillError(f"技能「{r or '（根目錄）'}」超過{SKILL_BYTES >> 20} MB，不匯入")
            front = parse_front(_text(files[doc_key]) or "")
            name = _skill_name(front.get("name"), r.rsplit("/", 1)[-1] if r else source.get("name_hint"))
            desc = re.sub(r"\s+", " ", front.get("description") or "").strip()[:1000]
            made.append({"name": name, "description": desc, "files": files, "doc": doc_key})
        if not made:
            raise SkillError("裡面找不到SKILL.md")
        out = []
        with self.lock:
            rows = self._load()
            top = PERSONAL_MAX if owner else INSTALLED_MAX
            if len({r["name"] for r in rows if r.get("owner", "") == owner} | {m["name"] for m in made}) > top:
                raise SkillError(f"技能最多裝{top}個，請先刪掉用不到的")
            for m in made:
                sid = secrets.token_hex(6)
                dst = os.path.join(self.root, sid)
                os.makedirs(dst, mode=0o700)
                for rel, body in m["files"].items():
                    full = os.path.join(dst, *rel.split("/"))
                    os.makedirs(os.path.dirname(full), mode=0o700, exist_ok=True)
                    fd = os.open(full, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
                    with os.fdopen(fd, "wb") as fh:
                        fh.write(body)
                old = next((r for r in rows if r["name"] == m["name"] and r.get("owner", "") == owner), None)
                row = {"id": sid, "name": m["name"], "description": m["description"], "doc": m["doc"],
                       "enabled": old["enabled"] if old else True, "files": len(m["files"]),
                       "bytes": sum(len(v) for v in m["files"].values()), "source": source,
                       "installed": old["installed"] if old else int(time.time()), "updated": int(time.time()), "by": by, "owner": owner}
                if old:
                    rows.remove(old)
                    shutil.rmtree(os.path.join(self.root, old["id"]), ignore_errors=True)
                rows.append(row)
                out.append(dict(row, replaced=bool(old)))
            rows.sort(key=lambda r: r["name"].lower())
            self._save(rows)
        return out

    def import_zip(self, data, by, name_hint=""):
        if len(data) > ZIP_MAX:
            raise SkillError(f"zip最大{ZIP_MAX >> 20} MB")
        entries, roots = zip_entries(data)
        fname = os.path.basename(str(name_hint or "").replace("\\", "/"))[:120]
        return self.install(entries, roots, {"kind": "zip", "name": fname, "name_hint": re.sub(r"\.zip$", "", fname, flags=re.I)}, by)

    def import_dir(self, path, by, root, deny=()):
        entries, roots, full = dir_entries(path, root, deny)
        return self.install(entries, roots, {"kind": "folder", "path": full, "name_hint": os.path.basename(full)}, by)

    def import_github(self, url, by, download):
        """download(壓縮檔網址, 上限位元組, 主機檢查) → 位元組；連線與內網檢查由它做（正式環境是chattools.fetch_bytes）。"""
        archive, sub, shown = github_source(url)
        data = download(archive, GITHUB_MAX, lambda h: h in GITHUB_HOSTS)
        entries, roots = zip_entries(data, sub, strip_top=True)
        hint = sub.rsplit("/", 1)[-1] if sub else urllib.parse.urlsplit(shown).path.split("/")[2]
        return self.install(entries, roots, {"kind": "github", "url": shown, "input": str(url).strip()[:500], "name_hint": hint}, by)

    def write(self, name, description, content, by, owner="", source=None):
        """把名稱、說明、內文組成SKILL.md裝起來：內建技能包與網頁上自己寫的都走這裡。"""
        name, desc = (re.sub(r"\s+", " ", str(v or "")).strip() for v in (name, description))
        body = str(content or "").replace("\r\n", "\n").strip()
        if not NAME_RX.fullmatch(name):
            raise SkillError("技能名稱只收中英文、數字、底線、句點與連字號，不能有空格，最多64字")
        if not desc or len(desc) > DESC_MAX:
            raise SkillError(f"要寫一句「什麼時候用」，最多{DESC_MAX}字：Agent靠這句話決定要不要拿出來用")
        if not body or len(body) > WRITE_MAX:
            raise SkillError(f"技能內容不能空白，最多{WRITE_MAX}字")
        doc = f"---\nname: {name}\ndescription: {desc}\n---\n\n{body}\n"
        return self.install({"SKILL.md": doc.encode()}, [""], source or {"kind": "written"}, by, owner)[0]

    def drop_user(self, user):
        """刪帳號時連他自己的技能一起刪；共用的不動。"""
        for r in self.items(user=user):
            if user and r.get("owner") == user:
                self.delete(r["id"])

    def set_enabled(self, sid, on):
        with self.lock:
            rows = self._load()
            r = next((x for x in rows if x["id"] == sid), None)
            if not r:
                return None
            r["enabled"] = bool(on)
            self._save(rows)
            return dict(r)

    def delete(self, sid):
        with self.lock:
            rows = self._load()
            r = next((x for x in rows if x["id"] == sid), None)
            if not r:
                return None
            rows.remove(r)
            self._save(rows)
            shutil.rmtree(self._dir(r["id"]), ignore_errors=True)
            return r

    def _dir(self, sid):
        """技能存放的資料夾：編號只收十二位十六進位，正規化後一定要在技能根目錄裡。"""
        root = os.path.realpath(self.root)
        base = os.path.realpath(os.path.join(root, str(sid)))
        if not ID_RX.fullmatch(str(sid)) or not base.startswith(root + os.sep):
            raise SkillError("技能編號不對")
        return base

    def _files(self, sid):
        base = self._dir(sid)
        out = []
        for dp, _dns, fns in os.walk(base):
            for f in fns:
                out.append(os.path.relpath(os.path.join(dp, f), base).replace(os.sep, "/"))
        return sorted(out)

    def use(self, name, only_enabled=True, user=""):
        """use_skill：SKILL.md全文與檔案清單。找不到回None。"""
        r = self.get(name, only_enabled, user)
        if not r:
            return None
        try:
            with open(os.path.join(self.root, r["id"], *r["doc"].split("/")), "rb") as fh:
                text = _text(fh.read(FILE_MAX)) or ""
        except OSError:
            return None
        cut = len(text) > DOC_MAX
        return {"name": r["name"], "description": r["description"], "content": text[:DOC_MAX], "truncated": cut,
                "files": [f for f in self._files(r["id"]) if f != r["doc"]]}

    def read(self, name, path, only_enabled=True, user=""):
        """read_skill_file：回 (技能, 文字或None＝二進位, 錯誤)。路徑只能在技能資料夾裡。"""
        r = self.get(name, only_enabled, user)
        if not r:
            return None, None, f"沒有啟用中的技能「{name}」"
        rel = _clean_rel(path)
        if rel is None:
            return r, None, "路徑要是技能資料夾裡的相對路徑，不能有..或以/開頭"
        base = os.path.realpath(os.path.join(self.root, r["id"]))
        full = os.path.realpath(os.path.join(base, *rel.split("/")))
        if not full.startswith(base + os.sep) or not os.path.isfile(full):
            return r, None, f"技能「{r['name']}」裡沒有{rel}；檔案清單請看use_skill的回傳"
        with open(full, "rb") as fh:
            body = fh.read(FILE_MAX)
        text = _text(body)
        if text is None:
            return r, None, f"{rel}是二進位檔，讀不了內容"
        return r, text, None

    def prompt(self, scripts=True, user=""):
        """系統提示裡的技能清單：只有名稱與說明。沒有啟用的技能回空字串。scripts＝這個任務能不能執行指令。"""
        on = self.items(only_enabled=True, user=user)[:PROMPT_SKILLS]
        if not on:
            return ""
        lines = [f"- {r['name']}：{(r['description'] or '（沒有說明）')[:DESC_MAX]}" for r in on]
        run = ("技能的檔案在主控台上、不在工作資料夾裡：裡面的腳本要執行，先用read_skill_file讀出來、write_file寫進工作資料夾，"
               "再用run_command執行（一樣要使用者按允許）。") if scripts else "這個任務不能執行指令，技能裡的腳本只能讀，要執行請寫給使用者。"
        return ("可以用的技能（工作方法的說明書）：任務跟下面某個技能有關時，先用use_skill讀它的完整說明再照著做；"
                "說明裡提到的其他檔用read_skill_file讀。" + run + "\n" + "\n".join(lines))

    def public(self, r):
        src = r.get("source") or {}
        out = {k: r.get(k) for k in ("id", "name", "description", "enabled", "files", "bytes", "installed", "updated", "by")}
        out["mine"] = bool(r.get("owner"))
        out["source"] = {k: src.get(k) for k in ("kind", "url", "path", "name", "pack") if src.get(k)}
        return out
