#!/usr/bin/env python3
"""xconsole-voice-runner：語音功能的執行端，由代理在這台的語音虛擬環境裡啟動。

五件事：asr（聲音轉逐字稿，可分辨說話的人）、tts（文字轉語音）、clone（用參考聲音念文字）、
separate（人聲與伴奏分開）、denoise（去雜音）。全部用處理器就能跑，不需要顯示卡，也不連網路。
跑法：python voice_runner.py <job.json>；進度一行一筆，開頭是「@@XC 」，後面是JSON。
產出寫在job["out"]資料夾：result.json（逐字稿或逐句時間）與聲音檔。
"""
import json
import math
import os
import re
import sys
import time
import unicodedata
import wave

MARK = "xconsole-voice-runner"
VERSION = 1
ASR_SR = 16000
ASR_CHUNK = 300                # 長檔每段約5分鐘：一段轉完就存一次，取消或中斷時已轉好的留著
ASR_CHUNK_SLACK = 60
DEMUCS_SR, DEMUCS_LEN = 44100, int(7.8 * 44100)
DENOISE_SR, DENOISE_LEN, DENOISE_FADE = 48000, 20, 1
CLONE_SR = 24000
CLONE_START, CLONE_STOP = 6561, 6562
CLONE_TOKEN_SAMPLES = 960
CLONE_LAYERS, CLONE_HEADS, CLONE_HEAD_DIM = 30, 16, 64
REF_MIN_SECS, REF_MAX_SECS = 3.0, 15.0
AI_NOTE = "AI合成語音（AI-generated speech）"
SENT_END = "。！？!?；;…"
SOFT_END = "，、,：:"
ZH_HINT = "以下是繁體中文的內容，有標點符號。"
CLOSING = "」』”’）)"
# 檔頭認出來的副檔名對應到解碼器：直接指定格式，不讓它自己猜，播放清單之類會去連別的檔案或網址的格式就進不來
DEMUX = {"wav": "wav", "mp3": "mp3", "flac": "flac", "ogg": "ogg", "mp4": "mov", "webm": "matroska", "avi": "avi"}


class Fail(Exception):
    """可以講清楚原因的失敗：code對應到代理那邊的說明文字。"""
    def __init__(self, code, detail=""):
        super().__init__(detail or code)
        self.code = code


def emit(**kw):
    print("@@XC " + json.dumps(kw, ensure_ascii=False), flush=True)


def write_json(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, ensure_ascii=False)
    os.replace(tmp, path)


# ---------------------------------------------------------------- 文字

def is_cjk(ch):
    return "\u3040" <= ch <= "\u30ff" or "\u3400" <= ch <= "\u9fff" or "\uac00" <= ch <= "\ud7af" or "\uf900" <= ch <= "\ufaff"


def text_width(s):
    """念起來大約多長：中日韓一個字算1，其他字元算0.4。"""
    return sum(1.0 if is_cjk(c) else 0.4 for c in s)


def _cut(s, marks, limit):
    """在marks後面切開，再把太短的接回去，每段不超過limit。"""
    parts, cur = [], ""
    for i, c in enumerate(s):
        cur += c
        nxt = s[i + 1] if i + 1 < len(s) else ""
        # 3.14、1,800這種數字裡的標點不切
        if c in marks and nxt not in marks and not (c in ",.:" and nxt.isdigit()):
            parts.append(cur)
            cur = ""
    if cur:
        parts.append(cur)
    out = []
    for p in parts:
        if out and text_width(out[-1]) + text_width(p) <= limit:
            out[-1] += p
        else:
            out.append(p)
    return out


def split_text(text, limit=60):
    """長文切成一句一句：[(句子, 念完停幾秒)]。先照換行與句號，還太長才照逗號，最後才硬切。"""
    out = []
    for para in re.split(r"\n+", text):
        para = re.sub(r"[ \t\u3000]+", " ", para).strip()
        if not any(c.isalnum() for c in para):
            continue
        sents = []
        whole = re.findall(rf"[^{SENT_END}]*[{SENT_END}]+[{CLOSING}]*|[^{SENT_END}]+$", para)
        for s in (x for w in whole for x in re.split(r"(?<=\.)\s+", w) if x):
            for a in [s] if text_width(s) <= limit else _cut(s, SOFT_END, limit):
                while text_width(a) > limit:
                    n = len(a)
                    while text_width(a[:n]) > limit:
                        n -= 1
                    sp = a.rfind(" ", 1, n)
                    n = sp if sp > n // 2 else n
                    sents.append(a[:n])
                    a = a[n:]
                sents.append(a)
        sents = [s.strip() for s in sents if any(c.isalnum() for c in s)]
        for i, s in enumerate(sents):
            out.append((s, 0.6 if i == len(sents) - 1 else 0.28 if s[-1] in SENT_END + "." else 0.12))
    return out


class Hant:
    """簡體轉繁體（台灣），只在真的有簡體字時才動手。

    模型給的多半已經是繁體；整段硬轉會把「云」「里」「后」「台」這些繁體也用的字改掉，
    所以先看有沒有「只有簡體才用」的字，而且使用者填的專有名詞照原樣還回去。"""

    def __init__(self, keep=()):
        import opencc
        base = os.path.join(os.path.dirname(opencc.__file__), "dictionary", "STCharacters.txt")
        self.cc = opencc.OpenCC("s2tw")
        self.only = set()
        with open(base, encoding="utf-8") as fh:
            for line in fh:
                k, _, v = line.rstrip("\n").partition("\t")
                if k and k not in v.split():
                    self.only.add(k)
        self.keep = [(v.replace("臺", "台"), w) for w in keep if w for v in (self.cc.convert(w), w)]

    def __call__(self, text):
        out = self.cc.convert(text) if any(c in self.only for c in text) else text
        out = out.replace("臺", "台")         # 模型兩種寫法混著給；正式名稱要用「臺」就填在專有名詞
        for bad, good in self.keep:
            out = out.replace(bad, good)
        return out


def to_hans(text):
    """中文語音模型的發音字典以簡體為主：逐字換成簡體，不換詞（軟體不會變成軟件）。"""
    import opencc
    return opencc.OpenCC("t2s").convert(text)


def kana(text):
    """日文漢字換成平假名讀音；其他照舊。"""
    from janome.tokenizer import Tokenizer
    out = []
    for t in Tokenizer().tokenize(text):
        s = t.surface
        if any("\u3400" <= c <= "\u9fff" for c in s) and t.reading not in ("*", ""):
            s = "".join(chr(ord(c) - 0x60) if "ァ" <= c <= "ヶ" else c for c in t.reading)
        out.append(s)
    return "".join(out)


# ---------------------------------------------------------------- 聲音檔讀寫

def open_media(path, ext):
    import av
    fmt = DEMUX.get(ext)
    if not fmt:
        raise Fail("bad_media")
    for f in (fmt, "aac") if fmt == "mp3" else (fmt,):
        try:
            c = av.open(path, format=f, options={"protocol_whitelist": "file"})
        except (av.error.FFmpegError, ValueError):
            continue
        if c.streams.audio:
            return c
        c.close()
        raise Fail("no_audio")
    raise Fail("bad_media")


def media_secs(c):
    st = c.streams.audio[0]
    if st.duration and st.time_base:
        return float(st.duration * st.time_base)
    return float(c.duration) / 1e6 if c.duration else None


def decode(path, ext, raw, sr, channels, max_secs, span=(0, 100), stage="read"):
    """解成int16的raw檔（交錯聲道），回總取樣數。邊解邊寫，長檔不佔記憶體。"""
    import av
    layout = "mono" if channels == 1 else "stereo"
    total, last = 0, 0.0
    with open_media(path, ext) as c, open(raw, "wb") as fh:
        secs = media_secs(c)
        rs = av.AudioResampler(format="s16", layout=layout, rate=sr)

        def put(frames):
            nonlocal total
            for f in frames:
                a = f.to_ndarray()
                total += a.shape[1] // channels
                fh.write(a.tobytes())
        try:
            for frame in c.decode(audio=0):
                frame.pts = None
                put(rs.resample(frame))
                if total > max_secs * sr:
                    raise Fail("too_long")
                if time.time() - last > 1 and secs:
                    last = time.time()
                    emit(stage=stage, pct=round(span[0] + (span[1] - span[0]) * min(1, total / sr / secs), 1))
            put(rs.resample(None))
        except (av.error.EOFError, av.error.InvalidDataError):
            # 尾巴壞掉的錄音：能解的部分照用
            pass
    if total < sr // 10:
        raise Fail("no_audio")
    return total


def raw_view(raw, channels):
    import numpy as np
    a = np.memmap(raw, dtype="<i2", mode="r")
    return a.reshape(-1, channels)


def _info_chunk(note):
    def item(tag, text):
        b = text.encode("utf-8") + b"\0"
        return tag + len(b).to_bytes(4, "little") + b + b"\0" * (len(b) % 2)
    body = b"INFO" + item(b"ICMT", note) + item(b"ISFT", "xConsole")
    return b"LIST" + len(body).to_bytes(4, "little") + body


class Wav:
    """一段一段寫的WAV（16位元）。note有值就在檔尾加標示，播放器與檔案總管看得到。"""

    def __init__(self, path, sr, channels=1, note=""):
        self.path, self.sr, self.ch, self.note, self.n = path, sr, channels, note, 0
        self.w = wave.open(path, "wb")
        self.w.setnchannels(channels)
        self.w.setsampwidth(2)
        self.w.setframerate(sr)

    def put(self, x):
        """x：float32（-1～1），形狀(取樣,)或(取樣, 聲道)。"""
        import numpy as np
        a = np.clip(np.asarray(x, dtype=np.float32) * 32767.0, -32768, 32767).astype("<i2")
        self.w.writeframesraw(a.tobytes())
        self.n += a.shape[0]

    def silence(self, secs):
        n = int(secs * self.sr)
        self.w.writeframesraw(b"\0\0" * n * self.ch)
        self.n += n

    @property
    def secs(self):
        return self.n / self.sr

    def close(self):
        self.w.close()
        if self.note:
            extra = _info_chunk(self.note)
            with open(self.path, "r+b") as fh:
                fh.seek(0, 2)
                fh.write(extra)
                size = fh.tell() - 8
                fh.seek(4)
                fh.write(size.to_bytes(4, "little"))


def to_mp3(wav_path, mp3_path, kbps, note=""):
    import av
    import numpy as np
    with wave.open(wav_path, "rb") as r, av.open(mp3_path, "w", format="mp3") as c:
        sr, ch = r.getframerate(), r.getnchannels()
        layout = "mono" if ch == 1 else "stereo"
        # 固定位元率的立體聲在收尾時會編碼失敗、少掉最後一秒多，平均位元率不會
        st = c.add_stream("libmp3lame", rate=sr, layout=layout, format="s16p", options={"abr": "1"})
        st.codec_context.bit_rate = kbps * 1000
        if note:
            c.metadata["comment"] = note
            c.metadata["encoded_by"] = "xConsole"
        pts = 0
        while b := r.readframes(1152):
            f = av.AudioFrame.from_ndarray(np.ascontiguousarray(np.frombuffer(b, dtype="<i2").reshape(-1, ch).T), format="s16p", layout=layout)
            f.sample_rate, f.pts = sr, pts
            pts += 1152
            c.mux(st.encode(f))
        c.mux(st.encode(None))


def raw_to_mp3(raw, sr, mp3_path, kbps):
    """給網頁播放用的壓縮檔：直接從解好的raw轉，不必再解一次原檔。"""
    tmp = mp3_path + ".wav"
    with wave.open(tmp, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        with open(raw, "rb") as fh:
            while chunk := fh.read(1 << 20):
                w.writeframesraw(chunk)
    to_mp3(tmp, mp3_path, kbps)
    os.remove(tmp)


# ---------------------------------------------------------------- 轉文字

def cut_points(pcm, sr, chunk=ASR_CHUNK, slack=ASR_CHUNK_SLACK):
    """長檔的切點（取樣位置）：在每段長度前後的範圍裡挑最安靜的半秒，不會切在一句話中間。"""
    import numpy as np
    n, pos, cuts = len(pcm), 0, []
    win = sr // 2
    while n - pos > (chunk + slack) * sr:
        lo, hi = pos + (chunk - slack) * sr, pos + (chunk + slack) * sr
        seg = np.asarray(pcm[lo:hi], dtype=np.float32)
        k = len(seg) // win
        e = (seg[:k * win].reshape(k, win) ** 2).mean(axis=1)
        pos = lo + int(e.argmin()) * win + win // 2
        cuts.append(pos)
    return [0, *cuts, n]


class Diarizer:
    """NVIDIA Nemotron 3 Diarization的長錄音用法：一次看30.4秒、往前走27.2秒，最多8個人。

    人的編號要整場一致，靠的是把每個人最清楚的片段留在快取裡，下一段一起看。
    快取的挑法照sherpa-onnx（Apache-2.0）的C++實作改寫；它的Python套件到2.0.4還沒有這個功能。"""
    HOP, FFT, CHUNK, AHEAD = 160, 512, 340 * 8, 40 * 8          # 取樣點；後兩個以10毫秒一格計
    PEOPLE, CACHE, KEEP_FIFO, POP, SUB, DIM = 8, 264, 40, 300, 8, 512

    def __init__(self, model, threads):
        import numpy as np
        import onnxruntime as ort
        so = ort.SessionOptions()
        so.intra_op_num_threads = threads
        so.log_severity_level = 3
        self.sess = ort.InferenceSession(model, so, providers=["CPUExecutionProvider"])
        self.ctx = np.zeros((0, self.DIM), np.float32)
        self.saved = np.zeros((0, self.PEOPLE), np.float32)

    def window(self, pcm, pos, avail, frames):
        import numpy as np
        size = (frames - 1) * self.HOP + self.FFT
        lo = pos - self.FFT // 2
        a, b = max(0, lo), min(pos + avail, lo + size)
        x = np.asarray(pcm[max(0, a - 1):b], dtype=np.float32) / 32768.0
        prev = np.concatenate([[0.0], x[:-1]]).astype(np.float32) if a == 0 else x[:-1]
        cur = x if a == 0 else x[1:]
        out = np.zeros(size, np.float32)
        out[a - lo:a - lo + len(cur)] = cur - np.float32(0.97) * prev
        return out

    def select(self, probs):
        """從候選的格子裡挑264格留著：每個人各有保障名額，挑他獨自說話、最清楚的那幾格。回編號，等於總格數的是空位。"""
        import numpy as np
        n, boost, share = len(probs), math.log(2), self.CACHE // self.PEOPLE - 1
        rest = np.log(np.maximum(0.25, 1 - probs))
        with np.errstate(divide="ignore"):
            sc = np.where(probs > 0.5, np.log(probs) - rest + rest.sum(1, keepdims=True) + boost, -np.inf).T
        for row in sc:
            enough = (row > 0).sum() >= share // 2
            drop = (row <= 0) if enough else np.zeros(n, bool)
            row[np.arange(n) >= self.CACHE] += 0.05
            row[drop] = -np.inf
            top = np.argsort(-row, kind="stable")[:share * 3 // 2]
            row[top] += boost
            row[top[:share * 3 // 4]] += 2 * boost
        flat = np.concatenate([sc, np.full((self.PEOPLE, 1), np.inf)], axis=1).reshape(-1)
        pick = np.argsort(-flat, kind="stable")[:self.CACHE]
        pick = np.sort(pick[flat[pick] > -np.inf])
        return np.concatenate([pick % (n + 1), np.full(self.CACHE - len(pick), n)]).astype(int)

    def remember(self, embeds, logits, silence):
        import numpy as np
        held = len(self.saved)
        end = len(self.ctx) + self.CHUNK // self.SUB
        cand = held + min(end - held, max(self.POP, end - held - self.KEEP_FIFO))
        new = 1 / (1 + np.exp(-logits[held * self.SUB:cand * self.SUB].reshape(-1, self.SUB, self.PEOPLE)))
        probs = np.concatenate([self.saved, new.mean(axis=1)])
        idx = self.select(probs)
        self.saved = np.concatenate([probs, np.zeros((1, self.PEOPLE), np.float32)])[idx]
        self.ctx = np.concatenate([np.concatenate([embeds[:cand], silence[None]])[idx], embeds[cand:end]]).astype(np.float32)

    def run(self, pcm, on_pos):
        """回每10毫秒一格的位元遮罩（第幾位元＝第幾個人在說話）。"""
        import numpy as np
        pos, out, full = 0, [], (self.CHUNK + self.AHEAD - 1) * self.HOP + 200
        while len(pcm) - pos >= self.HOP:
            avail = min(len(pcm) - pos, full)
            valid = avail // self.HOP
            frames, commit = min(self.CHUNK + self.AHEAD, valid + 1), min(self.CHUNK, valid)
            logits, embeds, silence = self.sess.run(["logits", "embeds", "silence"], {
                "frontend/preemphasized": self.window(pcm, pos, avail, frames)[None], "chunk_mel_length": np.array(valid, np.int64),
                "context_embeds": self.ctx[None], "context_length": np.array(len(self.ctx), np.int64)})
            cur = logits[0][len(self.ctx) * self.SUB:][:commit]
            out.append(((cur > 0) * (1 << np.arange(self.PEOPLE))).sum(axis=1))
            if valid > commit:
                self.remember(embeds[0], logits[0], silence)
            pos += commit * self.HOP
            on_pos(pos)
        return np.concatenate(out).astype(int).tolist() if out else []


def diarize(job, pcm, span):
    """分辨說話的人：回(每格的位元遮罩, 每格幾秒)。"""
    d = job["parts"]["diar"]
    model = next(f for f in os.listdir(d) if f.endswith(".onnx"))
    masks = Diarizer(os.path.join(d, model), job["threads"]).run(
        pcm, lambda p: emit(stage="diar", pct=round(span[0] + (span[1] - span[0]) * min(1, p / len(pcm)), 1)))
    return masks, Diarizer.HOP / ASR_SR


def pick_speaker(masks, shift, start, end):
    """這段時間裡誰說最多；沒有人在說話的空檔往前後各找半秒。回0起算的編號或None。"""
    for pad in (0.0, 0.25, 0.5):
        a, b = max(0, int((start - pad) / shift)), min(len(masks), int(math.ceil((end + pad) / shift)))
        count = {}
        for m in masks[a:b]:
            k = 0
            while m:
                if m & 1:
                    count[k] = count.get(k, 0) + 1
                m >>= 1
                k += 1
        if count:
            return max(count, key=lambda k: (count[k], -k))
    return None


def smooth_speakers(words, min_secs=0.6):
    """夾在同一個人中間、不到0.6秒的一小段當成誤判，併回前後那個人；沒標到的字跟前一個字。"""
    last = next((w["sp"] for w in words if w["sp"] is not None), None)
    for w in words:
        if w["sp"] is None:
            w["sp"] = last
        last = w["sp"]
    runs = []
    for w in words:
        if runs and runs[-1][0]["sp"] == w["sp"]:
            runs[-1].append(w)
        else:
            runs.append([w])
    for i in range(1, len(runs) - 1):
        r = runs[i]
        if runs[i - 1][0]["sp"] == runs[i + 1][0]["sp"] and r[-1]["end"] - r[0]["start"] < min_secs:
            for w in r:
                w["sp"] = runs[i - 1][0]["sp"]
    return words


def build_rows(words, limit=26):
    """把有時間的字組成一列一列（也就是一條條字幕）：換人、句號、停頓超過0.8秒就換列，太長在逗號換。"""
    rows, cur = [], []

    def flush():
        text = "".join(w["word"] for w in cur).strip()
        if text:
            rows.append({"start": round(cur[0]["start"], 2), "end": round(max(cur[-1]["end"], cur[0]["start"] + 0.2), 2),
                         "text": text, **({"speaker": cur[0]["sp"]} if cur[0].get("sp") is not None else {})})
        cur.clear()
    for w in words:
        if cur and (w.get("sp") != cur[-1].get("sp") or w["start"] - cur[-1]["end"] > 0.8):
            flush()
        cur.append(w)
        t = w["word"].rstrip()
        width = text_width("".join(x["word"] for x in cur))
        if t and (t[-1] in SENT_END or (t[-1] == "." and len(t) > 2) or (t[-1] in SOFT_END and width >= limit * 0.6) or width >= limit):
            flush()
    if cur:
        flush()
    return rows


def renumber(rows):
    """說話的人照第一次開口的順序編成1、2、3。"""
    seen = {}
    for r in rows:
        if "speaker" in r:
            r["speaker"] = seen.setdefault(r["speaker"], len(seen) + 1)
    return len(seen)


def close_turns(rows):
    """一個人講完那一列的逗號改成句號；逐列轉的時候還不知道後面是不是換人。"""
    for r, nxt in zip(rows, rows[1:] + [{}]):
        if r["text"].endswith("，") and (not nxt or nxt.get("speaker") != r.get("speaker")):
            r["text"] = r["text"][:-1] + "。"


def tidy_zh(text):
    """中文字後面的半形標點換成全形；小模型常混著用。"""
    text = text.replace("﹐", "，").replace("﹔", "；").replace("﹖", "？").replace("﹗", "！")
    return re.sub(r"(?<=[\u3400-\u9fff])([,!?;:])\s*", lambda m: "，！？；："[",!?;:".index(m.group(1))], text)


class Whisper:
    """轉文字的模型。Apple晶片先用顯示核心（快三倍以上）；這條路還新，出錯就改用處理器重來，不讓整件失敗。"""

    def __init__(self, path, threads, mps):
        self.path, self.threads = path, threads
        self.dev = "mps" if mps and sys.platform == "darwin" else "cpu"
        try:
            self._load()
        except (RuntimeError, ValueError):
            self._cpu()

    def _load(self):
        from faster_whisper import WhisperModel
        self.m = WhisperModel(self.path, device=self.dev, compute_type="int8" if self.dev == "cpu" else "default",
                              cpu_threads=self.threads, local_files_only=True)

    def _cpu(self):
        if self.dev == "cpu":
            raise RuntimeError("轉文字的模型載入失敗")
        self.dev = "cpu"
        self._load()

    def run(self, x, on_seg, **kw):
        """回 (這段的字, 語言)。on_seg每轉好一句叫一次，給進度用。"""
        try:
            return self._run(x, on_seg, kw)
        except RuntimeError:
            self._cpu()
            emit(warn="mps_off")
            return self._run(x, on_seg, kw)

    def _run(self, x, on_seg, kw):
        segs, info = self.m.transcribe(x, task="transcribe", beam_size=5, word_timestamps=True, vad_filter=True,
                                       vad_parameters={"min_silence_duration_ms": 500}, condition_on_previous_text=False, **kw)
        words = []
        for s in segs:
            words += [(w.start, w.end, w.word) for w in s.words or []]
            on_seg(s.end, s.text, info.language)
        return words, info.language


def run_asr(job):
    import numpy as np
    raw = os.path.join(job["work"], "in.raw")
    emit(stage="read", pct=0)
    n = decode(job["input"], job["ext"], raw, ASR_SR, 1, job["max_secs"], (0, 4))
    raw_to_mp3(raw, ASR_SR, os.path.join(job["out"], "audio.mp3"), 48)
    emit(stage="read", pct=6, secs=round(n / ASR_SR, 1))
    pcm = raw_view(raw, 1)[:, 0]
    masks, shift, base = None, 0.08, 6
    if job.get("diarize"):
        emit(stage="diar", pct=base)
        masks, shift = diarize(job, pcm, (6, 20))
        base = 20
    emit(stage="load", pct=base)
    model = Whisper(job["parts"]["asr"], job["threads"], job.get("mps"))
    terms = [w.strip() for w in re.split(r"[\n,，、;；]+", job.get("hotwords") or "") if w.strip()]
    lang = job.get("language") or None
    hant = Hant(terms)
    cuts = cut_points(pcm, ASR_SR)
    rows, out = [], os.path.join(job["out"], "result.json")
    total, t_run = len(pcm) / ASR_SR, time.time()

    def text_of(s, lg):
        return tidy_zh(hant(s)) if lg == "zh" else s

    def save(partial):
        done = [dict(r, text=text_of(r["text"], lang)) for r in rows]
        k = renumber(done)
        close_turns(done)
        write_json(out, {"kind": "asr", "language": lang, "secs": round(total, 2), "partial": partial, "rows": done,
                         "speakers": {str(i): f"說話者{i}" for i in range(1, k + 1)}})
        return len(done), k
    for a, b in zip(cuts, cuts[1:]):
        t0 = a / ASR_SR

        def on_seg(end, text, lg):
            f = min(1, (t0 + end) / total)
            emit(stage="asr", pct=round(base + (99 - base) * f, 1), at=round(t0 + end, 1), text=text_of(text, lg).strip()[:60],
                 eta=round((time.time() - t_run) / f * (1 - f)) if f > 0.02 else None)
        # 一般模型沒有提示就會寫成簡體、還會漏句；每一段都帶這句
        hint = "、".join(([ZH_HINT] if job.get("zh_hint") and lang in (None, "zh") else []) + terms)
        words, lg = model.run(np.asarray(pcm[a:b], dtype=np.float32) / 32768.0, on_seg, language=lang, hotwords=hint or None)
        lang = lang or lg
        words = [{"start": s + t0, "end": e + t0, "word": w,
                  "sp": pick_speaker(masks, shift, s + t0, e + t0) if masks else None} for s, e, w in words]
        rows += build_rows(smooth_speakers(words) if masks else words, 26 if lang in ("zh", "ja", "ko", "yue") else 30)
        save(True)
    count, speakers = save(False)
    if not count:
        raise Fail("no_speech")
    return {"secs": round(total, 1), "rows": count, "speakers": speakers, "language": lang, "device": model.dev, "files": ["audio.mp3"]}


# ---------------------------------------------------------------- 文字轉語音、聲音複製

def speak(job, sr, say, limit):
    """一句一句念、接成一個檔，同時記下每句的時間當字幕。"""
    import numpy as np
    parts = split_text(job["text"], limit)
    if not parts:
        raise Fail("no_text")
    wav_path = os.path.join(job["out"], "voice.wav")
    w = Wav(wav_path, sr, 1, AI_NOTE)
    rows, t0 = [], time.time()
    try:
        for i, (sent, pause) in enumerate(parts):
            x = np.asarray(say(sent), dtype=np.float32)
            if x.size:
                peak = float(np.abs(x).max())
                x = x / peak * 0.97 if peak > 0.97 else x
                start = w.secs
                w.put(x)
                rows.append({"start": round(start, 2), "end": round(w.secs, 2), "text": sent})
                if i < len(parts) - 1:
                    w.silence(pause)
            done = (i + 1) / len(parts)
            emit(stage="say", pct=round(8 + 88 * done, 1), at=i + 1, of=len(parts), eta=round((time.time() - t0) / done * (1 - done)))
    finally:
        w.close()
    if not rows:
        raise Fail("no_speech")
    emit(stage="mp3", pct=97)
    to_mp3(wav_path, os.path.join(job["out"], "voice.mp3"), 96, AI_NOTE)
    write_json(os.path.join(job["out"], "result.json"), {"kind": job["task"], "secs": round(w.secs, 2), "rows": rows, "ai": AI_NOTE})
    return {"secs": round(w.secs, 1), "rows": len(rows), "files": ["voice.wav", "voice.mp3"]}


def run_tts(job):
    import sherpa_onnx as so
    emit(stage="load", pct=2)
    d, sid, speed = job["parts"]["tts"], int(job["sid"]), float(job.get("speed") or 1.0)

    def p(name):
        return os.path.join(d, name)
    if job["engine"] == "kokoro":
        model = next(f for f in ("model.int8.onnx", "model.onnx") if os.path.isfile(p(f)))
        mc = so.OfflineTtsModelConfig(
            kokoro=so.OfflineTtsKokoroModelConfig(model=p(model), voices=p("voices.bin"), tokens=p("tokens.txt"), data_dir=p("espeak-ng-data"),
                                                  lexicon=",".join((p("lexicon-us-en.txt"), p("lexicon-zh.txt")))),
            num_threads=job["threads"])
        fsts = ",".join(p(f) for f in ("phone-zh.fst", "date-zh.fst", "number-zh.fst") if os.path.isfile(p(f)))
        tts = so.OfflineTts(so.OfflineTtsConfig(model=mc, rule_fsts=fsts, max_num_sentences=1))

        def say(t):
            return tts.generate(to_hans(t), sid=sid, speed=speed).samples
        return speak(job, tts.sample_rate, say, 60)
    mc = so.OfflineTtsModelConfig(
        supertonic=so.OfflineTtsSupertonicModelConfig(
            duration_predictor=p("duration_predictor.int8.onnx"), text_encoder=p("text_encoder.int8.onnx"),
            vector_estimator=p("vector_estimator.int8.onnx"), vocoder=p("vocoder.int8.onnx"), tts_json=p("tts.json"),
            unicode_indexer=p("unicode_indexer.bin"), voice_style=p("voice.bin")),
        num_threads=job["threads"])
    tts = so.OfflineTts(so.OfflineTtsConfig(model=mc))
    gc = so.GenerationConfig()
    gc.sid, gc.num_steps, gc.speed = sid, 8, speed
    gc.extra["lang"] = job["language"]
    return speak(job, tts.sample_rate, lambda t: tts.generate(t, gc).samples, 60)


class Cangjie:
    """中文換成倉頡碼：這個模型的中文是用倉頡碼訓練的，直接給漢字會變成不認得的字。"""

    def __init__(self, path):
        self.code, same = {}, {}
        with open(path, encoding="utf-8") as fh:
            for line in json.load(fh):
                ch, code = line.split("\t")[:2]
                self.code[ch] = (code, len(same.setdefault(code, [])))
                same[code].append(ch)

    def __call__(self, text):
        out = []
        for c in text:
            hit = self.code.get(c) if unicodedata.category(c) == "Lo" else None
            if hit:
                out.append("".join(f"[cj_{x}]" for x in hit[0] + (str(hit[1]) if hit[1] else "")) + "[cj_.]")
            else:
                out.append(c)
        return "".join(out)


class Cloner:
    def __init__(self, d, threads):
        import onnxruntime as ort
        from tokenizers import Tokenizer
        so = ort.SessionOptions()
        so.intra_op_num_threads = threads
        so.log_severity_level = 3
        self.so, self.d = so, d
        self.tok = Tokenizer.from_file(os.path.join(d, "tokenizer.json"))
        self.cj = Cangjie(os.path.join(d, "Cangjie5_TC.json"))
        self.embed, self.lm, self.dec = (self._load(n) for n in ("embed_tokens", "language_model_q4", "conditional_decoder"))

    def _load(self, name):
        import onnxruntime as ort
        return ort.InferenceSession(os.path.join(self.d, "onnx", name + ".onnx"), self.so, providers=["CPUExecutionProvider"])

    def reference(self, audio):
        """參考聲音的特徵只算一次；編碼器600 MB，算完就放掉。"""
        enc = self._load("speech_encoder")
        self.cond, self.prompt, self.xvec, self.feat = enc.run(
            ["audio_features", "audio_tokens", "speaker_embeddings", "speaker_features"], {"audio_values": audio[None, :]})

    def prepare(self, text, lang):
        t = unicodedata.normalize("NFKC", text)
        if lang == "zh":
            t = self.cj(to_hans(t))              # 它學的是簡體字形；直接拿繁體字查碼，一半以上的字會念錯
        elif lang == "ja":
            t = kana(t)
        if t and t[-1] not in ".!?。！？,、，":
            t += "."
        return f"[{lang}]" + t.replace(" ", "[SPACE]")

    def say(self, text, lang, strength=0.5):
        """念一句。先用最穩的方式；念到停不下來、或短得不合理（漏字）就換成帶一點隨機的方式重念，最多兩次。"""
        import numpy as np
        want = text_width(text)
        best = []
        for i in range(3):
            toks, ended = self._tokens(text, lang, strength, None if i == 0 else np.random.default_rng(i))
            if ended and len(toks) >= want * 2.5:
                best = toks
                break
            if ended and len(toks) > len(best) or not best:
                best = toks
        if len(best) < 2:
            return np.zeros(0, np.float32)
        seq = np.concatenate([self.prompt, np.array([best], dtype=np.int64)], axis=1)
        x = self.dec.run(None, {"speech_tokens": seq, "speaker_embeddings": self.xvec, "speaker_features": self.feat})[0][0]
        return x[:(len(best) - 1) * CLONE_TOKEN_SAMPLES]

    def _tokens(self, text, lang, strength, rng):
        import numpy as np
        ids = np.array([self.tok.encode(self.prepare(text, lang)).ids], dtype=np.int64)
        pos = np.where(ids >= CLONE_START, 0, np.arange(ids.shape[1])[None, :] - 1).astype(np.int64)
        ex = np.array([strength], dtype=np.float32)
        emb = self.embed.run(None, {"input_ids": ids, "position_ids": pos, "exaggeration": ex})[0]
        emb = np.concatenate([self.cond, emb], axis=1)
        kv = {f"past_key_values.{i}.{k}": np.zeros((1, CLONE_HEADS, 0, CLONE_HEAD_DIM), np.float32)
              for i in range(CLONE_LAYERS) for k in ("key", "value")}
        names = [o.name for o in self.lm.get_outputs()]
        mask = np.ones((1, emb.shape[1]), np.int64)
        out = [CLONE_START]
        cap = int(75 + text_width(text) * 12)    # 一秒25個；正常語速一個字約6個，超過兩倍就是停不下來
        for i in range(cap):
            res = self.lm.run(None, {"inputs_embeds": emb, "attention_mask": mask, **kv})
            logits = res[0][0, -1].copy()
            seen = np.unique(out)
            logits[seen] = np.where(logits[seen] < 0, logits[seen] * 1.2, logits[seen] / 1.2)
            if rng is None:
                t = int(logits.argmax())
            else:
                p = np.exp((logits - logits.max()).astype(np.float64) / 0.6)
                p[p < 0.05] = 0
                t = int(rng.choice(len(p), p=p / p.sum()))
            out.append(t)
            if t == CLONE_STOP:
                break
            kv = {n.replace("present", "past_key_values"): v for n, v in zip(names[1:], res[1:])}
            emb = self.embed.run(None, {"input_ids": np.array([[t]]), "position_ids": np.array([[i + 1]]), "exaggeration": ex})[0]
            mask = np.ones((1, mask.shape[1] + 1), np.int64)
        return [t for t in out[1:] if t < CLONE_START], out[-1] == CLONE_STOP


def trim_ref(x, sr):
    """參考聲音去掉頭尾的安靜、音量拉平，最多留前面一段。"""
    import numpy as np
    win = sr // 50
    k = len(x) // win
    e = np.sqrt((x[:k * win].reshape(k, win) ** 2).mean(axis=1))
    loud = np.nonzero(e > max(0.004, float(e.max()) * 0.06))[0]
    if not len(loud):
        raise Fail("ref_silent")
    x = x[max(0, loud[0] - 3) * win:(loud[-1] + 4) * win][:int(REF_MAX_SECS * sr)]
    if len(x) < REF_MIN_SECS * sr:
        raise Fail("ref_short")
    return (x / max(1e-4, float(np.abs(x).max())) * 0.9).astype(np.float32)


def run_clone(job):
    import numpy as np
    emit(stage="read", pct=0)
    raw = os.path.join(job["work"], "ref.raw")
    decode(job["input"], job["ext"], raw, CLONE_SR, 1, 600, (0, 1))
    ref = trim_ref(np.asarray(raw_view(raw, 1)[:int(60 * CLONE_SR), 0], dtype=np.float32) / 32768.0, CLONE_SR)
    emit(stage="load", pct=2)
    c = Cloner(job["parts"]["clone"], job["threads"])
    emit(stage="ref", pct=5)
    c.reference(ref)
    lang, speed = job["language"], float(job.get("speed") or 1.0)
    return speak(job, CLONE_SR, lambda t: stretch(c.say(t, lang, float(job.get("strength") or 0.5)), CLONE_SR, speed), 26)


def stretch(x, sr, speed):
    """調語速不變調（ffmpeg的atempo）。"""
    import av
    import numpy as np
    if abs(speed - 1) < 0.01 or not len(x):
        return x
    g = av.filter.Graph()
    src = g.add_abuffer(sample_rate=sr, format="flt", layout="mono")
    tempo, sink = g.add("atempo", f"{speed:.3f}"), g.add("abuffersink")
    src.link_to(tempo)
    tempo.link_to(sink)
    g.configure()
    f = av.AudioFrame.from_ndarray(np.asarray(x, np.float32).reshape(1, -1), format="flt", layout="mono")
    f.sample_rate, f.pts = sr, 0
    src.push(f)
    src.push(None)
    out = []
    while True:
        try:
            out.append(sink.pull().to_ndarray().reshape(-1))
        except (av.error.EOFError, av.error.BlockingIOError):
            break
    return np.concatenate(out) if out else x


# ---------------------------------------------------------------- 分離、去雜音

def run_separate(job):
    """人聲與伴奏：一次算7.8秒、前後重疊四分之一再淡入淡出接起來；伴奏＝原聲減人聲，兩個加起來等於原檔。"""
    import numpy as np
    import onnxruntime as ort
    emit(stage="read", pct=0)
    raw = os.path.join(job["work"], "in.raw")
    n = decode(job["input"], job["ext"], raw, DEMUCS_SR, 2, job["max_secs"], (0, 6))
    emit(stage="load", pct=6, secs=round(n / DEMUCS_SR, 1))
    so = ort.SessionOptions()
    so.intra_op_num_threads = job["threads"]
    so.log_severity_level = 3
    # 圖最佳化會把權重整份展開，尖峰從2.4 GB變成4.9 GB，速度幾乎沒差
    so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_DISABLE_ALL
    model = next(f for f in os.listdir(job["parts"]["separate"]) if f.endswith(".onnx"))
    sess = ort.InferenceSession(os.path.join(job["parts"]["separate"], model), so, providers=["CPUExecutionProvider"])
    pcm = raw_view(raw, 2)
    lap = DEMUCS_LEN // 4
    step = DEMUCS_LEN - lap
    fade = np.linspace(0, 1, lap, dtype=np.float32)[:, None]
    voc, acc = (Wav(os.path.join(job["out"], f), DEMUCS_SR, 2) for f in ("vocals.wav", "accompaniment.wav"))
    tail, t0, pos = None, time.time(), 0
    while pos < n:
        x = np.asarray(pcm[pos:pos + DEMUCS_LEN], dtype=np.float32) / 32768.0
        m = len(x)
        pad = np.zeros((DEMUCS_LEN, 2), np.float32)
        pad[:m] = x
        v = sess.run(["stems"], {"mix": pad.T[None]})[0][0][3].T[:m].astype(np.float32)
        if tail is not None:
            k = min(len(tail), m)
            v[:k] = tail[:k] * (1 - fade[:k]) + v[:k] * fade[:k]
        last = pos + m >= n
        keep = m if last else step
        voc.put(v[:keep])
        acc.put(x[:keep] - v[:keep])
        tail = None if last else v[step:]
        pos = n if last else pos + step
        done = pos / n
        emit(stage="split", pct=round(8 + 86 * done, 1), at=round(pos / DEMUCS_SR, 1), eta=round((time.time() - t0) / done * (1 - done)))
    voc.close()
    acc.close()
    emit(stage="mp3", pct=95)
    for f in ("vocals", "accompaniment"):
        to_mp3(os.path.join(job["out"], f + ".wav"), os.path.join(job["out"], f + ".mp3"), 192)
    write_json(os.path.join(job["out"], "result.json"), {"kind": "separate", "secs": round(n / DEMUCS_SR, 2)})
    return {"secs": round(n / DEMUCS_SR, 1), "files": ["vocals.mp3", "vocals.wav", "accompaniment.mp3", "accompaniment.wav"]}


def run_denoise(job):
    """去雜音：一次20秒、接縫淡入淡出1秒；保留原本是單聲道還是立體聲。"""
    import numpy as np
    import sherpa_onnx as so
    with open_media(job["input"], job["ext"]) as c:
        ch = 2 if c.streams.audio[0].channels >= 2 else 1
    emit(stage="read", pct=0)
    raw = os.path.join(job["work"], "in.raw")
    n = decode(job["input"], job["ext"], raw, DENOISE_SR, ch, job["max_secs"], (0, 6))
    emit(stage="load", pct=6, secs=round(n / DENOISE_SR, 1))
    model = next(f for f in os.listdir(job["parts"]["denoise"]) if f.endswith(".onnx"))
    limit = {"light": 12.0, "strong": 100.0}[job.get("level") or "light"]
    mc = so.OfflineSpeechDenoiserModelConfig(
        dpdfnet=so.OfflineSpeechDenoiserDpdfNetModelConfig(model=os.path.join(job["parts"]["denoise"], model), attenuation_limit_db=limit),
        num_threads=job["threads"])
    sd = so.OfflineSpeechDenoiser(so.OfflineSpeechDenoiserConfig(model=mc))
    pcm = raw_view(raw, ch)
    size, lap = DENOISE_LEN * DENOISE_SR, DENOISE_FADE * DENOISE_SR
    fade = np.linspace(0, 1, lap, dtype=np.float32)[:, None]
    w = Wav(os.path.join(job["out"], "clean.wav"), DENOISE_SR, ch)
    tail, t0, pos = None, time.time(), 0
    while pos < n:
        x = np.asarray(pcm[pos:pos + size + lap], dtype=np.float32) / 32768.0
        y = np.zeros_like(x)
        for k in range(ch):
            r = np.asarray(sd(np.ascontiguousarray(x[:, k]), DENOISE_SR).samples, dtype=np.float32)[:len(x)]
            y[:len(r), k] = r
        if tail is not None:
            k = min(lap, len(y))
            y[:k] = tail[:k] * (1 - fade[:k]) + y[:k] * fade[:k]
        last = pos + len(x) >= n
        w.put(y if last else y[:size])
        tail = None if last else y[size:]
        pos = n if last else pos + size
        done = pos / n
        emit(stage="clean", pct=round(8 + 86 * done, 1), at=round(pos / DENOISE_SR, 1), eta=round((time.time() - t0) / done * (1 - done)))
    w.close()
    emit(stage="mp3", pct=95)
    to_mp3(w.path, os.path.join(job["out"], "clean.mp3"), 128 if ch == 1 else 192)
    write_json(os.path.join(job["out"], "result.json"), {"kind": "denoise", "secs": round(n / DENOISE_SR, 2)})
    return {"secs": round(n / DENOISE_SR, 1), "files": ["clean.mp3", "clean.wav"]}


TASKS = {"asr": run_asr, "tts": run_tts, "clone": run_clone, "separate": run_separate, "denoise": run_denoise}


def main(argv):
    with open(argv[1], encoding="utf-8") as fh:
        job = json.load(fh)
    os.makedirs(job["work"], exist_ok=True)
    os.makedirs(job["out"], exist_ok=True)
    try:
        emit(stage="done", pct=100, **TASKS[job["task"]](job))
    except Fail as ex:
        emit(error=ex.code, detail=str(ex)[:300])
        return 2
    except MemoryError:
        emit(error="oom")
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
