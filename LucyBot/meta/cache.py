"""
Caching primitives (stdlib only).

* TTLCache       – bounded LRU with per-entry TTL (positive + negative caching)
* cached_call    – "single flight": if 20 requests ask for the same title at once, only ONE
                   upstream call is made and the rest await the same future. This is the trick A501
                   uses (`_cached_call`) to stay fast on a tiny server.
* PersistentStore protocol – plug a MongoDB store in at startup (database/media_meta_db.py)
"""
from __future__ import annotations

import asyncio
import time
from collections import OrderedDict
from typing import Any, Awaitable, Callable, Dict, Optional, Tuple

_MISSING = object()


class TTLCache:
    def __init__(self, maxsize: int = 2000):
        self.maxsize = maxsize
        self._data: "OrderedDict[Any, Tuple[float, Any]]" = OrderedDict()

    def get(self, key, default=_MISSING):
        item = self._data.get(key)
        if item is None:
            return default
        expires, value = item
        if expires < time.monotonic():
            self._data.pop(key, None)
            return default
        self._data.move_to_end(key)
        return value

    def set(self, key, value, ttl: float) -> None:
        self._data[key] = (time.monotonic() + ttl, value)
        self._data.move_to_end(key)
        while len(self._data) > self.maxsize:
            self._data.popitem(last=False)

    def __len__(self) -> int:
        return len(self._data)

    def clear(self) -> None:
        self._data.clear()


class PersistentStore:  # interface only
    async def get(self, key: str) -> Optional[dict]:  # pragma: no cover
        return None

    async def set(self, key: str, value: dict) -> None:  # pragma: no cover
        return None


_INFLIGHT: Dict[Tuple[str, Any], "asyncio.Future"] = {}


async def cached_call(
    cache: TTLCache,
    key: Any,
    producer: Callable[[], Awaitable[Any]],
    *,
    ttl: float,
    negative_ttl: Optional[float] = None,
    ns: str = "",
    store: Optional[PersistentStore] = None,
    store_key: Optional[str] = None,
):
    """memory -> (in-flight) -> persistent store -> producer. `None` results are cached shortly."""
    hit = cache.get(key)
    if hit is not _MISSING:
        return hit

    flight_key = (ns, key)
    fut = _INFLIGHT.get(flight_key)
    if fut is not None:
        return await fut

    loop = asyncio.get_running_loop()
    fut = loop.create_future()
    _INFLIGHT[flight_key] = fut
    try:
        result = None
        if store is not None and store_key:
            try:
                result = await store.get(store_key)
            except Exception:
                result = None
        if result is None:
            result = await producer()
            if result is not None and store is not None and store_key:
                try:
                    await store.set(store_key, result)
                except Exception:
                    pass
        cache.set(key, result, ttl if result is not None else (negative_ttl or ttl))
        if not fut.done():
            fut.set_result(result)
        return result
    except BaseException as exc:  # noqa: BLE001 - propagate to waiters, then re-raise
        if not fut.done():
            fut.set_exception(exc)
            fut.exception()  # mark retrieved -> no "never retrieved" warning when nobody awaits
        raise
    finally:
        _INFLIGHT.pop(flight_key, None)
