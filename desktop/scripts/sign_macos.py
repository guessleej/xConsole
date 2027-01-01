#!/usr/bin/env python3
"""把內附的每個Mach-O檔（Python、動態程式庫、套件的.so）用指定的身分簽章，公證要求每一個都簽過。

打包工具只簽主程式，不會簽資源資料夾裡的執行檔，所以建安裝檔之前先跑這支。
跑法：python3 desktop/scripts/sign_macos.py <資料夾> <簽章身分>     （身分給 - 是本機測試用的臨時簽章）
"""
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ENTITLEMENTS = os.path.join(os.path.dirname(HERE), "src-tauri", "entitlements.plist")
MAGIC = {b"\xcf\xfa\xed\xfe", b"\xce\xfa\xed\xfe", b"\xfe\xed\xfa\xcf", b"\xfe\xed\xfa\xce", b"\xca\xfe\xba\xbe"}


def machos(root):
    """root底下每個Mach-O檔；捷徑不算（指到的檔自己會列出來）。Java的.class開頭也是cafebabe，用副檔名排除。"""
    out = []
    for dp, _, files in os.walk(root):
        for f in files:
            p = os.path.join(dp, f)
            if os.path.islink(p) or f.endswith(".class"):
                continue
            with open(p, "rb") as fh:
                if fh.read(4) in MAGIC:
                    out.append(p)
    return sorted(out, key=lambda p: (-p.count(os.sep), p))


def command(identity, files):
    stamp = [] if identity == "-" else ["--timestamp"]
    return ["codesign", "--force", "--options", "runtime", *stamp, "--entitlements", ENTITLEMENTS, "--sign", identity, *files]


def main(root, identity):
    files = machos(root)
    if not files:
        raise SystemExit(f"{root}裡沒有要簽的檔，路徑可能不對")
    for i in range(0, len(files), 40):
        subprocess.run(command(identity, files[i:i + 40]), check=True)
    subprocess.run(["codesign", "--verify", "--strict", *files], check=True)
    print(f"簽好{len(files)}個檔")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit(__doc__)
    main(sys.argv[1], sys.argv[2])
