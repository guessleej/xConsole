"""測試用的假Strata掃描：照真的`strata.py scan PATH --output json`格式回報。檔名有glimmer就當成認得的自備檔。"""
import json
import os
import sys

assert sys.argv[1] == "scan" and sys.argv[3:] == ["--output", "json"], sys.argv
p = sys.argv[2]
name = os.path.basename(p)
out = {"schema_version": 1, "ok": True, "folder": os.path.dirname(p), "builds": [], "problems": [], "choices": []}
if "glimmer" in name.lower():
    lack = "missing" in name
    out["builds"] = [{"family": "glimmer", "model": "UD-Q4_K_XL", "title": "Muse-Glimmer (custom)", "custom": True, "can_start": not lack,
                      "files": [{"role": "model", "path": p, "name": name}], "missing": [{"name": "mmproj.gguf"}] if lack else []}]
else:
    out["problems"] = [f"{name}: not a model Strata runs"]
print(json.dumps(out))
