"""測試用的假 Strata setup：照真的 --output jsonl 格式回報進度，建 .venv、假模型與設定檔。
故意照真的 setup 的壞習慣寫設定檔：host 回 127.0.0.1、金鑰清空、--max-context 打回 32768、權限照系統預設（通常 644），
用來確認 xConsole 接上欄位時會把這些重新套上。XC_FAKE_FAIL=1 時回報錯誤並以結束碼 1 結束。
glimmer、nemochonk這類家族照真的寫法：沒有--pack，模型放在--model、上下文叫--ctx。XC_FAKE_BAD=1時寫出服務起不來的設定檔。"""
import argparse
import json
import os
import subprocess
import sys

if not os.path.exists(".venv"):
    subprocess.check_call([sys.executable, "-m", "venv", "--without-pip", ".venv"])
ap = argparse.ArgumentParser()
for f in ("--yes", "--no-start", "--no-browser"):
    ap.add_argument(f, action="store_true")
for f in ("--family", "--model", "--context", "--vision", "--output", "--gguf-dir", "--custom-label"):
    ap.add_argument(f)
ap.add_argument("--gguf-file", action="append")
a = ap.parse_args()
out = os.fdopen(os.dup(1), "w", encoding="utf-8")


def event(name, **kw):
    out.write(json.dumps({"schema_version": 1, "event": name, **kw}) + "\n")
    out.flush()


print("fake setup starting", file=sys.stderr)
assert a.yes and a.no_start and a.no_browser and a.output == "jsonl", sys.argv
event("step", n=1, title="Python environment")
event("ok", message="environment ready")
if os.environ.get("XC_FAKE_FAIL") == "1":
    event("error", message="the model download stopped", hint="run setup again", exit_code=1)
    sys.exit(1)
base = ("" if a.family == "qwen" else a.family + "-") + a.model
tag = (f"{a.family}-custom-{a.custom_label}" if a.custom_label else base).lower()
data = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(os.getcwd()))), "Strata-data")
pack, mdir = os.path.join(data, "packs", tag), os.path.join(data, "models", tag)
os.makedirs(pack, exist_ok=True)
os.makedirs(mdir, exist_ok=True)
open(os.path.join(pack, "tokenizer"), "w").write("tok")
native = os.path.join(mdir, f"Qwen3.8-Flash-Next-{a.model}-00001-of-00001.gguf")
event("step", n=2, title="model download")
with open(native, "wb") as fh:
    fh.write(b"GGUF" + b"\0" * 4096)
event("progress", label=os.path.basename(native), done_bytes=4100, total_bytes=4100)
event("warning", message="vision is " + str(a.vision))
cfg = os.path.abspath(f"strata-{tag}.json")
args = ["--pack", pack, "--native", native, "--max-context", "32768"]
if a.family in ("glimmer", "nemochonk"):
    own = a.gguf_dir if a.gguf_dir and os.path.isfile(a.gguf_dir) else None
    native = own or os.path.join(mdir, f"Muse-Glimmer-1.5-30B-{a.model}.gguf")
    if not own:
        with open(native, "wb") as fh:
            fh.write(b"GGUF" + b"\0" * 4096)
    args = ["--model", native, "--ctx", "32768", "--kv", "auto"]
body = {"exe": "engine", "args": args, "tokenizer": os.path.join(pack, "tokenizer"),
        "model_name": f"qwen3.8-{tag}", "port": 8080, "host": "127.0.0.1",
        **({"vision": {"gpu": a.vision == "gpu"}} if a.vision != "no" else {}),
        **({"broken": True} if os.environ.get("XC_FAKE_BAD") == "1" else {}),
        **({"custom": True, "display_name": a.custom_label, "base_family": a.family, "base_model": a.model,
            "custom_source": a.gguf_dir} if a.custom_label else {})}
with open(cfg, "w", encoding="utf-8") as fh:
    json.dump(body, fh)
event("done", exit_code=0, run_config=cfg)
