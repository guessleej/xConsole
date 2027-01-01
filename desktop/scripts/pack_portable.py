#!/usr/bin/env python3
"""Windows免安裝版：把執行檔、內附的Python與程式裝進一個壓縮檔，解壓縮就能用，資料放在同一個資料夾的data。

跑法（先建好安裝檔）：python desktop/scripts/pack_portable.py <執行檔> <輸出資料夾> <x64|arm64>
"""
import os
import sys
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
# 啟動程式看到這個檔，就把資料放在旁邊而不是使用者資料夾（desktop/src-tauri/src/main.rs的PORTABLE_MARK）
MARK = "portable.txt"
NOTE = """xConsole免安裝版

1. 先把整個壓縮檔解壓縮，放到有足夠空間、寫得進去的資料夾，再打開xConsole.exe。
2. 對話、設定與下載的模型都放在旁邊的data資料夾；整個資料夾可以搬到別的磁碟或別台電腦。
3. 換新版：結束xConsole，下載新版解壓縮到新的資料夾，再把舊的data資料夾整個搬過去。
4. 這台要有Microsoft Edge WebView2（Windows 11都有）；沒有的話打開時會告訴你去哪裡裝。
5. 已經用安裝檔裝過xConsole的電腦，兩個不能同時開，先結束另一個。

請不要刪掉這個檔：xConsole靠它認出這是免安裝版。
"""


def pack(exe, payload, out_dir, arch, version):
    if arch not in ("x64", "arm64"):
        raise SystemExit("架構只能是x64或arm64")
    if not os.path.isdir(os.path.join(payload, "app")):
        raise SystemExit("內附的程式還沒準備好，先跑prepare_payload.py")
    os.makedirs(out_dir, exist_ok=True)
    top = f"xConsole_{version}"
    path = os.path.join(out_dir, f"{top}_windows-{arch}-portable.zip")
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        z.write(exe, f"{top}/xConsole.exe")
        z.writestr(f"{top}/{MARK}", ("\ufeff" + NOTE).replace("\n", "\r\n"))
        for dp, dirs, files in os.walk(payload):
            dirs.sort()
            for f in sorted(files):
                p = os.path.join(dp, f)
                z.write(p, f"{top}/payload/{os.path.relpath(p, payload).replace(os.sep, '/')}")
    return path


if __name__ == "__main__":
    if len(sys.argv) != 4:
        raise SystemExit(__doc__)
    with open(os.path.join(ROOT, "VERSION"), encoding="utf-8") as fh:
        made = pack(sys.argv[1], os.path.join(ROOT, "desktop", "build", "payload"), sys.argv[2], sys.argv[3], fh.read().strip())
    print(f"{made}（{os.path.getsize(made) / 1e6:.0f} MB）")
