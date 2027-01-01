#!/usr/bin/env python3
"""語音執行端（voice_runner.py）的測試：不需要模型。
切句、字幕分列、說話者歸屬、倉頡碼、長檔切點、WAV標示、解碼與轉檔、檔案格式防護。
跑法：python3 console/test_voice_runner.py（要聲音套件的段落，沒裝numpy與av就跳過；CI照voice_requirements.json裝好再跑）
"""
import importlib.util
import json
import os
import struct
import sys
import tempfile
import wave

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import voice_runner as v  # noqa: E402

FAIL = []


def check(name, ok, info=""):
    print(("  ok  " if ok else "FAIL  ") + name + ("" if ok or not info else f"　{info}"))
    if not ok:
        FAIL.append(name)


def raises(code, fn, *a):
    try:
        fn(*a)
    except v.Fail as ex:
        return ex.code == code
    return False


print("── 切句")
p = v.split_text("今天開會。第一件事，網路設備要換！\n\n第二件事。")
check("照句號與換行切，標點留在句尾", [s for s, _ in p] == ["今天開會。", "第一件事，網路設備要換！", "第二件事。"], p)
check("換行停得比句號久", p[1][1] > p[0][1] > 0)
long = "這是一段很長而且沒有句號的文字，" * 12
p = v.split_text(long, 40)
check("太長才照逗號切，每段不超過上限", len(p) > 1 and all(v.text_width(s) <= 40 for s, _ in p), [len(s) for s, _ in p])
check("切完接回去一個字都不少", "".join(s for s, _ in p) == long)
check("完全沒有標點也切得開", all(v.text_width(s) <= 40 for s, _ in v.split_text("字" * 130, 40)) and len(v.split_text("字" * 130, 40)) == 4)
check("3.14與1,800不從中間切", [s for s, _ in v.split_text("圓周率是3.14，共1,800元。", 60)] == ["圓周率是3.14，共1,800元。"])
check("英文照句點切", [s for s, _ in v.split_text("Hello there. How are you?")] == ["Hello there.", "How are you?"])
check("引號跟著句子走", v.split_text("他說：「好。」然後走了。")[0][0] == "他說：「好。」", v.split_text("他說：「好。」然後走了。"))
check("只有標點與空白的行不念", v.split_text("——\n  \n。。。\n") == [])

print("── 說話者")
masks = [1] * 50 + [0] * 5 + [2] * 50
check("誰說最多就是誰", v.pick_speaker(masks, 0.08, 0, 2) == 0 and v.pick_speaker(masks, 0.08, 5, 7) == 1)
check("落在空檔時往前後找", v.pick_speaker(masks, 0.08, 4.1, 4.2) == 0)
check("真的沒有人說話回None", v.pick_speaker([0] * 100, 0.08, 1, 2) is None)
check("兩個人同時說話算說得多的那個", v.pick_speaker([3] * 10 + [1] * 10, 0.08, 0, 1.6) == 0)
w = [{"start": i * .5, "end": i * .5 + .4, "word": "字", "sp": s} for i, s in enumerate([0, 0, 1, 0, 0, None, 1, 1, 1])]
v.smooth_speakers(w)
check("夾在中間的一小段併回去、沒標到的跟前一個", [x["sp"] for x in w] == [0, 0, 0, 0, 0, 0, 1, 1, 1], [x["sp"] for x in w])

print("── 字幕分列")


def ws(text, sp=None, t=0.0, d=0.2):
    return [{"start": t + i * d, "end": t + (i + 1) * d, "word": c, "sp": sp} for i, c in enumerate(text)]


r = v.build_rows(ws("早安各位。今天開會。"))
check("句號換列、時間接得上", [x["text"] for x in r] == ["早安各位。", "今天開會。"] and r[0]["start"] == 0 and r[1]["start"] >= r[0]["end"] - .01, r)
r = v.build_rows(ws("我先說", 4) + ws("換我說", 2, 0.6))
t = [{"text": "先看業績，", "speaker": 1}, {"text": "再看客服，", "speaker": 1}, {"text": "好，", "speaker": 2}]
v.close_turns(t)
check("一個人講完的逗號改句號，話還沒講完的不動", [x["text"] for x in t] == ["先看業績，", "再看客服。", "好。"], t)
check("換人就換列，照開口順序編成1、2", v.renumber(r) == 2 and [x["speaker"] for x in r] == [1, 2], r)
r = v.build_rows(ws("字" * 70))
check("一直沒標點也不會出現超長字幕", all(v.text_width(x["text"]) <= 26 for x in r) and "".join(x["text"] for x in r) == "字" * 70)
r = v.build_rows(ws("停頓") + ws("之後", t=5))
check("停頓久了換列", len(r) == 2)
check("沒有分辨說話者時不帶編號", "speaker" not in r[0])

check("半形標點換全形，數字與英文裡的不動", v.tidy_zh("早安,大家好!共1,800元,OK, go") == "早安，大家好！共1,800元，OK, go", v.tidy_zh("早安,大家好!共1,800元,OK, go"))

print("── 倉頡碼")
with tempfile.TemporaryDirectory() as d:
    f = os.path.join(d, "cj.json")
    with open(f, "w", encoding="utf-8") as fh:
        json.dump(["日\ta", "曰\ta", "月\tb"], fh, ensure_ascii=False)
    cj = v.Cangjie(f)
    check("一個字換成一串碼，同碼的第二個字加編號", cj("日曰月") == "[cj_a][cj_.][cj_a][cj_1][cj_.][cj_b][cj_.]", cj("日曰月"))
    check("英數與標點不動、查不到的字照舊", cj("A1，龘") == "A1，龘")

print("── WAV標示")
if not importlib.util.find_spec("numpy"):
    print("  跳過：沒有numpy")
else:
    import numpy as np
    with tempfile.TemporaryDirectory() as d:
        f = os.path.join(d, "a.wav")
        x = v.Wav(f, 24000, 1, v.AI_NOTE)
        x.put(np.sin(np.arange(24000) * 0.06) * 0.5)
        x.silence(0.5)
        x.close()
        raw = open(f, "rb").read()
        with wave.open(f) as r:
            n = r.getnframes()
        check("標了AI合成、標準播放器照樣讀得到", "AI合成".encode() in raw and n == 36000 and struct.unpack("<I", raw[4:8])[0] == len(raw) - 8, n)

        pcm = np.ones(16000 * 700, dtype=np.int16) * 3000
        pcm[16000 * 310:16000 * 312] = 0
        c = v.cut_points(pcm, 16000)
        check("長檔切在安靜的地方", len(c) == 4 or len(c) == 3 and 310 <= c[1] / 16000 <= 312, [x / 16000 for x in c])
        check("短檔不切", v.cut_points(pcm[:16000 * 100], 16000) == [0, 16000 * 100])
        check("切點從頭到尾、遞增", c[0] == 0 and c[-1] == len(pcm) and c == sorted(c))

        quiet = np.zeros(24000 * 8, np.float32)
        check("參考聲音全是靜音會說", raises("ref_silent", v.trim_ref, quiet, 24000))
        short = quiet.copy()
        short[24000:24000 * 2] = 0.3
        check("參考聲音太短會說", raises("ref_short", v.trim_ref, short, 24000))
        ok = np.concatenate([quiet[:24000 * 2], np.sin(np.arange(24000 * 5) * .05).astype(np.float32) * .2, quiet[:24000 * 2]])
        t = v.trim_ref(ok, 24000)
        check("頭尾靜音去掉、音量拉平", 4.9 < len(t) / 24000 < 5.3 and .85 < float(np.abs(t).max()) < .95, len(t) / 24000)

        if not importlib.util.find_spec("av"):
            print("  跳過：沒有av")
        else:
            print("── 解碼與轉檔")
            m = os.path.join(d, "a.mp3")
            v.to_mp3(f, m, 96, v.AI_NOTE)
            import av
            with av.open(m) as c:
                check("MP3也標了AI合成", "AI合成" in str(c.metadata), dict(c.metadata))
            st = os.path.join(d, "s.wav")
            x = v.Wav(st, 44100, 2)
            x.put(np.stack([np.sin(np.arange(44100) * .05) * .4, np.zeros(44100)], axis=1))
            x.close()
            v.to_mp3(st, st + ".mp3", 192)
            n = v.decode(st + ".mp3", "mp3", os.path.join(d, "s.raw"), 44100, 2, 60)
            check("192 kbps立體聲編得出來，結尾沒有少掉", n >= 44100, n)
            lr = np.abs(v.raw_view(os.path.join(d, "s.raw"), 2).astype(float)).mean(axis=0)
            check("立體聲轉MP3，左右聲道沒有混在一起", lr[0] > 2000 and lr[1] < 100, lr)
            n = v.decode(m, "mp3", os.path.join(d, "o.raw"), 16000, 1, 60)
            check("轉出去再解回來長度一樣", abs(n / 16000 - 1.5) < .1, n / 16000)
            n = v.decode(f, "wav", os.path.join(d, "o2.raw"), 44100, 2, 60)
            check("單聲道解成立體聲", v.raw_view(os.path.join(d, "o2.raw"), 2).shape == (n, 2))
            check("超過長度上限會擋", raises("too_long", v.decode, f, "wav", os.path.join(d, "o3.raw"), 16000, 1, 1))
            pl = os.path.join(d, "x.mp4")
            with open(pl, "w", encoding="utf-8") as fh:
                fh.write("#EXTM3U\n#EXTINF:1,\nfile:///etc/passwd\n")
            check("假裝成影片的播放清單打不開", raises("bad_media", v.decode, pl, "mp4", os.path.join(d, "o4.raw"), 16000, 1, 60))
            check("不認得的副檔名不收", raises("bad_media", v.open_media, pl, "m3u8"))
            s = v.stretch(np.sin(np.arange(24000) * .06).astype(np.float32), 24000, 1.5)
            check("語速1.5倍，長度變三分之二", abs(len(s) / 16000 - 1) < .08, len(s))
    if importlib.util.find_spec("opencc"):
        print("── 繁簡")
        h = v.Hant(["云碩"])
        check("已經是繁體就完全不動", h("云碩科技的總經理在台中，離這裡三公里") == "云碩科技的總經理在台中，離這裡三公里")
        check("有簡體字才轉，台字不變成臺", h("台湾的软件") == "台灣的軟件", h("台湾的软件"))
        check("臺與台統一寫成台，填了正式名稱的照填的", h("臺中跟台北") == "台中跟台北" and v.Hant(["國立臺灣大學"])("在臺北的國立臺灣大學") == "在台北的國立臺灣大學")
        check("填了專有名詞就照原樣", h("云碩的网络").startswith("云碩"), h("云碩的网络"))
        check("給發音字典用的簡體是逐字換、不換詞", v.to_hans("軟體與網路") == "软体与网路", v.to_hans("軟體與網路"))
    if importlib.util.find_spec("janome"):
        check("日文漢字換成讀音", v.kana("今日は東京に行きます") == "きょうはとうきょうにいきます", v.kana("今日は東京に行きます"))

print()
if FAIL:
    print(f"{len(FAIL)}項沒過：" + "、".join(FAIL))
    sys.exit(1)
print("語音執行端測試全部通過")
