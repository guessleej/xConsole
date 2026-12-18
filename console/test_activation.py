"""使用金鑰：裝好自動試用30天、驗簽、種類、到期、綁主控台、試用只能一次、CI測試金鑰只在設了環境變數時才認。
跑法：python3 console/test_activation.py"""
import datetime
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from cryptography.hazmat.primitives import serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: E402

import activation as a  # noqa: E402

os.environ.pop("XCONSOLE_TEST_ACTIVATION", None)


def pub(k):
    return k.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw).hex()


TRIAL, FORMAL = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
KEYS = {"t": (pub(TRIAL), ("trial-desktop", "trial-server")), "k": (pub(FORMAL), a.KINDS)}
CID, OTHER = "0f3c5a7e-1b2d-4c6e-8a9b-0c1d2e3f4a5b", "1f3c5a7e-1b2d-4c6e-8a9b-0c1d2e3f4a5b"
D = datetime.date(2026, 12, 15)


def tok(kind="trial-desktop", kid="t", key=TRIAL, days=29, cid=None, serial="XCT-2026-AAAAAA"):
    return a.make_token({"kind": kind, "to": "someone@cloudinfo.com.tw", "issued": D.isoformat(),
                         "expires": (D + datetime.timedelta(days=days)).isoformat(), "serial": serial, "console_id": cid}, kid, key)


def act(edition="desktop"):
    return a.Activation(tempfile.mkdtemp(), edition, CID, KEYS, auto_trial=False)


# 裝好自動試用30天：第一次問就起算、記在檔案裡，重開照樣算同一段；到期前7天提醒，到期只能看
d = datetime.timedelta
f = a.Activation(tempfile.mkdtemp(), "desktop", CID, KEYS)
st = f.state(D)
assert st["active"] and st["auto"] and st["trial"] and st["days_left"] == 30 and st["message"] is None and st["trial_used"], st
g = a.Activation(os.path.dirname(f.path), "desktop", CID, KEYS)
assert g.state(D + d(5))["days_left"] == 25 and g.active(D + d(30)) and "今天到期" in g.state(D + d(30))["message"]
assert "還剩7天" in g.state(D + d(23))["message"] and g.state(D + d(22))["message"] is None
assert not g.active(D + d(31)) and "30天試用已在" in g.state(D + d(31))["message"]
assert "已經在試用了" in g.apply(tok(), D)[1]                                                   # 自動試用算那一次
st, why = g.apply(tok("desktop", "k", FORMAL, 365, CID, "XCK-2026-000009"), D + d(40))
assert why is None and st["active"] and not st["auto"] and not st["trial"], (st, why)
# 用過試用金鑰的（舊版就套過）不再給自動試用；試用金鑰到期就是到期
h = act()
h.apply(tok(days=3), D)
assert not a.Activation(os.path.dirname(h.path), "desktop", CID, KEYS).active(D + d(10))


# 正常的試用金鑰：可以用，到期前7天提醒，到期當天還能用、隔天只能看
x = act()
assert not x.active(D) and x.state(D)["message"].startswith("還沒輸入金鑰")
st, why = x.apply(tok(), D)
assert why is None and st["active"] and st["trial"] and st["days_left"] == 29 and st["message"] is None, (st, why)
assert x.state(D + datetime.timedelta(days=23))["message"] and x.active(D + datetime.timedelta(days=29))
assert not x.active(D + datetime.timedelta(days=30)) and "購買正式金鑰" in x.state(D + datetime.timedelta(days=30))["message"]
# 存進檔案：重開主控台照樣認得
y = a.Activation(os.path.dirname(x.path), "desktop", CID, KEYS)
assert y.active(D)

# 同一台試用只能一次；同一把重輸可以，換一把不行；正式金鑰可以
assert x.apply(tok(), D)[1] is None
assert "只能試用一次" in x.apply(tok(serial="XCT-2026-BBBBBB"), D)[1]
st, why = x.apply(tok("desktop", "k", FORMAL, 365, CID, "XCK-2026-000001"), D)
assert why is None and st["active"] and not st["trial"]

# 驗不過的各種情況
x = act()
t = tok()
body = t.split(".")
assert "驗不過" in x.apply(".".join(body[:3] + [body[2][:86]]), D)[1]                    # 簽章換成別段
assert "不認得" in a.parse(tok().replace(body[1], "eno"), KEYS)[1]
assert "不是xConsole的金鑰" in x.apply("hello", D)[1] and "沒有輸入" in x.apply("  ", D)[1]
assert "伺服器版" in act("server").apply(tok(), D)[1]                                     # 桌面版的金鑰不能用在伺服器版
assert "簽章不能用" in x.apply(tok("desktop", "t", TRIAL, 365, CID, "XCK-2026-000002"), D)[1]   # 試用那把簽不出正式金鑰
assert "另一台主控台" in x.apply(tok("desktop", "k", FORMAL, 365, OTHER, "XCK-2026-000003"), D)[1]
assert "已在" in x.apply(tok(days=5), D + datetime.timedelta(days=6))[1]                  # 已過期的不收
try:
    tok(days=31)
    raise AssertionError("試用金鑰超過30天不該簽得出來")
except ValueError:
    pass
try:
    tok("desktop", "k", FORMAL, 365, None, "XCK-2026-000004")
    raise AssertionError("正式金鑰不綁主控台不該簽得出來")
except ValueError:
    pass
# 金鑰中間被貼進換行或空白（從信件複製常見）照樣收
assert x.apply(t[:40] + "\n " + t[40:], D)[1] is None

# CI的測試金鑰：沒設環境變數不認，設了才認，而且挑這一版的那把
test_key = Ed25519PrivateKey.generate()
real = a.TEST_KEYS
a.TEST_KEYS = {"xcloudinfo-test": (pub(test_key), a.KINDS)}
both = ",".join(a.make_token({"kind": k, "to": "CI", "issued": "2026-12-15", "expires": "2099-12-31",
                              "serial": f"XCK-2026-TEST{n}0", "console_id": None}, "xcloudinfo-test", test_key)
                for n, k in enumerate(("desktop", "server")))
z = a.Activation(tempfile.mkdtemp(), "server", CID, auto_trial=False)
assert not z.active(D)
os.environ["XCONSOLE_TEST_ACTIVATION"] = both
assert z.active(D) and z.state(D)["kind"] == "server"
assert a.Activation(tempfile.mkdtemp(), "desktop", CID).state(D)["kind"] == "desktop"
os.environ.pop("XCONSOLE_TEST_ACTIVATION")
assert not z.active(D)
# 裝成系統服務的主控台（CI的實際安裝驗收）：狀態資料夾有標記檔才認測試金鑰，金鑰照一般流程輸入
srv = tempfile.mkdtemp()
m = a.Activation(srv, "server", CID, auto_trial=False)
assert m.apply(both.split(",")[1], D)[0] is None
open(os.path.join(srv, a.CI_MARK), "w").close()
assert m.apply(both.split(",")[0], D)[1] and m.apply(both.split(",")[1], D)[1] is None and m.active(D)
os.remove(os.path.join(srv, a.CI_MARK))
assert not m.active(D)
a.TEST_KEYS = real

# 正式公鑰：格式對
for kid, (h, kinds) in {**a.KEYS, **a.TEST_KEYS}.items():
    assert len(bytes.fromhex(h)) == 32 and set(kinds) <= set(a.KINDS), kid
assert set(a.KEYS["xcloudinfo-trial-2026-12"][1]) == {"trial-desktop", "trial-server"}

print("使用金鑰測試全部通過")
