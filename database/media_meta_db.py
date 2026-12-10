"""Persistent (MongoDB) cache for resolved media metadata – survives Railway restarts.
Documents expire automatically (TTL index), so stale artwork refreshes itself."""
import logging
from datetime import datetime, timezone

from motor.motor_asyncio import AsyncIOMotorClient

from info import DATABASE_URI, DATABASE_NAME
from LucyBot.meta import settings as S
from LucyBot.meta.cache import PersistentStore

logger = logging.getLogger(__name__)

_client = AsyncIOMotorClient(DATABASE_URI)
_col = _client[DATABASE_NAME]["media_meta_cache"]


class MongoMetaStore(PersistentStore):
    async def ensure_index(self):
        try:
            await _col.create_index("cached_at", expireAfterSeconds=S.META_CACHE_TTL_DAYS * 86400, background=True)
        except Exception as e:  # index conflicts (changed TTL) must not stop the bot
            logger.warning(f"media_meta_cache index: {e}")

    async def get(self, key):
        doc = await _col.find_one({"_id": key})
        return doc.get("data") if doc else None

    async def set(self, key, value):
        await _col.update_one({"_id": key}, {"$set": {"data": value, "cached_at": datetime.now(timezone.utc)}}, upsert=True)

    async def count(self) -> int:
        try:
            return await _col.count_documents({})
        except Exception:
            return 0
