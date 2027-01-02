#!/usr/bin/env python3
"""桌面版打包腳本的自我檢查：免安裝版的內容、檔名不會被裝出去的舊版當成更新檔、要簽章的檔挑得齊、glibc版本讀得對。
跑法：python3 test/test_desktop_pack.py
"""
import json
import os
import re
import sys
import tempfile
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [os.path.join(ROOT, "desktop", "scripts"), os.path.join(ROOT, "console")]
import check_glibc  # noqa: E402
import pack_portable  # noqa: E402
import sign_macos  # noqa: E402
import updater  # noqa: E402

OK = True
TMP = tempfile.mkdtemp(prefix="xc-pack-")


def check(name, cond, detail=""):
    global OK
    print(f"[{'通過' if cond else '失敗'}] {name}" + (f"：{detail}" if detail and not cond else ""))
    OK = OK and bool(cond)


def write(rel, data):
    p = os.path.join(TMP, rel)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "wb") as fh:
        fh.write(data)
    return p


def text(*rel):
    with open(os.path.join(ROOT, *rel), encoding="utf-8") as fh:
        return fh.read()


exe = write("x.exe", b"MZ")
write("payload/app/console/a.py", b"1")
write("payload/python/python.exe", b"MZ")
made = pack_portable.pack(exe, os.path.join(TMP, "payload"), os.path.join(TMP, "out"), "x64", "2099.1.1")
names = zipfile.ZipFile(made).namelist()
check("免安裝版：執行檔、標記檔與內附的程式都在同一個資料夾裡", set(names) == {f"xConsole_2099.1.1/{n}" for n in
      ("xConsole.exe", "portable.txt", "payload/app/console/a.py", "payload/python/python.exe")}, names)
rs = text("desktop", "src-tauri", "src", "main.rs")
check("  啟動程式認的標記檔是同一個", f'PORTABLE_MARK: &str = "{pack_portable.MARK}"' in rs)

# 裝出去的每一版用過的比對方式：新檔名被認成更新檔的話，會讓一般版下載到錯的東西
OLD = (r"xConsole_[\d.]+_(x64|arm64)-setup\.exe", r"xConsole_[\d.]+_arm64-setup\.exe", r"xConsole_[\d.]+_x64-setup\.exe",
       r"xConsole_[\d.]+_windows-arm64-setup\.exe", r"xConsole_[\d.]+_(aarch64|x64)\.dmg", r"xConsole_[\d.]+_(aarch64|amd64)\.AppImage",
       r"xConsole_[\d.]+_(arm64|amd64)\.deb")
new = [os.path.basename(made)] + [f"xConsole_2099.1.1_windows-{a}-offline.exe" for a in ("x64", "arm64")]
check("新檔名不會被裝出去的版本當成更新檔", not [(n, o) for n in new for o in OLD if re.fullmatch(o, n)])
saved = os.name
try:
    os.environ["XCONSOLE_PORTABLE"] = "1"
    updater.os.name = "nt"
    pat = updater.installer_pattern()
finally:
    updater.os.name = saved
    os.environ.pop("XCONSOLE_PORTABLE", None)
check("免安裝版檢查更新時，找的是免安裝版的壓縮檔", any(re.fullmatch(pat, f"xConsole_2099.1.1_windows-{a}-portable.zip") for a in ("x64", "arm64")), pat)

write("app/bin/python3", b"\xcf\xfa\xed\xfe....")
write("app/lib/deep/er/a.so", b"\xca\xfe\xba\xbe....")
write("app/lib/A.class", b"\xca\xfe\xba\xbe....")
write("app/lib/a.py", b"print()")
got = [os.path.relpath(p, os.path.join(TMP, "app")).replace(os.sep, "/") for p in sign_macos.machos(os.path.join(TMP, "app"))]
check("簽章：執行檔與程式庫都挑到，裡層先簽", got == ["lib/deep/er/a.so", "bin/python3"], got)
cmd = sign_macos.command("Developer ID Application: X", ["a"])
check("  開強化執行並蓋時間戳記", "runtime" in cmd and "--timestamp" in cmd and os.path.isfile(sign_macos.ENTITLEMENTS))

elf = write("linux/a", b"\x7fELF\0GLIBC_2.17\0GLIBC_2.35\0")
check("glibc：讀得出最高要哪一版", check_glibc.newest(elf) == (2, 35))
check_glibc.main("2.35", [elf])
try:
    check_glibc.main("2.31", [elf])
    check("  太新的擋下來", False)
except SystemExit as ex:
    check("  太新的擋下來", "載不起來" in str(ex))

conf = json.loads(text("desktop", "src-tauri", "tauri.offline.conf.json"))
check("不能上網用的安裝檔把WebView2包進去", conf["bundle"]["windows"]["webviewInstallMode"]["type"] == "offlineInstaller")
wf = text(".github", "workflows", "desktop.yml")
check("  包進去的那一份要核對微軟的簽章", "O=Microsoft Corporation" in wf and "Get-AuthenticodeSignature" in wf)
check("憑證只從secrets來，沒有寫死在流程裡", all(f"secrets.{n}" in wf for n in ("APPLE_SIGN_P12_BASE64", "APPLE_SIGN_P12_PASSWORD", "APPLE_NOTARY_KEY_BASE64")))
check("公開的下載不含企業版", "Enterprise" not in wf and "企業版" not in text("desktop", "scripts", "prepare_payload.py"))
print("\n全部通過" if OK else "\n有項目失敗")
sys.exit(0 if OK else 1)
