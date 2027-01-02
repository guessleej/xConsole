#!/usr/bin/env python3
"""背景指令與整棵收掉（代理端）的自我檢查：開跑、查進度、自己結束、按停止、同時幾個的上限，
以及一般指令留下的背景程式、子行程的子行程，停止時都要跟著結束。
跑法：python3 test_agent_bg.py（只用標準函式庫，Linux／macOS／Windows 都能跑）
"""
import os
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
os.environ["XCONSOLE_HOME"] = tempfile.mkdtemp(prefix="xc-bg-")
os.environ["HOME"] = os.environ["USERPROFILE"] = os.environ["XCONSOLE_HOME"]
sys.path.insert(0, HERE)
import xconsole_agent as A  # noqa: E402

OK = True
WIN = os.name == "nt"


def check(name, good, detail=""):
    global OK
    OK &= bool(good)
    print(f"[{'通過' if good else '失敗'}] {name}" + (f"（{detail}）" if detail != "" and not good else ""))


def py(script):
    """用這支 Python 跑一個腳本檔的指令（PowerShell 要加呼叫運算子）。"""
    return f'{"& " if WIN else ""}"{sys.executable}" {script}'


def wait(fn, sec=15):
    end = time.time() + sec
    while time.time() < end:
        if fn():
            return True
        time.sleep(0.1)
    return False


def main():
    check("沒打開Agent模式：背景指令回403", A.agent_bg_start("w", "echo hi", "t1")[0] == 403)
    A.save_machine({"memory_model": "discrete", "agent_enabled": True})
    A.agent_folder_create("w")
    root = A.agent_folder("w")

    def put(name, text):
        with open(os.path.join(root, name), "w", encoding="utf-8") as fh:
            fh.write(text)

    def beats(name):
        try:
            return os.path.getsize(os.path.join(root, name))
        except OSError:
            return 0

    def still(name):
        """檔案還在變長＝那支程式還活著"""
        a = beats(name)
        time.sleep(0.8)
        return beats(name) > a
    beat = "import sys, time\nwhile True:\n    open(sys.argv[1], 'a').write('.')\n    time.sleep(0.1)\n"
    put("beat.py", beat)
    put("count.py", "import time\nfor i in range(1, 4):\n    print('第', i, flush=True)\n    time.sleep(0.3)\n")
    put("parent.py", "import subprocess, sys, time\n"
        "subprocess.Popen([sys.executable, 'beat.py', 'child.txt'])\n"
        "open('ready.txt', 'w').write('1')\ntime.sleep(60)\n")
    put("escape.py", "import subprocess, sys, time\n"
        "kw = {} if sys.platform == 'win32' else {'start_new_session': True}\n"
        "subprocess.Popen([sys.executable, 'beat.py', 'escaped.txt'], **kw)\ntime.sleep(60)\n")
    put("leave.py", "import subprocess, sys\n"
        "subprocess.Popen([sys.executable, 'beat.py', 'left.txt'], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,\n"
        "                 stderr=subprocess.DEVNULL)\nprint('走了')\n")

    # ---- 開跑、查進度、自己結束
    code, out = A.agent_bg_start("w", py("count.py"), "t1")
    bid = out.get("id")
    check("背景指令馬上回編號，不等它跑完", code == 200 and bid, out)
    code, st = A.agent_bg_status(bid, 10)
    check("查進度：等到結束，拿得到輸出與結束碼", code == 200 and st["state"] == "exited" and st["code"] == 0 and "第 3" in st["output"], st)
    check("沒有這個編號回404", A.agent_bg_status("0" * 8)[0] == 404)
    check("空的指令擋下", A.agent_bg_start("w", " ", "t1")[0] == 400)
    check("沒有的資料夾擋下", A.agent_bg_start("沒有", "echo hi", "t1")[0] in (400, 404))

    # ---- 按停止：連子行程一起收
    _, out = A.agent_bg_start("w", py("parent.py"), "t1")
    check("子行程跑起來了", wait(lambda: beats("child.txt") > 2))
    _, st = A.agent_bg_status(out["id"])
    check("還在跑的狀態是running", st["state"] == "running", st)
    A.agent_bg_stop(out["id"])
    check("停掉之後子行程也不在了", not still("child.txt"))
    check("  狀態是stopped", A.agent_bg_status(out["id"])[1]["state"] == "stopped")
    _, out = A.agent_bg_start("w", py("escape.py"), "t1")
    check("自己另開行程群組的子行程跑起來了", wait(lambda: beats("escaped.txt") > 2))
    A.agent_bg_stop(out["id"])
    check("  也收得掉", not still("escaped.txt"))

    # ---- 一般指令結束了、留下背景程式：說出來，停止任務時收掉；別的任務停止不影響
    code, out = A.agent_exec("w", py("leave.py"), 30, tag="t1")
    check("一般指令留下還在跑的程式：結果裡說明", code == 200 and out.get("left_running") is True, out)
    wait(lambda: beats("left.txt") > 2)
    A.agent_exec_cancel("別的任務")
    check("別的任務按停止，不動這個任務的程式", still("left.txt"))
    A.agent_exec_cancel("t1")
    check("這個任務按停止：留下的程式一起結束", not still("left.txt"))
    code, out = A.agent_exec("w", "echo hi", 30, tag="t1")
    check("沒有留下程式的不標", code == 200 and not out.get("left_running"), out)

    # ---- 同時幾個的上限；時間上限
    ids = [A.agent_bg_start("w", py("beat.py m%d.txt" % i), "t2")[1].get("id") for i in range(A.AGENT_BG_MAX)]
    code, out = A.agent_bg_start("w", py("beat.py more.txt"), "t2")
    check(f"同時最多{A.AGENT_BG_MAX}個，再開就擋並說明", all(ids) and code == 409 and "停" in out["error"], out)
    wait(lambda: beats("m0.txt") > 2)
    killed = A.agent_exec_cancel("t2")[1]["killed"]
    check("停止任務：背景的全部收掉", killed == A.AGENT_BG_MAX and not still("m0.txt"), killed)
    real = A.AGENT_BG_SEC
    A.AGENT_BG_SEC = 1
    try:
        _, out = A.agent_bg_start("w", py("beat.py long.txt"), "t3")
        check("超過時間上限會自己收掉並標明", wait(lambda: A.agent_bg_status(out["id"])[1]["state"] == "timeout", 20))
    finally:
        A.AGENT_BG_SEC = real
    check("沒指定任務＝全部收掉（更新代理前）", A.agent_exec_cancel()[0] == 200 and not A.AGENT_TREES)

    # ---- 停用中的機器仍然停得了
    for p in ("/agent/exec/cancel", "/agent/exec/stop", "/agent/browser/close"):
        check(f"機器被停用時仍可呼叫{p}", bool(A.DISABLED_OK.fullmatch(p)))
    check("  但不能開新的", not A.DISABLED_OK.fullmatch("/agent/exec/start") and not A.DISABLED_OK.fullmatch("/agent/browser/open"))
    print("全部通過" if OK else "有項目失敗")
    sys.exit(0 if OK else 1)


if __name__ == "__main__":
    main()
