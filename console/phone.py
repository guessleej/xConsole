"""手機配對與應用層加密：只有協定與工作階段，不碰HTTP、資料庫與權限。

手機直接連主控台，中間可能有解開TLS的反向代理，所以內容自己再加密一次：
配對碼只在QR碼的網址片段裡（瀏覽器不會送出片段），手機用它核對主控台公鑰的指紋；
雙方以P-256交換金鑰，每次連線再換一組臨時金鑰，訊息用AES-256-GCM。
"""
import base64
import hashlib
import json
import secrets
import threading
import time
from collections import OrderedDict

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

PAIR_TTL = 300
PAIR_TRIES = 5
DEVICE_MAX = 10
NAME_MAX = 40
WINDOW = 256                       # 序號可以晚到多少則還收
SESSION_IDLE = 12 * 3600
SESSIONS_PER_DEVICE = 4
PENDING_MAX = 64                   # 還沒證明自己有手機私鑰的連線最多幾條
PENDING_TTL = 60
GUESS_MAX, GUESS_WINDOW = 20, 600
OPEN_MAX, OPEN_WINDOW = 60, 60
SEEN_EVERY = 60                    # 上次使用的時間多久存一次


class Bad(Exception):
    """kind：again＝重新握手就好、gone＝這支手機已經不能用、replay＝重複的訊息。"""
    def __init__(self, msg, code=400, kind=None):
        super().__init__(msg)
        self.code, self.kind = code, kind


def b64(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def unb64(text):
    if not isinstance(text, str):
        raise Bad("格式不對")
    try:
        return base64.b64decode(text + "=" * (-len(text) % 4), altchars=b"-_", validate=True)
    except ValueError as exc:
        raise Bad("格式不對") from exc


def pub_bytes(key):
    return key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)


def dh(key, pub):
    try:
        return key.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), pub))
    except ValueError as exc:
        raise Bad("公鑰不對") from exc


def hkdf(ikm, salt, info, n):
    return HKDF(hashes.SHA256(), n, salt, info).derive(ikm)


def _new_key():
    return ec.generate_private_key(ec.SECP256R1())


def _dump_key(key):
    return b64(key.private_bytes(serialization.Encoding.DER, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))


def _load_key(text):
    return serialization.load_der_private_key(unb64(text), None)


def clean_name(name):
    name = " ".join("".join(c for c in str(name or "") if c.isprintable()).split())
    return name[:NAME_MAX] or "手機"


class _Limit:
    """每個來源在一段時間內的次數。"""
    def __init__(self, most, window, clock):
        self.most, self.window, self.clock, self.hits = most, window, clock, OrderedDict()

    def over(self, key):
        t, n = self.hits.get(key, (0, 0))
        return n >= self.most and self.clock() - t < self.window

    def add(self, key):
        t, n = self.hits.pop(key, (0, 0))
        now = self.clock()
        self.hits[key] = (t, n + 1) if now - t < self.window else (now, 1)
        while len(self.hits) > 2000:
            self.hits.popitem(last=False)


class Session:
    def __init__(self, device, c2s, s2c, now):
        self.id, self.device = secrets.token_hex(16), device
        self.c2s, self.s2c = AESGCM(c2s), AESGCM(s2c)
        self.top, self.seen, self.sent = -1, 0, 0
        self.at, self.proven, self.lock = now, False, threading.Lock()

    def take(self, n):
        """滑動視窗：用過的、太舊的序號回False。呼叫端已經驗過密文。"""
        with self.lock:
            if n > self.top:
                self.seen = (self.seen << min(n - self.top, WINDOW) | 1) & ((1 << WINDOW) - 1)
                self.top = n
                return True
            back = self.top - n
            if back >= WINDOW or self.seen >> back & 1:
                return False
            self.seen |= 1 << back
            return True


class Hub:
    """load()→全部裝置、put(裝置)、drop(裝置)→有沒有刪到、account(帳號)→那一列或None。"""
    def __init__(self, load, put, drop, account, clock=time.time):
        self.load, self.put, self.drop, self.account, self.clock = load, put, drop, account, clock
        self.lock = threading.RLock()
        self.pairs, self.sessions = {}, OrderedDict()
        self.guesses, self.opens = _Limit(GUESS_MAX, GUESS_WINDOW, clock), _Limit(OPEN_MAX, OPEN_WINDOW, clock)

    # ---- 裝置
    def device(self, did):
        return next((d for d in self.load() if d["id"] == did), None)

    def _own(self, user, did):
        d = self.device(did)
        if not d or d["user"] != user:
            raise Bad("沒有這支手機", 404)
        return d

    def _check(self, d):
        """每一則訊息都重查：撤銷、停用、改密碼立刻生效，不必等工作階段到期。"""
        row = self.account(d["user"]) if d else None
        if not row or row.get("disabled") or row.get("must_change") or row.get("pw_changed") != d["pw_changed"]:
            raise Bad("這支手機的連線已經失效：可能被撤銷、帳號停用，或改過密碼。請在電腦上重新配對", 403, "gone")
        return d

    def listing(self, user):
        return [{k: d.get(k) for k in ("id", "name", "created", "last")} for d in self.load() if d["user"] == user]

    def rename(self, user, did, name):
        self.put({**self._own(user, did), "name": clean_name(name)})

    def revoke(self, user, did):
        with self.lock:
            d = self._own(user, did)
            self.drop(d)
            self._cut(did)
        return d

    def revoke_user(self, user):
        with self.lock:
            mine = [d for d in self.load() if d["user"] == user]
            for d in mine:
                self.drop(d)
                self._cut(d["id"])
            for pid in [k for k, p in self.pairs.items() if p["user"] == user]:
                del self.pairs[pid]
        return len(mine)

    def _cut(self, did):
        for sid in [k for k, s in self.sessions.items() if s.device == did]:
            del self.sessions[sid]

    def close_all(self):
        with self.lock:
            self.sessions.clear()
            self.pairs.clear()

    # ---- 配對
    def _pair(self, pid, user=None):
        p = self.pairs.get(pid) if isinstance(pid, str) else None
        if p and self.clock() - p["at"] > PAIR_TTL:
            del self.pairs[pid]
            p = None
        if not p or (user is not None and p["user"] != user):
            raise Bad("這個QR碼已經過期或用過了，請在電腦上重新顯示一個", 404)
        return p

    def pair_start(self, user):
        with self.lock:
            if sum(d["user"] == user for d in self.load()) >= DEVICE_MAX:
                raise Bad(f"一個帳號最多{DEVICE_MAX}支手機，請先撤銷不用的")
            for pid in [k for k, p in self.pairs.items() if p["user"] == user or self.clock() - p["at"] > PAIR_TTL]:
                del self.pairs[pid]
            secret, key = secrets.token_bytes(16), _new_key()
            pid = hashlib.sha256(b"xconsole-phone-pid" + secret).hexdigest()[:32]
            self.pairs[pid] = {"user": user, "secret": secret, "key": key, "at": self.clock(), "bad": 0, "state": "wait"}
            return {"pid": pid, "frag": b64(secret + hashlib.sha256(pub_bytes(key)).digest()[:16]), "ttl": PAIR_TTL}

    def pair_state(self, user, pid):
        with self.lock:
            p = self._pair(pid, user)
            return {"state": p["state"], "left": max(0, int(PAIR_TTL - (self.clock() - p["at"]))),
                    **({"code": p["code"], "name": p["name"]} if p["state"] == "confirm" else {})}

    def pair_cancel(self, user, pid):
        with self.lock:
            self._pair(pid, user)
            del self.pairs[pid]

    def _guess(self, pid, ip):
        if self.guesses.over(ip):
            raise Bad("試太多次了，請10分鐘後再掃一次QR碼", 429)
        try:
            return self._pair(pid)
        except Bad:
            self.guesses.add(ip)
            raise

    def hello(self, pid, ip):
        with self.lock:
            return {"pub": b64(pub_bytes(self._guess(pid, ip)["key"]))}

    def pair(self, pid, pub, box, ip):
        with self.lock:
            p = self._guess(pid, ip)
            if p["state"] != "wait":
                raise Bad("已經有一支手機在用這個QR碼了，請在電腦上重新顯示一個", 409)
            raw, mine = unb64(pub), pub_bytes(p["key"])
            k = hkdf(dh(p["key"], raw), p["secret"], b"xconsole-phone-pair" + mine + raw, 36)
            try:
                said = json.loads(AESGCM(k[:32]).decrypt(b"pair" + bytes(8), unb64(box), pid.encode()))
            except (InvalidTag, ValueError) as exc:
                self.guesses.add(ip)
                p["bad"] += 1
                if p["bad"] >= PAIR_TRIES:
                    del self.pairs[pid]
                raise Bad("配對碼不對，請重新掃一次QR碼", 403) from exc
            p.update(state="confirm", k=k[:32], phone=raw, name=clean_name(said.get("name") if isinstance(said, dict) else ""),
                     code=f"{int.from_bytes(k[32:], 'big') % 1000000:06d}")
            return {"state": "confirm"}

    def pair_answer(self, user, pid, ok, console):
        """電腦上的人核對數字之後按同意或拒絕。同意才存下裝置。"""
        with self.lock:
            p = self._pair(pid, user)
            if p["state"] != "confirm":
                raise Bad("手機還沒連上，或已經回答過了", 409)
            if not ok:
                p["state"] = "rejected"
                return None
            row = self.account(user) or {}
            now = self.clock()
            d = {"id": secrets.token_hex(16), "user": user, "name": p["name"], "pub": b64(p["phone"]), "spriv": _dump_key(p["key"]),
                 "spub": b64(pub_bytes(p["key"])), "pw_changed": row.get("pw_changed"), "created": now, "last": now}
            self.put(d)
            done = json.dumps({"state": "done", "device": d["id"], "user": user, "console": console}, ensure_ascii=False).encode()
            p.update(state="done", box=b64(AESGCM(p["k"]).encrypt(b"done" + bytes(8), done, pid.encode())))
            return d

    def wait(self, pid):
        with self.lock:
            p = self._pair(pid)
            return {"state": p["state"], **({"box": p["box"]} if p["state"] == "done" else {})}

    # ---- 連線
    def open(self, did, eph, ip):
        """交換臨時金鑰。這一步誰都能做，所以先算未證明的；解得開第一則訊息才算這支手機。"""
        with self.lock:
            if self.opens.over(ip):
                raise Bad("連線太頻繁，請一分鐘後再試", 429)
            self.opens.add(ip)
            d = self.device(did) if isinstance(did, str) else None
            if not d:
                raise Bad("這支手機已經被撤銷，請在電腦上重新配對", 403, "gone")
            pe, ps, static, key = unb64(eph), unb64(d["pub"]), _load_key(d["spriv"]), _new_key()
            se = pub_bytes(key)
            salt = hashlib.sha256(did.encode() + ps + unb64(d["spub"]) + pe + se).digest()
            k = hkdf(dh(key, pe) + dh(static, pe) + dh(key, ps), salt, b"xconsole-phone-session", 64)
            now = self.clock()
            s = Session(did, k[:32], k[32:], now)
            for sid, old in list(self.sessions.items()):
                if now - old.at > (SESSION_IDLE if old.proven else PENDING_TTL):
                    del self.sessions[sid]
            pending = [sid for sid, old in self.sessions.items() if not old.proven]
            for sid in pending[:max(0, len(pending) - PENDING_MAX + 1)]:
                del self.sessions[sid]
            self.sessions[s.id] = s
            return {"sid": s.id, "eph": b64(se)}

    def receive(self, msg):
        """一則手機送來的訊息 → (裝置, 工作階段, 序號, 內容)。"""
        sid, n = msg.get("sid"), msg.get("n")
        if not isinstance(sid, str) or type(n) is not int or not 0 <= n < 2 ** 53:
            raise Bad("格式不對")
        box = unb64(msg.get("box"))
        with self.lock:
            s = self.sessions.get(sid)
            if not s or self.clock() - s.at > SESSION_IDLE:
                raise Bad("連線已經過期，重新接上", 409, "again")
        d = self.alive(s)
        try:
            said = json.loads(s.c2s.decrypt(b"c2s\0" + n.to_bytes(8, "big"), box, f"c2s|{sid}|{n}".encode()))
        except (InvalidTag, ValueError) as exc:
            raise Bad("訊息解不開", 403) from exc
        if not s.take(n):
            raise Bad("這一則已經收過了", 409, "replay")
        if not isinstance(said, dict):
            raise Bad("格式不對")
        now = self.clock()
        with self.lock:
            s.at = now
            if not s.proven:
                s.proven = True
                mine = [k for k, o in self.sessions.items() if o.device == s.device and o.proven]
                for old in mine[:-SESSIONS_PER_DEVICE]:
                    del self.sessions[old]
            if now - (d.get("last") or 0) > SEEN_EVERY:
                fresh = self.device(d["id"])
                if fresh:
                    self.put({**fresh, "last": now})
        return d, s, n, said

    def alive(self, s):
        """串流中途也要重查：撤銷之後正在送的也要斷。"""
        d = self._check(self.device(s.device))
        if s.id not in self.sessions:
            raise Bad("連線已經過期，重新接上", 409, "again")
        return d

    def frame(self, s, n, i, end, obj):
        """回應的一格。附加資料綁請求序號、第幾格與是不是最後一格：調換、截斷都解不開或看得出來。"""
        with s.lock:
            c, s.sent = s.sent, s.sent + 1
        box = s.s2c.encrypt(b"s2c\0" + c.to_bytes(8, "big"), json.dumps(obj, ensure_ascii=False).encode(), f"s2c|{s.id}|{n}|{i}|{int(end)}".encode())
        return {"c": c, "i": i, "e": int(end), "b": b64(box)}
