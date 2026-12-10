#!/usr/bin/env python3
"""登錄檔讀不到時不准用預設值蓋掉（存放區與欄位會整份不見）：
  1. 檔案不存在：建一份預設
  2. 暫時讀不到（被鎖）：報錯，檔案原封不動
  3. 內容損壞：另存一份 .corrupt-* 再重建，原內容留得下來
跑法：python3 test_registry.py
"""
import builtins
import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
os.environ["XCONSOLE_HOME"] = tempfile.mkdtemp(prefix="xc-reg-")
sys.path.insert(0, HERE)
import xconsole_agent as A  # noqa: E402

OK = True


def case(name, good, detail=""):
    global OK
    OK &= bool(good)
    print(f"[{'通過' if good else '失敗'}] {name}" + (f"（{detail}）" if detail != "" and not good else ""))


if os.path.exists(A.REGISTRY):
    os.remove(A.REGISTRY)
reg = A.registry()
case("檔案不存在時建一份預設", os.path.exists(A.REGISTRY) and isinstance(reg.get("slots"), list))

mine = {"machine": {"gguf_root": "E:\\models\\gguf", "memory_model": "discrete"}, "slots": [{"id": "s1"}]}
A.save_json(A.REGISTRY, mine)
real_load = A.load_json
A.load_json = lambda path, default: default
real_open = builtins.open


def locked_open(path, *a, **k):
    if os.path.abspath(str(path)) == os.path.abspath(A.REGISTRY) and "w" not in (a[0] if a else k.get("mode", "r")):
        raise PermissionError(32, "being used by another process")
    return real_open(path, *a, **k)


A.open = locked_open
try:
    A.registry()
    case("暫時讀不到時報錯", False, "沒有報錯")
except RuntimeError:
    case("暫時讀不到時報錯", True)
finally:
    del A.open
case("暫時讀不到時檔案原封不動", real_load(A.REGISTRY, None) == mine)

with open(A.REGISTRY, "w", encoding="utf-8") as fh:
    fh.write('{"machine": {"gguf_root": "E:\\\\models')
reg = A.registry()
A.load_json = real_load
bak = [f for f in os.listdir(os.path.dirname(A.REGISTRY)) if f.startswith("registry.json.corrupt-")]
case("內容損壞時另存備份", len(bak) == 1, bak)
case("備份保有原內容", bak and "E:" in open(os.path.join(os.path.dirname(A.REGISTRY), bak[0]), encoding="utf-8").read())
case("內容損壞時重建可用的登錄檔", isinstance(reg.get("slots"), list) and json.load(open(A.REGISTRY, encoding="utf-8")))

print("全部通過" if OK else "有失敗")
sys.exit(0 if OK else 1)
