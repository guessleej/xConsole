#!/usr/bin/env python3
"""簽發xConsole的使用金鑰（云碩在保管私鑰的機器上用；私鑰不進repo、CI與任何環境變數）。

  python3 tools/key_issue.py --key <私鑰檔> --kid xcloudinfo-key-2026-12 --kind server \\
      --to "某某大學資訊中心" --console-id <主控台識別碼> --expires 2027-12-31
      正式金鑰：綁主控台識別碼（客戶在「設定 › 金鑰與授權」複製給你）。--kind 是 desktop（個人版）或 server（伺服器版）。
  python3 tools/key_issue.py --key <試用私鑰檔> --kid xcloudinfo-trial-2026-12 --kind trial-server --to someone@example.com
      試用金鑰：不綁主控台，簽發日起30天。伺服器版的申請核准後用這個發（下載網頁只自動發個人版的）。
印出一行金鑰，整段貼給對方。格式與規則都用console/activation.py，簽得出來的，對方一定驗得過。
"""
import argparse
import datetime
import os
import secrets
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "console"))
import activation  # noqa: E402


def serial(trial, on):
    return f"{'XCT' if trial else 'XCK'}-{on.year}-{secrets.token_hex(4).upper()}"


def main():
    ap = argparse.ArgumentParser()
    for a in ("key", "kid", "kind", "to"):
        ap.add_argument("--" + a, required=True)
    ap.add_argument("--console-id")
    ap.add_argument("--expires")
    a = ap.parse_args()
    from cryptography.hazmat.primitives import serialization
    with open(a.key, "rb") as f:
        key = serialization.load_pem_private_key(f.read(), password=None)
    on = activation.today()
    trial = a.kind.startswith("trial-")
    expires = on + datetime.timedelta(days=activation.TRIAL_DAYS - 1) if trial else datetime.date.fromisoformat(a.expires or "")
    payload = {"kind": a.kind, "to": a.to.strip(), "issued": on.isoformat(), "expires": expires.isoformat(),
               "serial": serial(trial, on), "console_id": None if trial else a.console_id}
    tok = activation.make_token(payload, a.kid, key)
    p, why = activation.parse(tok)
    if not p:
        raise SystemExit(f"簽出來的金鑰驗不過：{why}（檢查私鑰、金鑰代號與種類是否對得上）")
    print(f"# {payload['serial']}，{'試用' if trial else '正式'}，{payload['to']}，到{payload['expires']}", file=sys.stderr)
    print(tok)


if __name__ == "__main__":
    main()
