#!/usr/bin/env python3
"""手機配對與加密協定的自我檢查：QR碼編碼、配對（指紋、核對數字、時效、次數、只收一支）、連線握手、
序號與重送、截斷、改過的密文、撤銷與帳號失效。手機端在這裡用Python照同一份規格做一遍，
網頁裡的那一份另外由瀏覽器走查確認互通。
跑法：python3 test_phone.py（需要cryptography，不連外）
"""
import hashlib
import json
import os
import sys

from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import phone  # noqa: E402
import qr  # noqa: E402

OK = True


def check(name, cond, detail=""):
    global OK
    print(f"[{'通過' if cond else '失敗'}] {name}" + (f"：{detail}" if detail and not cond else ""))
    OK = OK and bool(cond)


def refused(fn, kind=None):
    """應該被拒絕的動作：回拒絕時的phone.Bad，沒被拒絕回None。"""
    try:
        fn()
    except phone.Bad as exc:
        return exc if kind is None or getattr(exc, "kind", None) == kind else None
    return None


b64, unb64 = phone.b64, phone.unb64


class Phone:
    """手機那一端，照協定自己做一遍，不共用主控台那一側的流程。"""
    def __init__(self, hub, frag):
        raw = unb64(frag)
        self.hub, self.secret, self.fp = hub, raw[:16], raw[16:]
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.pub = phone.pub_bytes(self.key)
        self.pid = hashlib.sha256(b"xconsole-phone-pid" + self.secret).hexdigest()[:32]

    def hello(self, ip="1.1.1.1"):
        self.srv = unb64(self.hub.hello(self.pid, ip)["pub"])
        return hashlib.sha256(self.srv).digest()[:16] == self.fp

    def pair(self, name="我的手機", ip="1.1.1.1"):
        k = phone.hkdf(phone.dh(self.key, self.srv), self.secret, b"xconsole-phone-pair" + self.srv + self.pub, 36)
        self.pk, self.code = k[:32], f"{int.from_bytes(k[32:], 'big') % 1000000:06d}"
        box = AESGCM(self.pk).encrypt(b"pair" + bytes(8), json.dumps({"name": name}).encode(), self.pid.encode())
        return self.hub.pair(self.pid, b64(self.pub), b64(box), ip)

    def wait(self):
        r = self.hub.wait(self.pid)
        if r.get("box"):
            d = json.loads(AESGCM(self.pk).decrypt(b"done" + bytes(8), unb64(r["box"]), self.pid.encode()))
            self.device = d["device"]
            return d
        return r

    def open(self, ip="1.1.1.1"):
        eph = ec.generate_private_key(ec.SECP256R1())
        ep = phone.pub_bytes(eph)
        r = self.hub.open(self.device, b64(ep), ip)
        sp = unb64(r["eph"])
        salt = hashlib.sha256(self.device.encode() + self.pub + self.srv + ep + sp).digest()
        k = phone.hkdf(phone.dh(eph, sp) + phone.dh(eph, self.srv) + phone.dh(self.key, sp), salt, b"xconsole-phone-session", 64)
        self.c2s, self.s2c, self.sid, self.n, self.got = k[:32], k[32:], r["sid"], 0, -1
        return True

    def seal(self, obj, n=None):
        self.n = self.n + 1 if n is None else n
        box = AESGCM(self.c2s).encrypt(b"c2s\0" + self.n.to_bytes(8, "big"), json.dumps(obj).encode(), f"c2s|{self.sid}|{self.n}".encode())
        return {"sid": self.sid, "n": self.n, "box": b64(box)}

    def unseal(self, n, frame):
        aad = f"s2c|{self.sid}|{n}|{frame['i']}|{frame['e']}".encode()
        return json.loads(AESGCM(self.s2c).decrypt(b"s2c\0" + frame["c"].to_bytes(8, "big"), unb64(frame["b"]), aad))


class World:
    """假的帳號與裝置存放處、假時鐘。"""
    def __init__(self):
        self.now, self.rows = 1000.0, {}
        self.users = {"a@x": {"disabled": 0, "must_change": 0, "pw_changed": 5.0}, "b@x": {"disabled": 0, "must_change": 0, "pw_changed": 7.0}}
        self.hub = phone.Hub(load=lambda: [dict(v) for v in self.rows.values()], put=lambda d: self.rows.__setitem__(d["id"], dict(d)),
                             drop=lambda d: self.rows.pop(d["id"], None) is not None, account=self.users.get, clock=lambda: self.now)

    def paired(self, user="a@x"):
        p = self.hub.pair_start(user)
        ph = Phone(self.hub, p["frag"])
        ph.hello()
        ph.pair()
        self.hub.pair_answer(user, p["pid"], True, "測試機")
        ph.wait()
        return ph


def test_qr():
    url = "https://192.168.100.200:9400/phone.html#" + "A" * 43
    m = qr.matrix(url)
    n = len(m)
    check("QR碼是正方形，尺寸符合版本規則", n == len(m[0]) and (n - 17) % 4 == 0, n)
    finder = ["1111111", "1000001", "1011101", "1011101", "1011101", "1000001", "1111111"]
    at = lambda y, x: ["".join(str(int(v)) for v in row[x:x + 7]) for row in m[y:y + 7]]  # noqa: E731
    check("  三個角的定位圖形都在", at(0, 0) == finder and at(0, n - 7) == finder and at(n - 7, 0) == finder)
    check("  定時線黑白相間", all(m[6][i] == (i % 2 == 0) for i in range(8, n - 8)))
    check("  固定的黑點", m[n - 8][8] is True)
    # 標準附錄裡的例子：ECC M、遮罩5的格式資訊是100000011001110
    check("  格式資訊跟標準一致", qr.format_bits(5) == 0b100000011001110, bin(qr.format_bits(5)))
    check("  錯誤更正碼跟標準的例子一致", qr.ecc([32, 91, 11, 120, 209, 114, 220, 77, 67, 64, 236, 17, 236, 17, 236, 17], 10)
          == [196, 35, 39, 119, 235, 215, 231, 226, 93, 23])
    # 用已知正確的編碼器算好的雜湊：改到編碼邏輯會對不上
    for text, want in GOLD.items():
        got = hashlib.sha256("".join(str(int(v)) for row in qr.matrix(text, mask=3) for v in row).encode()).hexdigest()[:16]
        check(f"  跟已知正確的矩陣一致（{len(text)}字）", got == want, got)
    try:
        qr.matrix("x" * 400)
        check("太長的內容講清楚", False)
    except ValueError as exc:
        check("太長的內容講清楚", "太長" in str(exc))


# 鍵是內容，值是同內容、ECC M、byte模式、遮罩3的矩陣雜湊前16碼
GOLD = {"https://h/p#aB3-_xYzaB3-_x": "ce8f88c691fa1278", "https://h/p#" + "aB3-_xYz" * 9: "68aa2cf31ecf5051",
        ("https://h/p#" + "aB3-_xYz" * 14)[:123]: "32421af408b53d9f", ("https://h/p#" + "aB3-_xYz" * 26)[:213]: "f0566ea4770dd750"}


def test_pair():
    w = World()
    p = w.hub.pair_start("a@x")
    check("配對碼放在網址片段，長度固定", len(unb64(p["frag"])) == 32, p)
    ph = Phone(w.hub, p["frag"])
    check("主控台的公鑰對得上QR碼裡的指紋", ph.hello())
    check("  公鑰那一步的回應不帶配對碼", p["frag"] not in json.dumps(w.hub.hello(ph.pid, "1.1.1.1")))
    check("電腦端在手機還沒來時顯示等待", w.hub.pair_state("a@x", p["pid"])["state"] == "wait")
    ph.pair("阿明的手機")
    st = w.hub.pair_state("a@x", p["pid"])
    check("手機到了：電腦與手機的六位數字一樣", st["state"] == "confirm" and st["code"] == ph.code and st["name"] == "阿明的手機", st)
    check("  還沒按同意前手機拿不到結果，也沒有存下裝置", ph.wait() == {"state": "confirm"} and not w.rows)
    check("別人的帳號看不到也不能替他同意", refused(lambda: w.hub.pair_state("b@x", p["pid"])) and refused(lambda: w.hub.pair_answer("b@x", p["pid"], True, "")))
    other = Phone(w.hub, p["frag"])
    other.hello("2.2.2.2")
    check("同一個QR碼第二支手機進不來", refused(lambda: other.pair("另一支", "2.2.2.2")))
    w.hub.pair_answer("a@x", p["pid"], True, "辦公室")
    d = ph.wait()
    check("按同意之後手機拿到裝置編號與主控台名稱", d["device"] in w.rows and d["console"] == "辦公室", d)
    check("  配對碼用過就失效", refused(lambda: w.hub.pair_answer("a@x", p["pid"], True, "")))
    row = w.rows[d["device"]]
    check("  存下來的只有手機的公鑰，沒有配對碼與工作階段金鑰", row["pub"] == b64(ph.pub) and b64(ph.secret) not in json.dumps(row) and b64(ph.pk) not in json.dumps(row))

    p = w.hub.pair_start("a@x")
    ph = Phone(w.hub, p["frag"])
    ph.hello()
    ph.pair()
    w.hub.pair_answer("a@x", p["pid"], False, "")
    check("電腦按拒絕：手機知道被拒絕，沒有存下裝置", ph.wait() == {"state": "rejected"} and len(w.rows) == 1)

    p = w.hub.pair_start("a@x")
    ph = Phone(w.hub, p["frag"])
    w.now += phone.PAIR_TTL + 1
    check("QR碼過期就不能用", refused(ph.hello) and refused(lambda: w.hub.pair_state("a@x", p["pid"])))

    p = w.hub.pair_start("a@x")
    p2 = w.hub.pair_start("a@x")
    check("重新顯示QR碼，前一個就作廢", refused(lambda: w.hub.pair_state("a@x", p["pid"])) and w.hub.pair_state("a@x", p2["pid"])["state"] == "wait")

    # 只知道查詢編號、不知道配對碼的人
    bad = Phone(w.hub, p2["frag"])
    bad.hello()
    bad.secret = os.urandom(16)
    n = sum(1 for i in range(phone.PAIR_TRIES) if refused(lambda: bad.pair(ip=f"9.9.9.{i}")))
    good = Phone(w.hub, p2["frag"])
    check("配對碼錯五次就作廢，真的手機也不能再用", n == phone.PAIR_TRIES and refused(good.hello))

    for i in range(phone.GUESS_MAX):
        refused(lambda: w.hub.hello(os.urandom(16).hex(), "6.6.6.6"))
    p3 = w.hub.pair_start("a@x")
    late = Phone(w.hub, p3["frag"])
    e = refused(lambda: late.hello("6.6.6.6"))
    check("同一個來源一直猜：擋下來一段時間", e is not None and e.code == 429, e)
    check("  別的來源不受影響", late.hello("7.7.7.7"))
    w.now += phone.GUESS_WINDOW + 1
    check("送來的公鑰不是曲線上的點：拒絕，不會出錯", refused(lambda: w.hub.pair(w.hub.pair_start("a@x")["pid"], b64(b"\4" + b"\1" * 64), b64(b"x" * 40), "1.1.1.1")))

    w.rows.clear()
    for i in range(phone.DEVICE_MAX):
        w.paired()
    check("每個人的手機數有上限", refused(lambda: w.hub.pair_start("a@x")) is not None and w.hub.pair_start("b@x"))


def test_session():
    w = World()
    ph = w.paired()
    ph.open()
    dev, sess, n, msg = w.hub.receive(ph.seal({"op": "home"}))
    check("加密的訊息解得開，認得出是哪支手機", dev["id"] == ph.device and dev["user"] == "a@x" and msg == {"op": "home"})
    frame = w.hub.frame(sess, n, 0, True, {"ok": 1, "text": "機密內容"})
    check("回應是密文", "機密內容" not in json.dumps(frame, ensure_ascii=False))
    check("  手機解得開", ph.unseal(n, frame) == {"ok": 1, "text": "機密內容"})

    def broken(fn):
        try:
            fn()
            return False
        except Exception:  # noqa: BLE001  # 解密失敗的例外種類由程式庫決定
            return True
    check("  把結束標記改掉就解不開（截斷看得出來）", broken(lambda: ph.unseal(n, {**frame, "e": 0})))
    check("  把回應搬到別的請求就解不開", broken(lambda: ph.unseal(n + 1, frame)))
    f2 = w.hub.frame(sess, n, 1, True, {"a": 1})
    check("  每一格的計數都不同，不重複使用", f2["c"] != frame["c"])

    m = ph.seal({"op": "x"})
    w.hub.receive(m)
    check("同一則再送一次：拒絕", refused(lambda: w.hub.receive(m), "replay"))
    a, b = ph.seal({"op": "1"}), ph.seal({"op": "2"})
    w.hub.receive(b)
    check("先後顛倒但沒用過的序號：收", w.hub.receive(a)[3] == {"op": "1"})
    ph.n += phone.WINDOW + 5
    w.hub.receive(ph.seal({"op": "3"}))
    check("太舊的序號：拒絕", refused(lambda: w.hub.receive(ph.seal({"op": "old"}, n=5)), "replay"))
    ph.n += phone.WINDOW + 50
    t = ph.seal({"op": "x"})
    bad = {**t, "box": b64(unb64(t["box"])[:-1] + b"\0")}
    check("改過的密文：拒絕，而且不占用序號", refused(lambda: w.hub.receive(bad)) and w.hub.receive(t)[3] == {"op": "x"})
    for junk in ({}, {"sid": ph.sid}, {"sid": ph.sid, "n": "1", "box": "x"}, {"sid": ph.sid, "n": -1, "box": "AAAA"}, {"sid": 5, "n": 1, "box": 1},
                 {"sid": ph.sid, "n": 2 ** 80, "box": "AAAA"}, {"sid": ph.sid, "n": True, "box": "AAAA"}):
        if not refused(lambda: w.hub.receive(junk)):  # noqa: B023
            check("亂送的欄位：拒絕", False, junk)
    check("不認得的工作階段：請手機重新接上", refused(lambda: w.hub.receive({"sid": "0" * 32, "n": 1, "box": "AAAA"}), "again"))

    old = ph.sid
    ph.open()
    check("同一支手機可以重新接上，換一把新的金鑰", ph.sid != old and w.hub.receive(ph.seal({"op": "y"}))[3] == {"op": "y"})
    w2 = World()
    w2.rows = w.rows
    ph.hub = w2.hub
    check("主控台重開之後舊的工作階段不認得", refused(lambda: w2.hub.receive(ph.seal({"op": "y"})), "again"))
    ph.open()
    check("  重新握手就能用", w2.hub.receive(ph.seal({"op": "y"}))[3] == {"op": "y"})

    # 沒有手機私鑰的人：拿得到工作階段編號，但一句話都送不進來，也不會擠掉真的手機
    ph.hub = w.hub
    ph.open()
    w.hub.receive(ph.seal({"op": "y"}))
    fake = Phone(w.hub, b64(bytes(32)))
    fake.device, fake.srv = ph.device, ph.srv
    fake.open("8.8.8.1")
    check("冒充別人的手機編號：訊息解不開", refused(lambda: w.hub.receive(fake.seal({"op": "home"}))))
    for i in range(phone.PENDING_MAX + 20):
        refused(lambda: fake.open(f"8.8.{i % 200}.2"))
    check("  一直開假的連線也擠不掉真的手機", w.hub.receive(ph.seal({"op": "y"}))[3] == {"op": "y"})
    check("  假連線的數量有上限", len(w.hub.sessions) <= phone.PENDING_MAX + phone.SESSIONS_PER_DEVICE, len(w.hub.sessions))


def test_revoke():
    w = World()
    ph = w.paired()
    ph.open()
    sess = w.hub.receive(ph.seal({"op": "x"}))[1]
    check("別人不能撤銷我的手機", refused(lambda: w.hub.revoke("b@x", ph.device)) and ph.device in w.rows)
    check("別人不能改名", refused(lambda: w.hub.rename("b@x", ph.device, "x")))
    w.hub.rename("a@x", ph.device, "公務手機")
    check("改名", w.hub.listing("a@x")[0]["name"] == "公務手機" and w.hub.listing("b@x") == [])
    check("  清單不帶任何金鑰", not {"pub", "spriv", "spub"} & set(w.hub.listing("a@x")[0]))
    w.hub.revoke("a@x", ph.device)
    check("撤銷之後這一條連線立刻失效", refused(lambda: w.hub.receive(ph.seal({"op": "x"}))) and refused(lambda: w.hub.alive(sess), "gone"))
    check("  也不能重新接上", refused(ph.open, "gone"))

    for name, change in (("停用帳號", {"disabled": 1}), ("要先改密碼", {"must_change": 1}), ("改過密碼", {"pw_changed": 99.0})):
        w = World()
        ph = w.paired()
        ph.open()
        sess = w.hub.receive(ph.seal({"op": "x"}))[1]
        w.users["a@x"].update(change)
        check(f"{name}：正在進行的串流也斷", refused(lambda: w.hub.alive(sess), "gone"))
        check(f"  {name}：下一則就失效", refused(lambda: w.hub.receive(ph.seal({"op": "x"})), "gone"))
    w = World()
    ph = w.paired()
    ph.open()
    w.users.pop("a@x")
    check("帳號刪除：失效", refused(lambda: w.hub.receive(ph.seal({"op": "x"})), "gone"))


if __name__ == "__main__":
    test_qr()
    test_pair()
    test_session()
    test_revoke()
    print("\n全部通過" if OK else "\n有項目失敗")
    sys.exit(0 if OK else 1)
