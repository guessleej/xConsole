"""xConsole的使用金鑰：裝好就自動試用30天，之後要輸入金鑰才能操作，沒有或過期就只能看、不能改。

自動試用：這台第一次問金鑰狀態、又沒有任何金鑰時，從那天起算30天，起算日記在activation.json。
自動試用算這台的那一次試用，用過就不能再套下載網頁的試用金鑰。

金鑰是一行文字：XCK1.<內容>.<簽章>，內容與簽章都是base64url。簽的是內容的原始位元組，
所以簽發端（Python或網頁的Pages Function）不必跟這裡用同一套JSON排版。

兩把簽章金鑰分開：
  試用金鑰（trial）：放在下載網頁自動簽發，只能簽30天以內、不綁主控台的試用金鑰。
  正式金鑰（key）：只在云碩保管的離線機器上用，簽正式金鑰，綁主控台識別碼。
試用金鑰那把就算外洩，也只能簽出30天的試用，簽不出正式金鑰。

金鑰是授權與合約的依據，不是防盜機制：核心是公開原始碼，改得掉驗證步驟的人擋不住。
"""
import base64
import datetime
import json
import os
import re
import tempfile
import threading

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

PREFIX = "XCK1"
TRIAL_DAYS = 30
REMIND_DAYS = 7
MAX_LEN = 2048
EDITIONS = ("desktop", "server")
KINDS = ("trial-desktop", "trial-server", "desktop", "server")
DATE_RX = re.compile(r"\d{4}-\d{2}-\d{2}")
SERIAL_RX = re.compile(r"XC[TK]-\d{4}-[0-9A-Z]{6,10}")
CONSOLE_RX = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")
TPE = datetime.timezone(datetime.timedelta(hours=8))

# 公鑰（Ed25519 hex）與它能簽的金鑰種類
KEYS = {
    "xcloudinfo-trial-2026-12": ("a4b66bc50ac94fa0fe09390098e93762fd300606950f08ff0a5af94f4ea9e406", ("trial-desktop", "trial-server")),
    "xcloudinfo-key-2026-12": ("e46d14d0d16dabc526845c2c18918c9c0e626bdc685bb8e7bdda7ece7727d0b9", KINDS),
}
# CI用的測試金鑰：只在設了環境變數XCONSOLE_TEST_ACTIVATION，或狀態資料夾裡有CI_MARK這個檔時才認。
# 環境變數的值是用它簽的金鑰（逗號隔開），或任意值＝讀原始碼的test/fixtures裡那份（安裝包不含test資料夾）；
# 標記檔給CI的實際安裝驗收用：裝成系統服務的主控台拿不到CI的環境變數，驗收腳本放標記檔再照一般流程輸入測試金鑰
TEST_KEYS = {"xcloudinfo-test": ("586c3b78c10a8ee5be27a57f96814f8bcb7952cf966ef8205bb110aa93d7d42d", KINDS)}

PAGE = "https://xconsole.xcloudai.ai/#trial"
CI_MARK = "ci-test-activation"
TEST_TOKENS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "test", "fixtures", "activation-test-tokens.txt")


def today():
    return datetime.datetime.now(TPE).date()


def _b64d(s):
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _date(v, name):
    if not isinstance(v, str) or not DATE_RX.fullmatch(v):
        raise ValueError(f"{name}要是YYYY-MM-DD")
    return datetime.date.fromisoformat(v)


def check_fields(p, test=False):
    """內容的格式規則。簽發與驗證共用：簽得出來的，這裡一定收。test＝CI的測試金鑰，正式種類也不綁主控台。"""
    if not isinstance(p, dict) or set(p) != {"kind", "to", "issued", "expires", "serial", "console_id"}:
        raise ValueError("欄位不對")
    if p["kind"] not in KINDS:
        raise ValueError("金鑰種類不對")
    if not isinstance(p["to"], str) or not 1 <= len(p["to"].strip()) <= 120:
        raise ValueError("使用者名稱要1到120字")
    issued, expires = _date(p["issued"], "簽發日"), _date(p["expires"], "到期日")
    if expires < issued:
        raise ValueError("到期日早於簽發日")
    if not isinstance(p["serial"], str) or not SERIAL_RX.fullmatch(p["serial"]):
        raise ValueError("序號格式不對")
    trial = p["kind"].startswith("trial-")
    if trial:
        if p["console_id"] is not None:
            raise ValueError("試用金鑰不綁主控台")
        if (expires - issued).days > TRIAL_DAYS:
            raise ValueError(f"試用金鑰最多{TRIAL_DAYS}天")
    elif not (test and p["console_id"] is None) and not (isinstance(p["console_id"], str) and CONSOLE_RX.fullmatch(p["console_id"])):
        raise ValueError("正式金鑰要綁主控台識別碼")


def _keys():
    return {**KEYS, **TEST_KEYS} if os.environ.get("XCONSOLE_TEST_ACTIVATION") else KEYS


def parse(token, keys=None):
    """驗簽並取出內容。回 (內容, None) 或 (None, 給人看的原因)。"""
    keys = _keys() if keys is None else keys
    token = "".join(str(token or "").split())
    if not token:
        return None, "沒有輸入金鑰"
    if len(token) > MAX_LEN or token.count(".") != 3 or not token.startswith(PREFIX + "."):
        return None, "這不是xConsole的金鑰，請整段複製云碩給你的金鑰（XCK1.開頭）"
    _, kid_b, body_b, sig_b = token.split(".")
    try:
        kid, body, sig = _b64d(kid_b).decode(), _b64d(body_b), _b64d(sig_b)
    except (ValueError, UnicodeDecodeError):
        return None, "金鑰內容不完整，請重新整段複製"
    if kid not in keys:
        return None, "這把金鑰這一版不認得，請更新xConsole或向云碩確認"
    pub, kinds = keys[kid]
    try:
        Ed25519PublicKey.from_public_bytes(bytes.fromhex(pub)).verify(sig, body)
        p = json.loads(body)
        check_fields(p, test=kid in TEST_KEYS)
    except InvalidSignature:
        return None, "金鑰驗不過：內容被改過或不是云碩簽發的，請重新複製一次"
    except (ValueError, TypeError) as ex:
        return None, f"金鑰內容不正確（{ex}），請向云碩重新取得"
    if p["kind"] not in kinds:
        return None, "這把金鑰的簽章不能用在這種金鑰上，請向云碩重新取得"
    return dict(p, kid=kid), None


def make_token(payload, kid, private_key):
    """簽發（云碩用；測試也用）。內容不對就丟ValueError，不簽出驗不過的金鑰。"""
    check_fields(payload, test=kid in TEST_KEYS)
    body = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    e = lambda b: base64.urlsafe_b64encode(b).decode().rstrip("=")  # noqa: E731
    return ".".join((PREFIX, e(kid.encode()), e(body), e(private_key.sign(body))))


class Activation:
    """這台主控台的金鑰。存在狀態資料夾的activation.json（不是機密：金鑰本身只是簽過名的授權內容）。"""

    def __init__(self, state_dir, edition, console_id, keys=None, auto_trial=True):
        if edition not in EDITIONS:
            raise ValueError("edition要是desktop或server")
        self.path = os.path.join(state_dir, "activation.json")
        self._mark = os.path.join(state_dir, CI_MARK)
        self.edition, self.console_id, self._keys, self._auto = edition, console_id, keys, auto_trial
        self._lock = threading.Lock()
        self._doc = self._read()

    def _read(self):
        try:
            with open(self.path, encoding="utf-8") as f:
                d = json.load(f)
            return d if isinstance(d, dict) else {}
        except (OSError, ValueError):
            return {}

    def _write(self, d):
        fd, tmp = tempfile.mkstemp(prefix="activation.", suffix=".tmp", dir=os.path.dirname(self.path))
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False)
        os.replace(tmp, self.path)

    def _check(self, token):
        keys = self._keys
        if keys is None and os.path.exists(self._mark):
            keys = {**KEYS, **TEST_KEYS}
        p, why = parse(token, keys)
        if not p:
            return None, why
        if p["kind"].removeprefix("trial-") != self.edition:
            return None, ("這是伺服器版的金鑰，這台是個人版（桌面版），請取得個人版的金鑰" if self.edition == "desktop"
                          else "這是個人版（桌面版）的金鑰，這台是伺服器版，請取得伺服器版的金鑰")
        if p["console_id"] and p["console_id"] != self.console_id:
            return None, f"這把金鑰是發給另一台主控台的（{p['console_id']}），這台是{self.console_id}，請向云碩依這台的識別碼重發"
        return p, None

    def _auto_trial(self, on):
        """沒有任何金鑰的這台：第一次問就開始30天試用；已經用過試用金鑰的不給。"""
        start = self._doc.get("auto_trial")
        if not start:
            if not self._auto or self._doc.get("trial"):
                return None
            with self._lock:
                start = self._doc.get("auto_trial")
                if not start:
                    start = on.isoformat()
                    d = dict(self._doc, auto_trial=start, trial="auto")
                    self._write(d)
                    self._doc = d
        try:
            begin = datetime.date.fromisoformat(start)
        except (TypeError, ValueError):
            return None
        return {"kind": "trial-" + self.edition, "to": None, "issued": start, "serial": None, "console_id": None, "auto": True,
                "expires": (begin + datetime.timedelta(days=TRIAL_DAYS)).isoformat()}

    def _current(self, on=None):
        if self._doc.get("key"):
            return self._check(self._doc["key"])[0]
        # CI：桌面版與伺服器版各一把測試金鑰，挑這一版的
        env = os.environ.get("XCONSOLE_TEST_ACTIVATION") or ""
        if env and not env.startswith(PREFIX + "."):
            try:
                with open(TEST_TOKENS, encoding="ascii") as f:
                    env = f.read()
            except OSError:
                env = ""
        for tok in env.split(","):
            p = self._check(tok)[0] if tok.strip() else None
            if p:
                return p
        return self._auto_trial(on or today())

    def apply(self, token, on=None):
        """輸入金鑰。回 (狀態, None) 或 (None, 原因)。同一台試用只能一次，用完要正式金鑰。"""
        token = "".join(str(token or "").split())
        p, why = self._check(token)
        if not p:
            return None, why
        on = on or today()
        if datetime.date.fromisoformat(p["expires"]) < on:
            return None, f"這把金鑰已在{p['expires']}到期，請向云碩取得新的金鑰"
        with self._lock:
            used = self._doc.get("trial")
            if p["kind"].startswith("trial-") and used and used != p["serial"]:
                return None, ("這台已經在試用了：裝好就自動試用30天，不必再輸入試用金鑰；到期後請向云碩購買正式金鑰" if used == "auto"
                              else "這台已經試用過了，同一台只能試用一次；請向云碩購買正式金鑰")
            d = dict(self._doc, key=token, applied=on.isoformat())
            if p["kind"].startswith("trial-"):
                d["trial"] = p["serial"]
            self._write(d)
            self._doc = d
        return self.state(on), None

    def state(self, on=None):
        """給畫面與關卡用。active＝可以操作；沒有或過期都是只能看。"""
        on = on or today()
        p = self._current(on)
        base = {"edition": self.edition, "console_id": self.console_id, "page": PAGE,
                "trial_used": bool(self._doc.get("trial"))}
        if not p:
            return dict(base, active=False, kind=None, expires=None, days_left=None, to=None, serial=None,
                        message="還沒輸入金鑰：目前只能看，不能操作。請輸入云碩給你的金鑰")
        left = (datetime.date.fromisoformat(p["expires"]) - on).days
        trial, exp, auto = p["kind"].startswith("trial-"), p["expires"], bool(p.get("auto"))
        if auto:
            msg = (f"30天試用已在{exp}到期：目前只能看，不能操作。請輸入云碩給你的正式金鑰" if left < 0
                   else f"30天試用今天到期（{exp}），之後要輸入正式金鑰才能操作" if left == 0
                   else f"30天試用還剩{left}天（到{exp}），之後要輸入正式金鑰才能操作" if left <= REMIND_DAYS else None)
        elif left < 0:
            msg = (f"試用金鑰已在{exp}到期：目前只能看，不能操作。請向云碩購買正式金鑰" if trial
                   else f"金鑰已在{exp}到期：目前只能看，不能操作。請向云碩續約")
        elif left == 0:
            msg = f"試用金鑰今天到期（{exp}），到期後只能看、不能操作" if trial else f"金鑰今天到期（{exp}），到期後只能看、不能操作"
        elif left <= REMIND_DAYS:
            msg = (f"試用金鑰{left}天後到期（{exp}），到期後只能看、不能操作" if trial
                   else f"金鑰{left}天後到期（{exp}），到期後只能看、不能操作")
        else:
            msg = None
        return dict(base, active=left >= 0, kind=p["kind"], trial=trial, auto=auto, expires=p["expires"], days_left=left,
                    to=p["to"], serial=p["serial"], message=msg)

    def active(self, on=None):
        on = on or today()
        p = self._current(on)
        return bool(p) and datetime.date.fromisoformat(p["expires"]) >= on
