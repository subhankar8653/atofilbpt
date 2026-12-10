"""
Ordered parallel chunk pipeline (stdlib only).

Old behaviour : request chunk 1 -> wait -> send -> request chunk 2 -> wait ...   (latency bound, ~3-8 MB/s)
New behaviour : keep `parallelism` Telegram GetFile calls in flight AND up to `prefetch` finished chunks
                buffered, but always hand them to the player strictly IN ORDER.
This is the same idea as A501's producer/consumer ByteStreamer, reduced to its essence so it can be tested.
"""
import asyncio
from typing import Awaitable, Callable, AsyncIterator, Optional


async def ordered_chunks(
    fetch: Callable[[int], Awaitable[Optional[bytes]]],
    part_count: int,
    *,
    parallelism: int = 3,
    prefetch: int = 3,
    stall_timeout: float = 60.0,
) -> AsyncIterator[bytes]:
    """Yield chunk 0..part_count-1 in order. `fetch(seq)` must return bytes, or None on EOF / hard failure.
    Stops at the first None. Raises asyncio.TimeoutError if the next needed chunk stalls."""
    parallelism = max(1, parallelism)
    window = parallelism + max(0, prefetch)
    gate = asyncio.Semaphore(parallelism)

    async def run(seq: int):
        async with gate:
            return await fetch(seq)

    tasks = {}
    next_sched = 0
    next_yield = 0
    try:
        while next_yield < part_count:
            while next_sched < part_count and len(tasks) < window:
                tasks[next_sched] = asyncio.ensure_future(run(next_sched))
                next_sched += 1
            data = await asyncio.wait_for(asyncio.shield(tasks[next_yield]), stall_timeout)
            tasks.pop(next_yield)
            if data is None:
                return
            yield data
            next_yield += 1
    finally:
        pending = list(tasks.values())
        for t in pending:
            t.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
