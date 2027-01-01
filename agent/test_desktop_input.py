#!/usr/bin/env python3
"""操作電腦（代理端）的自我檢查，不動真的滑鼠鍵盤：
- 座標換算：截圖縮小、Mac高解析度螢幕（邏輯點數≠像素）、四個角落都不會點到螢幕外
- 讓開使用者：最後一次輸入是人按的才停、是自己剛送的不算、停滿3秒才繼續
- 用名稱開程式：只從已安裝的清單挑，對不到列出相近的，不把名稱當指令
跑法：python3 test_desktop_input.py
"""
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
os.environ["XCONSOLE_HOME"] = tempfile.mkdtemp(prefix="xc-deskin-")
sys.path.insert(0, HERE)
import xconsole_agent as A  # noqa: E402

OK = True


def check(name, good, detail=""):
    global OK
    OK &= bool(good)
    print(f"[{'通過' if good else '失敗'}] {name}" + (f"（{detail}）" if detail != "" and not good else ""))


def main():
    # ---- 座標：截圖一律縮到1280寬，滑鼠事件用的是邏輯點數
    f = A.desktop_to_screen
    check("1:1時原樣", f(0, 1280, 1280) == 0 and f(700, 1280, 1280) == 700)
    check("2560寬的螢幕、1280的截圖", f(640, 1280, 2560) in (1280, 1281))
    for shot, screen, what in ((1280, 1512, "MacBook Pro 14吋（3024像素，滑鼠座標1512點）"), (1280, 1728, "16吋"), (1280, 1470, "Air 13吋"),
                               (1280, 2560, "外接4K以2560點顯示"), (1024, 1024, "小螢幕")):
        worst = max(abs(f(v, shot, screen) + 0.5 - (v + 0.5) * screen / shot) for v in range(shot))
        check(f"{what}：每個位置誤差不到1點", worst <= 1.0, worst)
        check("  最右邊那一格還在螢幕裡", 0 <= f(shot - 1, shot, screen) < screen, f(shot - 1, shot, screen))
    check("沒給座標（捲動可以不帶位置）", f(None, 1280, 1512) is None)
    sent = []
    real = {k: getattr(A, k) for k in ("_win_act", "_mac_act", "_linux_act", "desktop_input_age")}
    for k in ("_win_act", "_mac_act", "_linux_act"):
        setattr(A, k, lambda a, x, y, x2, y2, *rest: sent.append((a, x, y, x2, y2)))
    try:
        A.desktop_input_age = lambda: 99.0
        code, _ = A.desktop_act_direct({"action": "click", "x": 1279, "y": 826, "width": 1280, "height": 827, "screen_w": 1512, "screen_h": 977})
        check("高解析度螢幕點右下角：換算後不超出", code == 200 and sent[-1][1:3] == (1511, 976), sent)

        # ---- 讓開使用者
        A.desktop_input_age = lambda: 0.4
        A.DESK_OWN["at"] = A.time.monotonic() - 30
        n = len(sent)
        code, out = A.desktop_act_direct({"action": "click", "x": 1, "y": 1, "width": 10, "height": 10, "screen_w": 10, "screen_h": 10})
        check("使用者0.4秒前動過：不動手，回還要等多久", code == 409 and out.get("user_active") and 2 < out["wait"] <= 3 and len(sent) == n, out)
        A.DESK_OWN["at"] = A.time.monotonic() - 0.4
        code, out = A.desktop_act_direct({"action": "click", "x": 1, "y": 1, "width": 10, "height": 10, "screen_w": 10, "screen_h": 10})
        check("那次輸入是自己剛送的：照做", code == 200 and len(sent) == n + 1, out)
        A.desktop_input_age = lambda: 3.2
        A.DESK_OWN["at"] = A.time.monotonic() - 30
        check("停手超過3秒：繼續", A.desktop_act_direct({"action": "click", "x": 1, "y": 1, "width": 10, "height": 10, "screen_w": 10, "screen_h": 10})[0] == 200)
        A.desktop_input_age = lambda: None
        check("這台讀不到最後輸入時間：不擋（照舊每一步由人核准）", A.desktop_quiet_left() == 0)
    finally:
        for k, v in real.items():
            setattr(A, k, v)
    age = A.desktop_input_age()
    check("這台實際讀得到最後輸入時間，或誠實回None", age is None or (isinstance(age, float) and age >= 0), age)

    # ---- 用名稱開程式
    apps = [("Microsoft Edge", "edge"), ("Google Chrome", "chrome"), ("Notes", "notes"), ("Notability", "nota"), ("記事本", "notepad"),
            ("Visual Studio Code", "code")]
    pick = lambda q: A.desktop_match_app(q, apps)  # noqa: E731
    check("名稱完全一樣", pick("google chrome")[0] == ("Google Chrome", "chrome"))
    check("只寫一部分、只有一個符合", pick("studio code")[0] == ("Visual Studio Code", "code"))
    got, near = pick("not")
    check("好幾個都符合：不亂開，列出來讓模型選", got is None and "Notes" in near and "Notability" in near, (got, near))
    check("沒有的程式：不開", pick("rm -rf /")[0] is None and pick("")[0] is None)
    check("常見的中文說法", A.desktop_match_app("計算機", [("Calculator", "calc")])[0] == ("Calculator", "calc"))
    act, err = A.desktop_check_action({"action": "open_app", "app": "Notes"}, 10, 10)
    check("open_app是合格的動作", err is None and act["app"] == "Notes", err)
    for bad in ("", "x" * 100, "a\nb", "a\x00b"):
        check(f"名稱不合格擋下{bad[:6]!r}", A.desktop_check_action({"action": "open_app", "app": bad}, 10, 10)[1] is not None)

    # ---- 縮圖比對用的BMP解析
    import struct
    px = bytes([10, 20, 30] * 4) + bytes([200, 210, 220] * 4)
    bmp = b"BM" + struct.pack("<IHHI", 54 + 24, 0, 0, 54) + struct.pack("<IiiHHIIiiII", 40, 4, 2, 1, 24, 0, 24, 0, 0, 0, 0) + px
    g = A._bmp_gray(bmp)
    check("BMP轉灰階：上下順序正確（BMP由下往上存）", len(g) == 8 and g[0] > g[7], list(g))
    print("全部通過" if OK else "有項目失敗")
    sys.exit(0 if OK else 1)


if __name__ == "__main__":
    main()
