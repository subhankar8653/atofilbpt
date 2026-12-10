"""
High-speed Telegram byte streamer (ported from A501's ByteStreamer, adapted to aiohttp + LOG_CHANNEL).

What makes it fast
  1. parallel GetFile calls + prefetch buffer, delivered in order  (chunk_pipeline.ordered_chunks)
  2. media sessions to common DCs are pre-warmed, so the first byte doesn't wait for an auth handshake
  3. every MULTI_TOKEN bot can serve chunks of the SAME stream (round-robin across clients)
  4. least-loaded + DC-aware client selection; failing clients are penalised then decay
  5. FILE_REFERENCE_EXPIRED -> re-fetch location automatically; FloodWait -> sleep & retry; timeouts -> backoff
  6. global concurrent-stream cap -> clean 503 + Retry-After instead of running out of RAM
"""
import asyncio
import logging
import math
import os
import random
import re
import time
from typing import Dict, List, Optional, Tuple, Union

from pyrogram import Client, utils, raw
from pyrogram.errors import AuthBytesInvalid
from pyrogram.file_id import FileId, FileType, ThumbnailSource
from pyrogram.session import Session, Auth

from info import LOG_CHANNEL
from LucyBot.Bot import multi_clients, work_loads, client_dc_map, client_failures, client_avg_mbps
from LucyBot.server.exceptions import FIleNotFound
from LucyBot.util.chunk_pipeline import ordered_chunks
from .file_properties import get_file_ids

log = logging.getLogger("stream")

CHUNK_SIZE = 1024 * 1024  # Telegram's maximum GetFile limit
STREAM_PARALLELISM = max(1, int(os.environ.get("STREAM_PARALLELISM", "3")))      # GetFile calls in flight per stream
STREAM_PREFETCH = max(0, int(os.environ.get("STREAM_PREFETCH", "3")))            # finished chunks buffered per stream
MAX_CONCURRENT_STREAMS = max(1, int(os.environ.get("MAX_CONCURRENT_STREAMS", "30")))
STREAM_SLOT_WAIT = float(os.environ.get("STREAM_SLOT_WAIT", "8"))

ACTIVE_STREAMS: Dict[str, dict] = {}
_STREAM_SEM: Optional[asyncio.Semaphore] = None
_rr_counter = 0


# ───────────────────────── capacity guard ─────────────────────────
def _sem() -> asyncio.Semaphore:
    global _STREAM_SEM
    if _STREAM_SEM is None:
        _STREAM_SEM = asyncio.Semaphore(MAX_CONCURRENT_STREAMS)
    return _STREAM_SEM


async def acquire_stream_slot() -> bool:
    """True if a slot was reserved. False -> caller should answer 503 + Retry-After."""
    try:
        await asyncio.wait_for(_sem().acquire(), timeout=STREAM_SLOT_WAIT)
        return True
    except asyncio.TimeoutError:
        return False


def release_stream_slot() -> None:
    try:
        _sem().release()
    except ValueError:
        pass


# ───────────────────────── client selection ─────────────────────────
def select_best_client(target_dc: int = 0) -> int:
    """Least loaded client (failures weigh 3x), preferring the file's DC, round-robin on ties."""
    global _rr_counter

    def score(i: int) -> int:
        return work_loads.get(i, 0) + 3 * client_failures.get(i, 0)

    pool = [i for i, dc in client_dc_map.items() if target_dc and dc == target_dc and i in multi_clients]
    if not pool:
        pool = list(multi_clients.keys())
    if not pool:
        return 0
    best = min(score(i) for i in pool)
    tied = sorted(i for i in pool if score(i) == best)
    pick = tied[_rr_counter % len(tied)]
    _rr_counter = (_rr_counter + 1) % max(len(multi_clients), 1)
    return pick


async def decay_client_failures() -> None:
    while True:
        await asyncio.sleep(300)
        for k in list(client_failures):
            if client_failures[k] > 0:
                client_failures[k] -= 1


# ───────────────────────── streamer ─────────────────────────
class ByteStreamer:
    CLEAN_INTERVAL = 30 * 60

    def __init__(self, client: Client, client_index: int = 0):
        self.client = client
        self.client_index = client_index
        self.cached_file_ids: Dict[int, FileId] = {}
        self._session_lock = asyncio.Lock()
        asyncio.create_task(self._clean_cache())
        asyncio.create_task(self._prewarm_sessions())

    # --- housekeeping ---
    async def _clean_cache(self) -> None:
        while True:
            await asyncio.sleep(self.CLEAN_INTERVAL)
            self.cached_file_ids.clear()

    async def _prewarm_sessions(self) -> None:
        """Open media sessions to the common DCs in the background (first stream starts instantly)."""
        try:
            test_mode = await self.client.storage.test_mode()
            current = await self.client.storage.dc_id()
        except Exception:
            return
        for dc in (1, 2, 4, 5):
            if dc == current or dc in self.client.media_sessions:
                continue
            try:
                await self._make_session(dc, current, test_mode)
            except Exception as e:
                log.debug("prewarm DC%s failed: %s", dc, e)

    async def _make_session(self, dc: int, current_dc: int, test_mode: bool) -> Session:
        async with self._session_lock:
            existing = self.client.media_sessions.get(dc)
            if existing:
                return existing
            if dc != current_dc:
                auth_key = await Auth(self.client, dc, test_mode).create()
            else:
                auth_key = await self.client.storage.auth_key()
            session = Session(self.client, dc, auth_key, test_mode, is_media=True)
            session.no_updates = True
            session.timeout = 30
            session.sleep_threshold = 60
            await session.start()
            if dc != current_dc:
                imported = False
                for _ in range(6):
                    try:
                        exp = await self.client.invoke(raw.functions.auth.ExportAuthorization(dc_id=dc))
                        await session.send(raw.functions.auth.ImportAuthorization(id=exp.id, bytes=exp.bytes))
                        imported = True
                        break
                    except AuthBytesInvalid:
                        await asyncio.sleep(0.5)
                    except OSError:
                        await asyncio.sleep(1)
                if not imported:
                    await session.stop()
                    raise AuthBytesInvalid
            self.client.media_sessions[dc] = session
            return session

    async def generate_media_session(self, client: Client, file_id: FileId) -> Session:
        session = client.media_sessions.get(file_id.dc_id)
        if session:
            return session
        test_mode = await client.storage.test_mode()
        current = await client.storage.dc_id()
        return await self._make_session(file_id.dc_id, current, test_mode)

    # --- file info ---
    async def get_file_properties(self, id: int) -> FileId:
        if id not in self.cached_file_ids:
            fid = await get_file_ids(self.client, LOG_CHANNEL, id)
            if not fid:
                raise FIleNotFound
            self.cached_file_ids[id] = fid
        return self.cached_file_ids[id]

    @staticmethod
    async def get_location(file_id: FileId) -> Union[raw.types.InputPhotoFileLocation,
                                                     raw.types.InputDocumentFileLocation,
                                                     raw.types.InputPeerPhotoFileLocation]:
        ft = file_id.file_type
        if ft == FileType.CHAT_PHOTO:
            if file_id.chat_id > 0:
                peer = raw.types.InputPeerUser(user_id=file_id.chat_id, access_hash=file_id.chat_access_hash)
            elif file_id.chat_access_hash == 0:
                peer = raw.types.InputPeerChat(chat_id=-file_id.chat_id)
            else:
                peer = raw.types.InputPeerChannel(channel_id=utils.get_channel_id(file_id.chat_id),
                                                  access_hash=file_id.chat_access_hash)
            return raw.types.InputPeerPhotoFileLocation(
                peer=peer, volume_id=file_id.volume_id, local_id=file_id.local_id,
                big=file_id.thumbnail_source == ThumbnailSource.CHAT_PHOTO_BIG)
        if ft == FileType.PHOTO:
            return raw.types.InputPhotoFileLocation(
                id=file_id.media_id, access_hash=file_id.access_hash,
                file_reference=file_id.file_reference, thumb_size=file_id.thumbnail_size)
        return raw.types.InputDocumentFileLocation(
            id=file_id.media_id, access_hash=file_id.access_hash,
            file_reference=file_id.file_reference, thumb_size=file_id.thumbnail_size)

    # --- the fast path ---
    async def stream(
        self,
        file_id: FileId,
        index: int,
        msg_id: int,
        offset: int,
        first_part_cut: int,
        last_part_cut: int,
        part_count: int,
        chunk_size: int = CHUNK_SIZE,
        extra: Optional[List[Tuple[int, "ByteStreamer", FileId]]] = None,
        label: str = "",
    ):
        """Async generator of the exact requested byte range. `extra` = other bots that help fetching."""
        sid = f"{msg_id}-{int(time.time() * 1000) % 10**8}-{random.randint(0, 999)}"
        entry = {"label": label, "started": time.time(), "bytes": 0, "client": index, "parts": part_count}
        ACTIVE_STREAMS[sid] = entry
        work_loads[index] = work_loads.get(index, 0) + 1

        # each pool slot = (client_index, session, [location], refresh coroutine factory)
        async def make_slot(streamer: "ByteStreamer", c_index: int, fid: FileId):
            session = await streamer.generate_media_session(streamer.client, fid)
            loc_box = [await streamer.get_location(fid)]

            async def refresh() -> None:
                try:
                    streamer.cached_file_ids.pop(msg_id, None)
                    fresh = await streamer.get_file_properties(msg_id)
                    loc_box[0] = await streamer.get_location(fresh)
                except Exception as exc:
                    log.warning("location refresh failed (msg %s): %s", msg_id, exc)

            return c_index, session, loc_box, refresh

        pool = [await make_slot(self, index, file_id)]
        for c_index, streamer, fid in (extra or []):
            try:
                pool.append(await make_slot(streamer, c_index, fid))
            except Exception as exc:
                log.debug("extra client %s skipped: %s", c_index, exc)

        async def fetch(seq: int) -> Optional[bytes]:
            c_index, session, loc_box, refresh = pool[seq % len(pool)]
            off = offset + seq * chunk_size
            tries = floods = 0
            while tries < 3 and floods < 5:
                try:
                    r = await asyncio.wait_for(
                        session.send(raw.functions.upload.GetFile(location=loc_box[0], offset=off, limit=chunk_size)),
                        timeout=15.0)
                    data = getattr(r, "bytes", None)
                    return data or None
                except asyncio.CancelledError:
                    raise
                except asyncio.TimeoutError:
                    tries += 1
                    client_failures[c_index] = client_failures.get(c_index, 0) + 1
                    await asyncio.sleep(min(0.5 * 2 ** (tries - 1), 8))
                except Exception as exc:
                    msg = str(exc)
                    if "FILE_REFERENCE" in msg.upper():
                        await refresh()
                        tries += 1
                        continue
                    m = re.search(r"wait of (\d+) second", msg, re.I)
                    if m:
                        floods += 1
                        await asyncio.sleep(float(m.group(1)) + random.uniform(0.5, 2.0))
                    else:
                        tries += 1
                        client_failures[c_index] = client_failures.get(c_index, 0) + 1
                        await asyncio.sleep(min(0.5 * 2 ** (tries - 1), 8))
            return None

        # more helpers (bots) -> more chunks in flight
        parallelism = max(STREAM_PARALLELISM, min(len(pool) * 2, 8))
        gen = ordered_chunks(fetch, part_count, parallelism=parallelism, prefetch=STREAM_PREFETCH)
        current = 1
        try:
            async for chunk in gen:
                if part_count == 1:
                    out = chunk[first_part_cut:last_part_cut]
                elif current == 1:
                    out = chunk[first_part_cut:]
                elif current == part_count:
                    out = chunk[:last_part_cut]
                else:
                    out = chunk
                entry["bytes"] += len(out)
                yield out
                current += 1
        except asyncio.TimeoutError:
            log.error("stream %s stalled (no chunk for 60s) – aborting", sid)
        finally:
            await gen.aclose()
            dur = max(time.time() - entry["started"], 1e-6)
            mbps = entry["bytes"] / 1048576 / dur
            prev = client_avg_mbps.get(index, 0.0)
            client_avg_mbps[index] = mbps if not prev else 0.5 * prev + 0.5 * mbps
            work_loads[index] = max(0, work_loads.get(index, 1) - 1)
            ACTIVE_STREAMS.pop(sid, None)

    # --- legacy single-chunk API (kept so any old plugin keeps working) ---
    async def yield_file(self, file_id, index, offset, first_part_cut, last_part_cut, part_count, chunk_size):
        async for c in self.stream(file_id, index, 0, offset, first_part_cut, last_part_cut, part_count, chunk_size):
            yield c


def range_math(from_bytes: int, until_bytes: int, chunk_size: int = CHUNK_SIZE):
    offset = from_bytes - (from_bytes % chunk_size)
    first_cut = from_bytes - offset
    last_cut = until_bytes % chunk_size + 1
    # inclusive byte range -> number of 1 MB chunks touched (the old ceil() formula dropped a chunk when
    # `until_bytes` was exactly on a chunk boundary, truncating the response)
    parts = until_bytes // chunk_size - offset // chunk_size + 1
    return offset, first_cut, last_cut, max(parts, 1)
