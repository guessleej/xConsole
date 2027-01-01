"""對話的每日備份與復原（/api/chats/backups*）。

備份在狀態資料夾的backups/chats底下，內容原樣是資料庫裡的enc:v1:密文，跟資料庫用同一把金鑰解：
  days/20270102.json     那天有哪些對話、哪些附圖（標題也是密文）
  objects/<sha256>       對話內容與附圖，同樣的內容只存一份，沒有任何一天用到才刪
它救的是誤刪、改壞與資料庫檔損毀；整顆硬碟壞掉或加密金鑰不見，要靠整台的備份。
"""
import hashlib
import json
import os
import re
import shutil
import threading
import time

KEEP_DAYS = 7
DAY_RX = re.compile(r"20\d{6}")
FREE_MIN = 2 << 30                     # 寫完至少留這麼多空間給系統


class Backup:
    def __init__(self, store, root, log):
        """store：資料庫；root：資料夾；log(訊息)：背景出錯時記在哪。"""
        self.store, self.log = store, log
        self.days_dir, self.obj_dir = os.path.join(root, "days"), os.path.join(root, "objects")
        self.lock = threading.Lock()
        self.last = {"at": None, "error": ""}

    def _dirs(self):
        for d in (self.days_dir, self.obj_dir):
            os.makedirs(d, mode=0o700, exist_ok=True)

    @staticmethod
    def _write(path, text):
        tmp = path + ".tmp"
        with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)

    def _put(self, text):
        h = hashlib.sha256(text.encode()).hexdigest()
        path = os.path.join(self.obj_dir, h)
        if not os.path.exists(path):
            if shutil.disk_usage(self.obj_dir).free < FREE_MIN + len(text):
                raise OSError("硬碟空間不夠，這次的備份沒做完")
            self._write(path, text)
        return h

    def _get(self, h):
        """讀回來要對得上檔名的雜湊：壞掉的那則不放回去。"""
        with open(os.path.join(self.obj_dir, h), encoding="utf-8") as fh:
            text = fh.read()
        if hashlib.sha256(text.encode()).hexdigest() != h:
            raise OSError("備份檔壞了")
        return text

    def _load(self, day):
        with open(os.path.join(self.days_dir, day + ".json"), encoding="utf-8") as fh:
            return json.load(fh)

    def _days(self):
        try:
            return sorted((f[:-5] for f in os.listdir(self.days_dir) if f.endswith(".json") and DAY_RX.fullmatch(f[:-5])), reverse=True)
        except FileNotFoundError:
            return []

    def _gc(self):
        days = self._days()
        for d in days[KEEP_DAYS:]:
            os.remove(os.path.join(self.days_dir, d + ".json"))
        used = {h for d in days[:KEEP_DAYS] for c in self._load(d)["chats"] for h in [c["sha"]] + [b["sha"] for b in c["blobs"]]}
        for f in os.listdir(self.obj_dir):
            if f not in used:
                os.remove(os.path.join(self.obj_dir, f))

    def run(self, now=None):
        """做今天的備份；同一天再做一次就換成最新的。回備份了幾則。"""
        now = now or time.time()
        with self.lock:
            self._dirs()
            day, rows = time.strftime("%Y%m%d", time.localtime(now)), []
            for row, blobs in self.store.chat_dump():
                body = row.pop("body")
                kept = []
                for b in blobs:
                    got = self.store.blob_get(row["user"], b["id"])
                    if got:
                        kept.append({**b, "sha": self._put(got["data"])})
                rows.append({**row, "sha": self._put(body), "blobs": kept})
            # 今天已經備份過、之後才刪掉的那幾則留著：刪錯了當天就救得回來
            if day in self._days():
                have = {r["id"] for r in rows}
                rows += [c for c in self._load(day)["chats"] if c["id"] not in have]
            self._write(os.path.join(self.days_dir, day + ".json"), json.dumps({"at": now, "chats": rows}))
            self._gc()
        self.last = {"at": now, "error": ""}
        return len(rows)

    def tick(self):
        """今天還沒備份就做。失敗記下原因給畫面看，下次再試。"""
        try:
            if time.strftime("%Y%m%d") not in self._days():
                self.run()
        except Exception as exc:  # noqa: BLE001
            self.last["error"] = str(exc)[:200]
            self.log(f"對話備份沒做成：{type(exc).__name__}：{exc}")

    def listing(self, user):
        """這個人在每一天的備份裡有幾則、其中幾則現在已經不在了。"""
        now_ids = {c["id"] for c in self.store.chat_list(user)}
        out = []
        for d in self._days():
            try:
                doc = self._load(d)
            except (OSError, ValueError):
                continue
            mine = [c["id"] for c in doc["chats"] if c["user"] == user]
            out.append({"day": d, "at": doc["at"], "chats": len(mine), "gone": sum(i not in now_ids for i in mine)})
        return {"items": out, "keep_days": KEEP_DAYS, "error": self.last["error"]}

    def restore(self, user, day, every, room):
        """放回這個人在那一天的對話。every為假只補回現在沒有的；room：最多還能放幾則新的。回 (碼, 結果)。"""
        day = next((d for d in self._days() if d == day), None)      # 檔名用資料夾裡真的有的那一個，不用送進來的字
        if not day:
            return 404, {"error": "沒有這一天的備份"}
        with self.lock:
            now_ids = {c["id"] for c in self.store.chat_list(user)}
            back, bad, full = 0, 0, 0
            for c in sorted((c for c in self._load(day)["chats"] if c["user"] == user), key=lambda c: -c["updated"]):
                if c["id"] in now_ids and not every:
                    continue
                if c["id"] not in now_ids and room <= 0:
                    full += 1
                    continue
                try:
                    ok = self.store.chat_restore(user, {**c, "body": self._get(c["sha"])}, [{**b, "data": self._get(b["sha"])} for b in c["blobs"]])
                except (OSError, ValueError, KeyError):
                    ok = False
                back, bad = back + ok, bad + (not ok)
                room -= c["id"] not in now_ids and ok
        return 200, {"ok": True, "restored": back, "bad": bad, "full": full}

    def forget(self, user=None):
        """把這個人（不給就是每個人）的對話從所有備份裡拿掉。"""
        with self.lock:
            if not self._days():
                return
            for d in self._days():
                doc = self._load(d)
                keep = [c for c in doc["chats"] if user and c["user"] != user]
                self._write(os.path.join(self.days_dir, d + ".json"), json.dumps({"at": doc["at"], "chats": keep}))
            self._gc()


def worker(backup, every=1800):
    while True:
        backup.tick()
        time.sleep(every)
