#!/usr/bin/env python3
"""對話附件與知識庫抽文字：PDF、Word、Excel、PowerPoint、OpenDocument、EPUB、RTF、電子郵件、純文字與程式碼。

主控台用獨立行程跑這支（限時 30 秒；Linux／macOS 另外限記憶體），檔案從標準輸入進來、結果以 JSON 從標準輸出回去。
上傳的文件是不可信的：壓縮炸彈、會讓解析器跑不完的 PDF 都只會讓這個行程被砍掉，主控台本身不受影響。
Office 檔用標準函式庫的 zipfile 讀 XML，不另外裝套件；PDF 用 pypdf。

    python extract.py <檔名> [最多留幾個字]   < 檔案內容
"""
import email
import email.policy
import html
import io
import json
import re
import sys
import zipfile

MAX_CHARS = 600_000          # 抽出來的字最多留這麼多，超過截斷並標出來；送給模型時再照它的上下文截
MAX_MEMBER = 64 << 20        # Office 檔裡單一 XML 解開後的上限：擋壓縮炸彈
MAX_PAGES = 500
PDF_PYTHON = (3, 10)         # 修好記憶體弱點的pypdf要這一版以上
TEXT_EXT = {"txt", "md", "markdown", "csv", "tsv", "json", "jsonl", "log", "xml", "yaml", "yml", "html", "htm", "ini", "toml",
            "py", "js", "ts", "tsx", "jsx", "sh", "ps1", "bat", "sql", "c", "h", "cpp", "hpp", "cs", "java", "go", "rs", "rb",
            "php", "css", "scss", "vue", "kt", "swift", "r", "m", "tex", "srt", "vtt",
            "mjs", "cjs", "svelte", "astro", "less", "sass", "kts", "gradle", "groovy", "scala", "dart", "lua", "pl", "pm", "ex", "exs",
            "erl", "hs", "ml", "clj", "jl", "nim", "zig", "sol", "vb", "vbs", "pas", "asm", "s", "f90", "cmd", "zsh", "fish", "awk",
            "cc", "cxx", "hh", "mm", "proto", "graphql", "tf", "hcl", "cmake", "mk", "dockerfile", "makefile", "conf", "cfg", "properties",
            "plist", "diff", "patch", "rst", "adoc", "org", "bib", "ics", "vcf"}
OFFICE = {"docx", "xlsx", "pptx"}
ZIPPED = {"odt", "ods", "odp", "epub"}


def decode_text(data):
    """純文字：UTF-8（含 BOM）、UTF-16（有 BOM）、台灣常見的 Big5（cp950）依序試。"""
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16")
    for enc in ("utf-8-sig", "cp950"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", "replace")


def _member(z, name):
    info = z.getinfo(name)
    if info.file_size > MAX_MEMBER:
        raise ValueError(f"檔案裡的 {name} 解開後超過 64 MB，不處理")
    with z.open(info) as fh:
        return fh.read(MAX_MEMBER + 1).decode("utf-8", "replace")


def _unxml(s):
    return (s.replace("&lt;", "<").replace("&gt;", ">").replace("&quot;", '"').replace("&apos;", "'").replace("&amp;", "&"))


def _runs(xml, tag):
    """XML 裡 <tag>文字</tag> 的內容（w:t、a:t、t）。"""
    return [_unxml(x) for x in re.findall(rf"<{tag}(?:\s[^>]*)?>([^<]*)</{tag}>", xml)]


def docx_text(z):
    names = ["word/document.xml"] + sorted(n for n in z.namelist() if re.fullmatch(r"word/(header|footer|footnotes)\d*\.xml", n))
    out = []
    for n in names:
        if n not in z.namelist():
            continue
        xml = _member(z, n)
        for para in re.split(r"</w:p>", xml):
            line = "".join(_runs(para, "w:t"))
            if line.strip():
                out.append(line)
    return "\n".join(out)


def _rels(z, path):
    """關聯檔（_rels/*.rels）：Id → 目標檔在壓縮檔裡的完整路徑。"""
    if path not in z.namelist():
        return {}
    base = path.split("_rels/")[0]
    out = {}
    for attrs in re.findall(r"<Relationship\s([^>]*?)/?>", _member(z, path)):
        rid = re.search(r'\bId="([^"]*)"', attrs)
        tgt = re.search(r'\bTarget="([^"]*)"', attrs)
        if rid and tgt:
            t = tgt.group(1)
            out[rid.group(1)] = t.lstrip("/") if t.startswith("/") else _norm(base + t)
    return out


def _norm(path):
    parts = []
    for p in path.split("/"):
        if p == "..":
            if parts:
                parts.pop()
        elif p and p != ".":
            parts.append(p)
    return "/".join(parts)


def _col(ref):
    """儲存格位置（例 D12）→ 欄的序號（0 起算）。"""
    m = re.match(r"([A-Z]+)", ref or "")
    n = 0
    for ch in m.group(1) if m else "":
        n = n * 26 + ord(ch) - 64
    return n - 1


def xlsx_text(z):
    names = z.namelist()
    shared = []
    if "xl/sharedStrings.xml" in names:
        for si in re.findall(r"<si>(.*?)</si>", _member(z, "xl/sharedStrings.xml"), re.S):
            shared.append("".join(_runs(si, "t")))
    # 工作表照活頁簿裡分頁的順序，名稱經 r:id 對到實際的 sheetN.xml（分頁搬過順序時兩者不一致）
    rels = _rels(z, "xl/_rels/workbook.xml.rels")
    sheets, titles = [], []
    if "xl/workbook.xml" in names:
        for attrs in re.findall(r"<sheet\s([^>]*?)/?>", _member(z, "xl/workbook.xml")):
            nm = re.search(r'\bname="([^"]*)"', attrs)
            rid = re.search(r'\br:id="([^"]*)"', attrs)
            titles.append(_unxml(nm.group(1)) if nm else "")
            target = rels.get(rid.group(1)) if rid else None
            if target in names:
                sheets.append((titles[-1] or target, target))
    if not sheets:   # 沒有關聯檔（少見）：照檔名編號，名稱照順序配
        files = sorted((n for n in names if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", n)), key=lambda n: int(re.findall(r"\d+", n)[-1]))
        sheets = [(titles[i] if i < len(titles) and titles[i] else n, n) for i, n in enumerate(files)]
    out = []
    for title, n in sheets:
        out.append(f"## 工作表：{title}")
        for row in re.findall(r"<row[^>]*>(.*?)</row>", _member(z, n), re.S):
            cells = {}
            for attrs, body in re.findall(r"<c([^>]*?)(?:/>|>(.*?)</c>)", row, re.S):
                ref = re.search(r'\br="([A-Z]+\d+)"', attrs)
                t = re.search(r'\bt="(\w+)"', attrs)
                v = re.search(r"<v>([^<]*)</v>", body or "")
                if t and t.group(1) == "s" and v and v.group(1).isdigit() and int(v.group(1)) < len(shared):
                    val = shared[int(v.group(1))]
                elif t and t.group(1) == "inlineStr":
                    val = "".join(_runs(body or "", "t"))
                else:
                    val = _unxml(v.group(1)) if v else ""
                # 空白格常被省略、只靠 r 屬性記位置：照欄位放，中間補空格，欄位才不會往前擠
                col = _col(ref.group(1)) if ref else (max(cells) + 1 if cells else 0)
                cells[col] = val
            if any(str(c).strip() for c in cells.values()):
                out.append("\t".join(cells.get(i, "") for i in range(min(max(cells) + 1, 512))))   # 512 欄以後不補空格
    return "\n".join(out)


def pptx_text(z):
    names = z.namelist()
    # 投影片照簡報裡的實際順序（presentation.xml 的 sldIdLst），不是照建立時的檔名編號
    rels = _rels(z, "ppt/_rels/presentation.xml.rels")
    slides = []
    if "ppt/presentation.xml" in names:
        for rid in re.findall(r'<p:sldId\b[^>]*\br:id="([^"]*)"', _member(z, "ppt/presentation.xml")):
            if rels.get(rid) in names:
                slides.append(rels[rid])
    if not slides:
        slides = sorted((n for n in names if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)), key=lambda n: int(re.findall(r"\d+", n)[-1]))
    out = []
    for i, n in enumerate(slides, 1):
        xml = _member(z, n)
        lines = [t for t in ("".join(_runs(p, "a:t")) for p in re.split(r"</a:p>", xml)) if t.strip()]
        if lines:
            out.append(f"## 第 {i} 頁")
            out.extend(lines)
    return "\n".join(out)


def pdf_text(data, limit=MAX_CHARS):
    # 看Python版本，不看裝了沒：升級上來的環境可能還留著帶弱點的舊pypdf
    if sys.version_info < PDF_PYTHON:
        raise ValueError("這台主控台用的Python太舊（3.9），為了安全不讀PDF。請管理者把主控台那台的Python升級到3.10以上，"
                         "再執行一次xConsole的安裝程式；也可以先把內容存成Word或純文字再附")
    from pypdf import PdfReader
    from pypdf.errors import PyPdfError
    try:
        r = PdfReader(io.BytesIO(data))
    except PyPdfError:
        raise ValueError("這份 PDF 損毀或不完整，讀不出來") from None
    if r.is_encrypted:
        # 有些 PDF 只有「擁有者密碼」（限制列印），用空白密碼就打得開；真的要密碼才看得到的，decrypt 回 0（不一定丟例外）
        try:
            ok = r.decrypt("")
        except Exception:  # noqa: BLE001
            ok = 0
        if not ok:
            raise ValueError("這份 PDF 有密碼保護，請先解除再附上")
    out = []
    pages = r.pages
    n = len(pages)
    for i in range(min(n, MAX_PAGES)):
        t = (pages[i].extract_text() or "").strip()
        if t:
            out.append(f"## 第 {i + 1} 頁\n{t}")
        if sum(len(x) for x in out) > limit:
            break
    if not out:
        raise ValueError("這份 PDF 抽不出文字（可能是掃描的圖片）。請改附圖片給看得懂圖的模型，或先做 OCR")
    return "\n\n".join(out), n


def odf_text(z):
    """OpenDocument（LibreOffice、政府機關的ODF）：段落與標題各一行，試算表一列一行、欄之間用Tab，簡報標頁碼。"""
    xml = _member(z, "content.xml")
    out, slide = [], 0
    rx = re.compile(r"<table:table\s[^>]*?table:name=\"([^\"]*)\"|(<draw:page\b)|<table:table-row\b[^>]*>(.*?)</table:table-row>"
                    r"|<text:(p|h)\b[^>]*?(?:/>|>(.*?)</text:\4>)", re.S)
    plain = lambda t: _unxml(re.sub(r"<[^>]+>", "", re.sub(r"<text:(?:tab|s|line-break)\b[^>]*/>", " ", t or ""))).strip()  # noqa: E731
    for m in rx.finditer(xml):
        if m.group(1) is not None:
            out.append(f"## 工作表：{_unxml(m.group(1))}")
        elif m.group(2):
            slide += 1
            out.append(f"## 第 {slide} 頁")
        elif m.group(3) is not None:
            row = [plain(c) for c in re.findall(r"<table:table-cell\b[^>]*?(?:/>|>(.*?)</table:table-cell>)", m.group(3), re.S)]
            if any(row):
                out.append("\t".join(row[:512]).rstrip())
        else:
            t = plain(m.group(5))
            if t:
                out.append(("# " if m.group(4) == "h" else "") + t)
    return "\n".join(out)


def html_plain(t):
    t = re.sub(r"(?is)<(script|style|head)\b.*?</\1>", " ", t)
    t = re.sub(r"(?i)<h[1-6]\b[^>]*>", "\n# ", t)
    t = re.sub(r"(?i)<br\s*/?>|</(p|div|li|tr|h[1-6]|blockquote|section)>", "\n", t)
    return re.sub(r"\n\s*\n+", "\n", html.unescape(re.sub(r"<[^>]+>", "", t))).strip()


def epub_text(z):
    """電子書：照書脊（spine）的順序讀每一章。"""
    names = set(z.namelist())
    root = re.search(r'full-path="([^"]+)"', _member(z, "META-INF/container.xml")) if "META-INF/container.xml" in names else None
    opf = root.group(1) if root and root.group(1) in names else None
    if not opf:
        raise ValueError("這本電子書的目錄不完整，讀不出來")
    xml, base = _member(z, opf), opf.rsplit("/", 1)[0] + "/" if "/" in opf else ""
    items = {}
    for attrs in re.findall(r"<(?:opf:)?item\s([^>]*?)/?>", xml):
        i, h = re.search(r'\bid="([^"]*)"', attrs), re.search(r'\bhref="([^"]*)"', attrs)
        if i and h:
            items[i.group(1)] = _norm(base + _unxml(h.group(1)))
    order = [items.get(x) for x in re.findall(r'<(?:opf:)?itemref\s[^>]*?\bidref="([^"]*)"', xml)]
    return "\n\n".join(t for t in (html_plain(_member(z, n)) for n in order if n in names) if t)


def rtf_text(data):
    """RTF：拿掉控制字與附帶的字型表、圖片，中文字（\\uN與\\'xx）照代碼頁還原。"""
    src = data.decode("latin-1")
    cp = re.search(r"\\ansicpg(\d+)", src)
    enc = f"cp{cp.group(1)}" if cp else "cp950"
    out, raw, stack, skip, uc, drop = [], bytearray(), [], False, 1, 0

    def flush():
        if raw:
            try:
                out.append(raw.decode(enc, "replace"))
            except LookupError:
                out.append(raw.decode("cp950", "replace"))
            raw.clear()
    for m in re.finditer(r"\\'([0-9a-fA-F]{2})|\\([a-zA-Z]+)(-?\d+)? ?|\\([^a-zA-Z])|([{}])|([^\\{}]+)", src):
        hx, word, num, sym, brace, text = m.groups()
        if brace == "{":
            stack.append((skip, uc))
        elif brace == "}":
            flush()
            skip, uc = stack.pop() if stack else (False, 1)
        elif sym == "*" or word in ("fonttbl", "colortbl", "stylesheet", "pict", "info", "themedata", "object", "listtable"):
            skip = True
        elif skip:
            continue
        elif hx:
            if drop:
                drop -= 1
            else:
                raw.append(int(hx, 16))
        elif word == "u" and num:
            flush()
            out.append(chr(int(num) & 0xFFFF))
            drop = uc
        elif word == "uc" and num:
            uc = int(num)
        elif word in ("par", "line", "row") or (sym and sym in "\r\n"):
            flush()
            out.append("\n")
        elif word in ("tab", "cell"):
            flush()
            out.append("\t")
        elif sym and sym in "\\{}":
            raw.extend(sym.encode())
        elif text:
            text = text.replace("\r", "").replace("\n", "")
            cut, drop = min(drop, len(text)), max(0, drop - len(text))
            raw.extend(text[cut:].encode("latin-1"))
    flush()
    return "".join(out).encode("utf-16", "surrogatepass").decode("utf-16", "replace")


def eml_text(data):
    """電子郵件：寄件人、主旨、日期與內文；附件只列檔名，不往裡面拆。"""
    msg = email.message_from_bytes(data, policy=email.policy.default)
    out = [f"{zh}：{msg[k]}" for k, zh in (("subject", "主旨"), ("from", "寄件人"), ("to", "收件人"), ("date", "日期")) if msg[k]]
    body = msg.get_body(("plain", "html"))
    if body is not None:
        t = body.get_content()
        out += ["", html_plain(t) if body.get_content_subtype() == "html" else t]
    names = [a.get_filename() for a in msg.iter_attachments() if a.get_filename()]
    return "\n".join(out + ([f"附件：{'、'.join(names)}"] if names else []))


def ipynb_text(data):
    """Jupyter筆記本：只留每一格的說明與程式，不留執行結果（常是整包圖檔）。"""
    try:
        cells = json.loads(data.decode("utf-8")).get("cells") or []
    except (ValueError, AttributeError):
        raise ValueError("這份筆記本（.ipynb）的格式不對") from None
    return "\n\n".join(t for t in ("".join(c.get("source") or []) for c in cells if isinstance(c, dict)) if t.strip())


def extract(name, data, limit=MAX_CHARS):
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    pages = None
    if ext == "pdf" or data.startswith(b"%PDF-"):
        text, pages = pdf_text(data, limit)
    elif ext in OFFICE:
        if not data.startswith(b"PK"):
            raise ValueError("檔案內容不是 Office 格式（副檔名對不上）")
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            text = {"docx": docx_text, "xlsx": xlsx_text, "pptx": pptx_text}[ext](z)
    elif ext in ZIPPED:
        if not data.startswith(b"PK"):
            raise ValueError("檔案內容跟副檔名對不上")
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            text = epub_text(z) if ext == "epub" else odf_text(z)
    elif ext == "rtf":
        text = rtf_text(data)
    elif ext == "eml":
        text = eml_text(data)
    elif ext == "ipynb":
        text = ipynb_text(data)
    elif ext in ("doc", "xls", "ppt"):
        raise ValueError("舊版 Office 格式（.doc／.xls／.ppt）讀不了，請另存成 .docx／.xlsx／.pptx")
    elif ext in TEXT_EXT or not ext:
        if b"\x00" in data[:4096] and not data.startswith((b"\xff\xfe", b"\xfe\xff")):
            raise ValueError("這看起來是二進位檔，不是文字")
        text = decode_text(data)
    else:
        raise ValueError(f"不支援 .{ext}：可以附 PDF、Word、Excel、PowerPoint、ODF、EPUB、RTF、電子郵件、純文字與程式碼")
    text = re.sub(r"[ \t]+\n", "\n", text.replace("\r\n", "\n")).strip()
    if not text:
        raise ValueError("檔案裡沒有文字")
    cut = len(text) > limit
    return {"text": text[:limit], "chars": len(text), "truncated": cut, "pages": pages}


def main():
    name = sys.argv[1] if len(sys.argv) > 1 else ""
    limit = int(sys.argv[2]) if len(sys.argv) > 2 else MAX_CHARS
    data = sys.stdin.buffer.read()
    try:
        out = extract(name, data, limit)
    except ValueError as ex:
        out = {"error": str(ex)}
    except Exception as ex:  # noqa: BLE001
        out = {"error": f"讀不出這個檔案（{type(ex).__name__}），檔案可能損毀"}
    # 直接寫 UTF-8 位元組：Windows 的標準輸出預設是 cp1252，寫中文會丟 UnicodeEncodeError
    sys.stdout.buffer.write(json.dumps(out, ensure_ascii=False).encode("utf-8"))


if __name__ == "__main__":
    main()
