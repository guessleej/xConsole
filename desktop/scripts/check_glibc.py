#!/usr/bin/env python3
"""確認Linux桌面版裡的每個ELF檔，在指定的glibc版本上載得起來。

跑法：python3 desktop/scripts/check_glibc.py 2.35 <檔案或資料夾>…
"""
import os
import re
import sys

NEED = re.compile(rb"GLIBC_(\d+)\.(\d+)")


def elves(paths):
    for root in paths:
        for p in [root] if os.path.isfile(root) else (os.path.join(dp, f) for dp, _, fs in os.walk(root) for f in fs):
            if not os.path.islink(p):
                with open(p, "rb") as fh:
                    if fh.read(4) == b"\x7fELF":
                        yield p


def newest(path):
    """這個檔最高要哪一版glibc，(2, 35)這種；沒有用到回(0, 0)。"""
    with open(path, "rb") as fh:
        return max(((int(a), int(b)) for a, b in NEED.findall(fh.read())), default=(0, 0))


def main(limit, paths):
    top = tuple(map(int, limit.split(".")))
    files = list(elves(paths))
    if not files:
        raise SystemExit("沒有找到任何ELF檔，路徑可能不對")
    bad = [(p, v) for p, v in ((p, newest(p)) for p in files) if v > top]
    for p, v in bad:
        print(f"{p} 要glibc {v[0]}.{v[1]}")
    if bad:
        raise SystemExit(f"有{len(bad)}個檔在glibc {limit}的系統上載不起來")
    print(f"{len(files)}個檔都能在glibc {limit}上執行")


if __name__ == "__main__":
    if len(sys.argv) < 3:
        raise SystemExit(__doc__)
    main(sys.argv[1], sys.argv[2:])
