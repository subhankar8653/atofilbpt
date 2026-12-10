import asyncio, os, sys, time, unittest, importlib.util
spec = importlib.util.spec_from_file_location("cp", os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "LucyBot/util/chunk_pipeline.py"))
CP = importlib.util.module_from_spec(spec); sys.modules["cp"] = CP; spec.loader.exec_module(CP)


class T(unittest.IsolatedAsyncioTestCase):
    async def test_in_order_even_when_later_chunks_finish_first(self):
        async def fetch(i):
            await asyncio.sleep(0.05 if i == 0 else 0.001)   # chunk 0 is the slowest
            return bytes([i])
        out = [c async for c in CP.ordered_chunks(fetch, 10, parallelism=4)]
        self.assertEqual(out, [bytes([i]) for i in range(10)])

    async def test_parallelism_cap_and_speedup(self):
        live = peak = 0
        async def fetch(i):
            nonlocal live, peak
            live += 1; peak = max(peak, live)
            await asyncio.sleep(0.02)
            live -= 1
            return b"x"
        t = time.perf_counter()
        n = len([c async for c in CP.ordered_chunks(fetch, 20, parallelism=4)])
        el = time.perf_counter() - t
        self.assertEqual(n, 20)
        self.assertLessEqual(peak, 4)
        self.assertGreaterEqual(peak, 3)
        self.assertLess(el, 20 * 0.02 * 0.6, f"parallel run should beat sequential (took {el:.2f}s)")

    async def test_stops_on_none(self):
        async def fetch(i):
            return None if i == 3 else b"x"
        self.assertEqual(len([c async for c in CP.ordered_chunks(fetch, 10)]), 3)

    async def test_early_close_cancels_inflight(self):
        started = cancelled = 0
        async def fetch(i):
            nonlocal started, cancelled
            started += 1
            try:
                await asyncio.sleep(5)
            except asyncio.CancelledError:
                cancelled += 1
                raise
            return b"x"
        async def fast(i):
            return b"y" if i == 0 else await fetch(i)
        gen = CP.ordered_chunks(fast, 50, parallelism=3, prefetch=2)
        self.assertEqual(await gen.__anext__(), b"y")
        await gen.aclose()
        self.assertEqual(started, cancelled)
        self.assertLessEqual(started, 5)       # bounded window: never schedules the whole file

    async def test_stall_timeout(self):
        async def fetch(i):
            await asyncio.sleep(5)
        with self.assertRaises(asyncio.TimeoutError):
            async for _ in CP.ordered_chunks(fetch, 3, stall_timeout=0.05):
                pass


if __name__ == "__main__":
    unittest.main(verbosity=2)
