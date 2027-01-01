"""Strata 引擎：固定版本、推薦大小、setup 參數與進度、設定重新套用、啟動環境、用量計數，
以及用假的 Strata 原始碼樹（test/fixtures/strata_fake）實際走一遍「安裝 → 接上新欄位 → 起服務 → 問一句 → 重裝換上下文 → 失敗 → 移除」。
不用 systemd（代理自己看管服務的那條路），三個作業系統都能跑。

跑法：python3 test_strata.py
"""
import copy
import json
import os
import socket
import sys
import tempfile
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
FAKE = os.path.join(os.path.dirname(HERE), "test", "fixtures", "strata_fake")
os.environ["XCONSOLE_SUPERVISOR"] = "1"
os.environ.setdefault("HOME", tempfile.mkdtemp())
sys.argv += ["--home", tempfile.mkdtemp()]
sys.path.insert(0, HERE)
import xconsole_agent as A  # noqa: E402

# 同一台CI機器上幾個工作同時跑這支測試：各用自己的一段埠，不然會挑到同一個埠、問到別人的假服務
with socket.socket() as _s:
    _s.bind(("127.0.0.1", 0))            # Windows會保留好幾段埠，自己挑的可能整段都不能用
    _base = min(_s.getsockname()[1], 65500)
A.MODEL_PORTS = (_base, _base + 10)

FAILS = []


def case(name, got, want=True):
    ok = got == want
    print(f"[{'通過' if ok else '失敗'}] {name}（得到 {got!r}，預期 {want!r}）")
    if not ok:
        FAILS.append(name)


# ---- 固定版本
with open(os.path.join(HERE, "engines.json"), encoding="utf-8") as fh:
    SHIPPED = json.load(fh)
case("隨附的 engines.json 有 Strata 而且通過格式檢查", bool(A.check_pins(copy.deepcopy(SHIPPED)) and SHIPPED.get("strata")))
for field, bad in (("tag", "main"), ("commit", "abc"), ("repo", "https://evil.example/x/y"), ("mirror", "../x")):
    d = copy.deepcopy(SHIPPED)
    d["strata"][field] = bad
    case(f"Strata 的 {field} 寫成 {bad!r} 整份不用", A.check_pins(d), None)
d = copy.deepcopy(SHIPPED)
d["strata"]["next"]["tag"] = "main"
case("next寫壞也整份不用", A.check_pins(d), None)
d = copy.deepcopy(SHIPPED)
d["strata"]["source"]["sha256"] = "0" * 63
case("Strata 原始碼的 sha256 長度不對整份不用", A.check_pins(d), None)
A.engine_pins = lambda: ({k: v for k, v in SHIPPED.items() if k != "strata"}, "online")
pin = A.strata_pin()
case("線上清單還沒有 Strata 時改用隨附的那一份", pin and pin["tag"], SHIPPED["strata"]["next"]["tag"])
case("先從云碩的備份下載，再從上游", [u.split("/")[2] for u in pin["asset"]["urls"]], ["github.com", "github.com"])
case("備份網址指到 engines-strata-<版本>", "/releases/download/engines-strata-" in pin["asset"]["urls"][0])
case("上游網址是那個 tag 的原始碼壓縮檔", pin["asset"]["urls"][1].endswith(f"/archive/refs/tags/{pin['tag']}.tar.gz"))

# ---- 推薦大小（RAM GiB, 顯存 GiB）
for ram, vram, want in ((128, 32, "UD-IQ4_XS"), (64, 32, "IQ3_S"), (96, 0, "IQ3_S"), (64, 0, "IQ3_XXS"),
                        (48, 0, "IQ2_XS"), (32, 16, "IQ2_XS"), (32, 0, "IQ1_M"), (16, 8, "SQ-15"), (16, 0, "SQ-10")):
    fam, got = A.strata_pick(ram, vram)
    case(f"RAM {ram} GiB＋顯存 {vram} GiB 推薦 {want}，而且在那個家族的清單裡", (got, got in A.STRATA_FAMILIES[fam]["sizes"]), (want, True))
case("NVIDIA 24 GB 的卡看圖放顯示卡", A.strata_vision_default([{"vendor": "nvidia", "vram_total": 24 * A.GIB}]),
     "yes" if A.OS == "darwin" else "gpu")
case("AMD 的卡看圖放 CPU", A.strata_vision_default([{"vendor": "amd", "vram_total": 96 * A.GIB}]),
     "yes" if A.OS == "darwin" else "cpu")

# ---- Windows 分頁檔
case("認可上限還夠就不提醒", A.strata_commit_check(48, 128, 32, (200.0, 150.0)), None)
hint = A.strata_commit_check(62, 32, 0, (40.0, 20.0))
case("認可上限不夠時講要去哪裡把分頁檔調大", bool(hint and "虛擬記憶體" in hint))
os_was = A.OS
A.OS = "windows"
txt = "WARNING the Windows commit limit is 40.0 GiB (RAM + page file) and 3.1 GiB of it is left, but this run plans 30 GiB"
case("Strata 印出認可上限警告時，崩潰原因換成分頁檔的修法", "分頁檔" in A.crash_classify(txt)["reason"])
A.OS = os_was

# ---- setup 參數與進度
argv = A.strata_setup_argv({"family": "unsloth", "model": "UD-IQ4_XS", "context": 262144, "vision": "gpu"})
for flag in ("--yes", "--no-start", "--no-browser", "jsonl", "--vision"):
    case(f"setup 參數有 {flag}", flag in argv)
case("setup 參數裡沒有金鑰（指令列看得到）", any("api" in a.lower() for a in argv), False)
st = {}
notes = []
for ev in ({"event": "step", "n": 2, "title": "model"}, {"event": "progress", "label": "a.gguf", "done_bytes": 50, "total_bytes": 200},
           {"event": "warning", "message": "slow disk"}, {"event": "error", "message": "boom", "hint": "again"},
           {"event": "done", "exit_code": 0, "run_config": "/x/strata-a.json"}):
    A.strata_event(st, ev, notes.append)
case("步驟變成中文", st["step"], "第 2 步：model")
case("下載百分比", st["download"]["pct"], 25)
case("警告留下來給畫面看", st["warnings"], ["slow disk"])
case("錯誤與建議都記下", (st["setup_error"]["message"], st["setup_error"]["hint"]), ("boom", "again"))
case("完成時記下設定檔", st["run_config"], "/x/strata-a.json")

# ---- 選項檢查
reg = A.registry()
reg["slots"] = [{"id": "hand", "kind": "strata", "unit": "strata.service", "config": "/x.json"}]
case("家族不在清單內擋下", A._strata_options({"family": "x", "model": "IQ2_XS"}, reg)[1] is not None)
case("model 帶路徑擋下", A._strata_options({"family": "qwen", "model": "../a"}, reg)[1] is not None)
case("上下文太小擋下", A._strata_options({"family": "qwen", "model": "IQ2_XS", "context": 100}, reg)[1] is not None)
case("手動裝的 Strata 欄位不改", A._strata_options({"family": "qwen", "model": "IQ2_XS", "slot": "hand"}, reg)[1] is not None)
opt, _ = A._strata_options({"family": "qwen", "model": "IQ2_XS", "vision": "yes"}, reg)
case("要看圖時明講用哪裡算（setup 的 --yes 預設不裝看圖）", opt["vision"] in (("yes",) if A.OS == "darwin" else ("gpu", "cpu")))

case("大小不在這個家族裡擋下", A._strata_options({"family": "glimmer", "model": "IQ1_M"}, reg)[1] is not None)
case("自備檔放在系統資料夾擋下", A._strata_options({"path": "/etc/passwd"}, reg)[1] is not None)
case("自備檔不存在擋下", A._strata_options({"path": os.path.join(A.HOME, "no-such.gguf")}, reg)[1] is not None)

# ---- 家族、產地與設定檔的各種寫法
for nm, fam, cn in (("Qwen3.8-Flash-Next-GSQ-RCO-IQ2_XS-00001-of-00002.gguf", "qwen", True), ("Qwen4-35B-A3B-UD-Q4_K_XL-00001-of-00002.gguf", "qwen4-35b-a3b", True),
                    ("Muse-Glimmer-1.5-30B-NVFP4.gguf", "glimmer", False), ("NemoChonk-Nano-95B-A7B-Ultra.strata", "nemochonk", False),
                    ("Hy4.1-flash-IQ2_CH-00001-of-00002.gguf", "hy4-flash", True), ("Inkling-2-Mini-SQ-10.strata", "inkling-2-mini", False),
                    ("DeepSeek-V4.1-Flash-1214-GSQ-RCO-IQ1_S-00001-of-00005.gguf", "deepseek41", True)):
    case(f"{nm[:28]}認得出家族與產地", (A.strata_family(nm), A.strata_origin(nm)["cn_origin"]), (fam, cn))
case("每個家族都標廠商", all(f["by"] and f["about"] and f["sizes"] for f in A.STRATA_FAMILIES.values()))
names = [f"{f['cfg']}{m}".lower() for f in A.STRATA_FAMILIES.values() for m in f["sizes"]]
case("設定檔名對回家族與大小不會撞名", len(names), len(set(names)))
case(".strata檔名取得出給人看的名稱", A.pretty_model("/x/Inkling-2-Mini-SQ-10.strata")[0], "Inkling-2-Mini-SQ-10")
alt = os.path.join(tempfile.mkdtemp(), "c.json")
A.save_json(alt, {"args": ["--model", "/m/NemoChonk-Nano-95B-A7B-Ultra.strata", "--ctx", "65536", "--kv", "bf16"]})
c = A.strata_config(alt)
case("用--model與--ctx的設定檔也讀得到", (c["_native"], c["max_context"], c["kv_bytes_per_cell"]), ("/m/NemoChonk-Nano-95B-A7B-Ultra.strata", 65536, 5120))
case("看圖關掉的寫法（--vision off）", (A.strata_vision({"args": ["--vision", "off"]}), A.strata_vision({"args": [], "nemochonk_vision": "/v"})), (False, True))

full = {"args": ["--pack", "p", "--vision", "/v/mmproj.gguf", "--max-context", "32768"], "qwen4_mmproj": "/v/mmproj.gguf", "port": 1}
off = json.loads(json.dumps(full))
A.strata_set_vision(off, False)
case("關掉看圖：設定與參數整組拿掉，別的參數不動", (A.strata_vision(off), off["args"], "qwen4_mmproj" in off),
     (False, ["--pack", "p", "--max-context", "32768"], False))
A.strata_set_vision(off, False)
A.strata_set_vision(off, True)
case("  再打開：原樣放回去", (A.strata_vision(off), sorted(off["args"]), off["qwen4_mmproj"]), (True, sorted(full["args"]), "/v/mmproj.gguf"))
bare = {"args": ["--vision", "--kv", "bf16"], "vision": {"gpu": True}}
A.strata_set_vision(bare, False)
case("  沒有帶值的寫法，不會把下一個參數一起拿掉", bare["args"], ["--kv", "bf16"])

# ---- setup 洗掉的設定由 xConsole 重新套上
base = {"args": ["--pack", "p", "--native", "n", "--max-context", "32768"], "port": 8080, "host": "127.0.0.1", "model_name": "m"}
kf = A.write_llama_key("k1", "sk-test-123\n")
with open(kf, encoding="utf-8") as fh:
    case("金鑰檔不留結尾換行", fh.read() == "sk-test-123")
lcfg = os.path.join(A.ENGINE_DIR, "k1-llama.json")
A.save_json(lcfg, {"port": 8123, "host": "0.0.0.0", "api_key_file": kf, "max_tokens": 4096})
slot = {"id": "k1", "kind": "llama", "config": lcfg, "port": 8123, "api_model_name": "my-model"}
mc = A.strata_managed_cfg(base, slot, "k1", 131072, {"slots": [slot], "machine": {}})
case("沿用欄位的埠", mc["port"], 8123)
case("沿用欄位的對外位址（setup 改回 127.0.0.1）", mc["host"], "0.0.0.0")
case("沿用欄位的金鑰，去掉頭尾空白", mc["api_key"] == "sk-test-123")
case("上下文改成這次選的（setup 打回 32768）", mc["args"][mc["args"].index("--max-context") + 1], "131072")
case("API 模型名稱沿用使用者取的", mc["model_name"], "my-model")
case("輸出上限沿用", mc["max_tokens"], 4096)
case("引擎記錄跟服務輸出分開（同一個檔會把請求算兩次）", mc["log"] != A.engine_file("k1", "-strata.log"))
case("不改 setup 那份原本的內容", base["args"][-1], "32768")

# ---- 啟動方式
tmp = tempfile.mkdtemp()
term = os.path.join(tmp, "terminal")
os.makedirs(os.path.join(term, "serve"))
os.makedirs(os.path.join(term, *((".venv", "Scripts") if A.OS == "windows" else (".venv", "bin"))))
py = os.path.join(term, *((".venv", "Scripts", "python.exe") if A.OS == "windows" else (".venv", "bin", "python")))
for f in (py, os.path.join(term, "serve", "server.py")):
    open(f, "w").close()
cfg = os.path.join(term, "xconsole-s1.json")
A.save_json(cfg, {"port": 8111})
argv, env, cwd = A.strata_launch(cfg)
case("用 Strata 自己的 Python 跑 serve/server.py", (argv[0], argv[1]), (py, os.path.join(term, "serve", "server.py")))
case("帶設定檔與埠", argv[2:], ["--engine", "strata", "--config", cfg, "--port", "8111"])
case("每個請求印一行（用量與速度從這裡算）", env.get("STRATA_REQUEST_LINES"), "1")
case("Linux 限制 glibc 記憶體區（不然長時間服務一直漲）", env.get("MALLOC_ARENA_MAX"), "2" if A.OS == "linux" else None)
case("工作目錄是 terminal", cwd, term)
os.remove(py)
try:
    A.strata_launch(cfg)
    case("沒有 Python 環境時講清楚", False)
except ValueError as ex:
    case("沒有 Python 環境時講清楚", "重新安裝" in str(ex))

# ---- 用量與速度
line = "[strata] request prompt 300 cached 100 output 25 prompt_read 80 ms total 1200 ms prefill 2500.5 tok/s decode 21.0 tok/s"
m = A.STRATA_REQ_RX.search(line)
case("請求那一行讀得出提示、沿用、生成", (m.group(1), m.group(2), m.group(3)), ("300", "100", "25"))
case("行程樹：子孫都算進來", sorted(A.tree_from_parents(1, {1: [2, 3], 3: [4], 9: [10]})), [1, 2, 3, 4])

# ---- 完整流程：假的 Strata 原始碼樹
os.environ["XCONSOLE_STRATA_SRC"] = FAKE
os.environ["XC_FAKE_PY"] = sys.executable
A.disk_free = lambda p: (10000.0, 20000.0)
A.engine_pins = lambda: (None, None)
# 放不放得下用固定的數字算：CI機器同時跑好幾個工作，真的剩餘記憶體會忽高忽低
A.ram_pool = lambda: {"total_gib": 64.0, "used_gib": 8.0, "free_gib": 56.0}
A.hardware = lambda *a, **k: {"gpu": {"gpus": []}}
reg = A.registry()
reg["slots"] = []
reg.setdefault("model_est", {})["iq2_xs"] = {"ram": 0.1, "vram": 0.0, "size_gib": 0.0}
A.save_json(A.REGISTRY, reg)


def wait_install(limit=300):
    end = time.time() + limit
    while time.time() < end:
        s = A.strata_install_status()
        if s.get("state") != "running":
            return s
        time.sleep(1)
    return A.strata_install_status()


def slot_of(sid):
    return next((s for s in A.registry()["slots"] if s["id"] == sid), None)


code, out = A.start_strata_install({"family": "qwen", "model": "IQ2_XS", "context": 65536, "vision": "no"})
case("開始安裝", code, 200)
case("同時只能裝一個", A.start_strata_install({"family": "qwen", "model": "IQ2_XS"})[0], 409)
st = wait_install()
case("裝好並接上欄位", st.get("state"), "done")
if st.get("state") != "done":
    print(open(st["log"], encoding="utf-8").read() if st.get("log") else st)
sid = st.get("slot")
sl = slot_of(sid) or {}
case("新欄位跑 Strata、由 xConsole 管", (sl.get("kind"), sl.get("strata_managed")), ("strata", True))
case("服務名稱照欄位命名", sl.get("unit"), f"xc-{sid}-strata.service")
case("服務在跑", A.unit_state(sl.get("unit") or "x"), "active")
raw = A.load_json(sl.get("config") or "", {}) or {}
case("上下文是這次選的", raw.get("args", [])[raw.get("args", []).index("--max-context") + 1] if raw else None, "65536")
case("埠在模型服務的範圍內", A.MODEL_PORTS[0] <= int(raw.get("port") or 0) < A.MODEL_PORTS[1])
if A.OS != "windows":
    term = os.path.dirname(sl["config"])
    modes = {f: oct(os.stat(os.path.join(term, f)).st_mode & 0o777) for f in os.listdir(term) if f.endswith(".json")}
    case("setup 寫的與 xConsole 的設定檔都只有自己讀得到", set(modes.values()), {"0o600"})
started = A.load_json(sl["config"] + ".started", {}) or {}
case("服務帶著每個請求一行的開關起來", started.get("lines"), "1")
case("Linux 服務帶 MALLOC_ARENA_MAX=2", started.get("arena"), "2" if A.OS == "linux" else None)
case("裝在 Strata 安裝位置底下，不是別的路徑", os.path.realpath(os.path.dirname(os.path.dirname(sl["config"]))), os.path.realpath(A.strata_src_dir(A.strata_root(), st["tag"])))
A.counters()
url = f"http://127.0.0.1:{raw['port']}/v1/chat/completions"
case("全新的開放欄位自動配金鑰：沒帶金鑰打不進去", (str(raw.get("api_key")).startswith("xc-"), A._http_json(url, body={}, timeout=10)[0]), (True, 401))
case("  安裝狀態與記錄裡沒有金鑰", raw["api_key"] not in json.dumps(st, ensure_ascii=False) + open(st["log"], encoding="utf-8").read())
req = urllib.request.Request(url, data=b"{}", headers={"Content-Type": "application/json", "Authorization": f"Bearer {raw['api_key']}"})
with urllib.request.urlopen(req, timeout=10) as r:
    case("問得到", r.status, 200)
time.sleep(1)
case("用量計數算到這一個請求", (A.counters()["slots"].get(sid) or {}).get("generated"), 8)
meas = A.harvest_measurements(sl, A.registry())
case("速度從那一行讀出來", (meas or {}).get("decode_max"), 22.5)

# 同一個欄位重裝、換上下文：走換模型的流程
code, _ = A.start_strata_install({"family": "qwen", "model": "IQ2_XS", "context": 98304, "vision": "no", "slot": sid})
st = wait_install()
case("同一個欄位重裝成功", st.get("state"), "done")
raw = A.load_json(slot_of(sid)["config"], {})
case("上下文換成新選的", raw["args"][raw["args"].index("--max-context") + 1], "98304")

# 換成設定檔寫法不同的家族（沒有--pack），再用網頁的換模型換回來
for nm in ("glimmer-ud-q4_k_xl", "my-glimmer"):
    reg = A.registry()
    reg["model_est"][nm] = {"ram": 0.1, "vram": 0.0, "size_gib": 0.0}
    A.save_json(A.REGISTRY, reg)
A.start_strata_install({"family": "glimmer", "model": "UD-Q4_K_XL", "context": 65536, "vision": "no", "slot": sid})
st = wait_install()
if st.get("state") != "done":
    print(st.get("error"), open(st["log"], encoding="utf-8").read()[-3000:] if st.get("log") else "")
case("同一個欄位換成另一個家族", (st.get("state"), (slot_of(sid) or {}).get("model")), ("done", "Muse-Glimmer-1.5-30B"))
case("上下文寫進這個家族用的參數", A.slot_config(slot_of(sid))["max_context"], 65536)
cat = A.catalog(sid)
case("兩個家族都在換模型清單裡，也標得出產地", sorted((m["folder"], m["cn_origin"], m["current"]) for m in cat["models"]),
     [("glimmer-ud-q4_k_xl", False, True), ("iq2_xs", True, False)])
m = next(x for x in cat["models"] if x["folder"] == "iq2_xs")
case("換回原本的家族", A.set_model(sid, m["pack"], m["native"])[0], 200)
case("上下文跟著欄位", A.slot_config(slot_of(sid))["max_context"], 65536)
m = next(x for x in A.catalog(sid)["models"] if x["current"])
case("執行頁關掉區網存取", A.set_model(sid, m["pack"], m["native"], lan=False, ctx=32768)[0], 200)
c = A.load_json(slot_of(sid)["config"], {})
case("只聽本機、上下文照選的", (c["host"], A.slot_config(slot_of(sid))["max_context"]), ("127.0.0.1", 32768))
case("區網位址照實回報", A.api_info(sid)[1]["bind"], "127.0.0.1")
c.pop("api_key", None)
A.save_json(slot_of(sid)["config"], c)
code, out = A.set_model(sid, m["pack"], m["native"], lan=True)
case("重新開放時沒有金鑰就配一把", (code, bool(out.get("api_key")), A.load_json(slot_of(sid)["config"], {})["host"]), (200, True, "0.0.0.0"))
case("亂填的上下文擋下", A.set_model(sid, m["pack"], m["native"], ctx="1;rm")[0], 400)
case("不在清單裡的檔換不了", A.set_model(sid, "", "/etc/passwd")[0], 400)

# 自己的模型檔
mine = os.path.join(A.gguf_root(A.registry()), "mine")
os.makedirs(mine, exist_ok=True)
for f in ("My-Glimmer-Q4.gguf", "My-Glimmer-missing.gguf", "other.gguf"):
    with open(os.path.join(mine, f), "wb") as fh:
        fh.write(b"GGUF" + b"\0" * 64)
code, rec = A.strata_recommend()
case("存放區裡像是跑得動的檔列給人挑", sorted(os.path.basename(p) for p in rec["own_files"]), ["My-Glimmer-Q4.gguf", "My-Glimmer-missing.gguf"])
case("安裝清單有家族與大小，推薦的只有一個", (len(rec["families"]), sum(x["recommended"] for x in rec["sizes"])), (len(A.STRATA_FAMILIES), 1))
for f, words in (("My-Glimmer-missing.gguf", "還缺這些檔"), ("other.gguf", "認不出這個檔")):
    A.start_strata_install({"path": os.path.join(mine, f), "slot": sid})
    st = wait_install()
    case(f"{f}講得出為什麼不行", (st["state"], words in st["error"]), ("failed", True))
A.start_strata_install({"path": os.path.join(mine, "My-Glimmer-Q4.gguf"), "label": "my-glimmer", "context": 32768, "slot": sid})
st = wait_install()
case("自己的檔裝得起來", st.get("state"), "done")
case("檔案留在原來的位置", os.path.realpath(A.slot_config(slot_of(sid))["_native"]), os.path.realpath(os.path.join(mine, "My-Glimmer-Q4.gguf")))

# 換新版：同一顆、同樣上下文；新版起不來就換回舊版
NEW = {"tag": "v9.9.9", "commit": "0" * 40, "repo": A.STRATA_REPO, "asset": {}}
A.strata_pin = lambda: NEW
case("看得到有新版", [(u["slot"], u["to"]) for u in A.strata_updates(A.registry(), NEW)], [(sid, "v9.9.9")])
old_cfg = slot_of(sid)["config"]
os.environ["XC_FAKE_BAD"] = "1"
case("開始更新", A.start_strata_update({"slot": sid})[0], 200)
st = wait_install(600)
del os.environ["XC_FAKE_BAD"]
case("新版起不來就標失敗，並講已換回", (st["state"], "已換回原本的版本" in st["error"]), ("failed", True))
case("欄位回到舊版、服務還在跑", (slot_of(sid)["config"], A.unit_state(f"xc-{sid}-strata.service")), (old_cfg, "active"))
A.start_strata_update({"slot": sid})
st = wait_install()
case("更新成功", (st["state"], A.strata_tag(slot_of(sid)["config"])), ("done", "v9.9.9"))
case("其他裝好的模型一起帶到新版", sorted(m["folder"] for m in A.catalog(sid)["models"] if m["ready"]),
     ["glimmer-ud-q4_k_xl", "iq2_xs", "my-glimmer"])
case("更新後就沒有新版了", A.start_strata_update({"slot": sid})[0], 400)

# 失敗：setup 回報錯誤，欄位不動
os.environ["XC_FAKE_FAIL"] = "1"
before = json.dumps(slot_of(sid), sort_keys=True)
A.start_strata_install({"family": "qwen", "model": "IQ2_XS", "context": 65536, "vision": "no", "slot": sid})
st = wait_install()
del os.environ["XC_FAKE_FAIL"]
case("setup 失敗就標失敗", st.get("state"), "failed")
case("講 setup 回報的原因與建議", "the model download stopped" in (st.get("error") or "") and "run setup again" in st["error"])
case("可以接著裝", st.get("resumable"), True)
case("欄位沒被動到", json.dumps(slot_of(sid), sort_keys=True), before)
case("服務還在跑", A.unit_state(f"xc-{sid}-strata.service"), "active")

# 移除欄位：服務與設定一起收掉，Strata 本身與模型留著
cfg_path = slot_of(sid)["config"]
A.sysctl(f"xc-{sid}-strata.service", "stop")
code, out = A.delete_slot(sid)
case("移除欄位", code, 200)
case("設定檔一起刪掉", os.path.exists(cfg_path), False)
case("Strata 程式留著", os.path.isfile(os.path.join(os.path.dirname(cfg_path), "setup.py")))
port = raw["port"]
with socket.socket() as so:
    case("埠放出來了", so.connect_ex(("127.0.0.1", int(port))) != 0)

print(f"\n{'全部通過' if not FAILS else '失敗：' + '、'.join(FAILS)}")
A.SUP.stop_all()
sys.exit(1 if FAILS else 0)
