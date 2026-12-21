"""Adminlar ro'yxati va adminlik so'rovlari.

Asosiy adminlar (egalar) — ALLOWED_USER_IDS dagi ID'lar: ular hamisha admin
bo'ladi va boshqalarning so'rovini tasdiqlaydi. Tasdiqlangan qo'shimcha
adminlar Postgres'da (DATABASE_URL bo'lsa) saqlanadi — Railway qayta
deploy qilganda ham yo'qolmaydi. DB bo'lmasa, lokal faylga yoziladi.
"""

import asyncio
import json
import logging
import os

log = logging.getLogger("admins")


class AdminStore:
    def __init__(self, seed_ids, db_url=None, file_path="admins.json"):
        self.seed = set(int(x) for x in seed_ids)
        self.db_url = (db_url or "").strip() or None
        self.file_path = file_path
        self._pool = None
        self._admins = {}      # user_id -> name
        self._pending = {}     # user_id -> name
        self._kv = {}          # boshqa sozlamalar (eshik chizig'i va h.k.), JSON qiymatlar
        self._lock = asyncio.Lock()

    async def init(self):
        if self.db_url:
            try:
                import asyncpg
                dsn = self.db_url.replace("postgres://", "postgresql://", 1)
                self._pool = await asyncpg.create_pool(dsn, min_size=1, max_size=3, command_timeout=10)
                async with self._pool.acquire() as c:
                    await c.execute("CREATE TABLE IF NOT EXISTS admins ("
                                    "user_id BIGINT PRIMARY KEY, name TEXT, approved_by BIGINT, "
                                    "created_at TIMESTAMPTZ DEFAULT now())")
                    await c.execute("CREATE TABLE IF NOT EXISTS admin_requests ("
                                    "user_id BIGINT PRIMARY KEY, name TEXT, created_at TIMESTAMPTZ DEFAULT now())")
                    for r in await c.fetch("SELECT user_id, name FROM admins"):
                        self._admins[int(r["user_id"])] = r["name"] or ""
                    for r in await c.fetch("SELECT user_id, name FROM admin_requests"):
                        self._pending[int(r["user_id"])] = r["name"] or ""
                    await c.execute("CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT NOT NULL, "
                                    "updated_at TIMESTAMPTZ DEFAULT now())")
                    for r in await c.fetch("SELECT key, value FROM kv"):
                        try:
                            self._kv[r["key"]] = json.loads(r["value"])
                        except ValueError:
                            pass
                log.info("admin ombori: Postgres (%d admin, %d so'rov)", len(self._admins), len(self._pending))
                return
            except Exception as e:
                log.warning("Postgres ulanmadi (%s) — lokal faylga o'tildi", e)
                self._pool = None
        self._load_file()
        log.info("admin ombori: lokal fayl (%d admin, %d so'rov)", len(self._admins), len(self._pending))

    # ---- o'qish ----
    def is_admin(self, uid) -> bool:
        uid = int(uid)
        return uid in self.seed or uid in self._admins

    def is_owner(self, uid) -> bool:
        return int(uid) in self.seed

    def is_pending(self, uid) -> bool:
        return int(uid) in self._pending

    def owner_ids(self):
        return list(self.seed)

    def pending(self) -> dict:
        return dict(self._pending)

    def admins(self) -> dict:
        return dict(self._admins)

    def all_admin_ids(self):
        """Xabar oladiganlar: asosiy adminlar + tasdiqlangan adminlar."""
        return sorted(self.seed | set(self._admins))

    def get(self, key, default=None):
        return self._kv.get(key, default)

    async def set(self, key, value):
        async with self._lock:
            self._kv[key] = value
            if self._pool:
                await self._pool.execute(
                    "INSERT INTO kv(key, value) VALUES($1, $2) ON CONFLICT (key) "
                    "DO UPDATE SET value = $2, updated_at = now()", key, json.dumps(value, ensure_ascii=False))
            else:
                self._save_file()

    # ---- yozish ----
    async def add_pending(self, uid, name) -> bool:
        uid = int(uid)
        if uid in self.seed or uid in self._admins:
            return False
        async with self._lock:
            self._pending[uid] = name or ""
            if self._pool:
                await self._pool.execute(
                    "INSERT INTO admin_requests(user_id, name) VALUES($1, $2) "
                    "ON CONFLICT (user_id) DO UPDATE SET name = $2", uid, name or "")
            else:
                self._save_file()
        return True

    async def approve(self, uid, by=None) -> str:
        uid = int(uid)
        async with self._lock:
            name = self._pending.pop(uid, None) or self._admins.get(uid, "") or ""
            self._admins[uid] = name
            if self._pool:
                await self._pool.execute(
                    "INSERT INTO admins(user_id, name, approved_by) VALUES($1, $2, $3) "
                    "ON CONFLICT (user_id) DO UPDATE SET name = $2, approved_by = $3", uid, name, by)
                await self._pool.execute("DELETE FROM admin_requests WHERE user_id = $1", uid)
            else:
                self._save_file()
        return name

    async def reject(self, uid):
        uid = int(uid)
        async with self._lock:
            self._pending.pop(uid, None)
            if self._pool:
                await self._pool.execute("DELETE FROM admin_requests WHERE user_id = $1", uid)
            else:
                self._save_file()

    async def remove_admin(self, uid) -> bool:
        uid = int(uid)
        if uid in self.seed:
            return False
        async with self._lock:
            existed = self._admins.pop(uid, None) is not None
            if self._pool:
                await self._pool.execute("DELETE FROM admins WHERE user_id = $1", uid)
            else:
                self._save_file()
        return existed

    async def close(self):
        if self._pool:
            await self._pool.close()

    # ---- lokal fayl zaxirasi ----
    def _load_file(self):
        try:
            with open(self.file_path, encoding="utf-8") as f:
                d = json.load(f)
            self._admins = {int(k): v for k, v in d.get("admins", {}).items()}
            self._pending = {int(k): v for k, v in d.get("pending", {}).items()}
            self._kv = d.get("kv", {})
        except FileNotFoundError:
            pass
        except Exception as e:
            log.warning("admin faylini o'qib bo'lmadi: %s", e)

    def _save_file(self):
        try:
            tmp = self.file_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"admins": self._admins, "pending": self._pending, "kv": self._kv}, f, ensure_ascii=False)
            os.replace(tmp, self.file_path)
        except Exception as e:
            log.warning("admin faylini saqlab bo'lmadi: %s", e)
