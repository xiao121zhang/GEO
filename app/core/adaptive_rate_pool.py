from __future__ import annotations

import asyncio
import time

from app.core.call_log import count_metric


class AdaptiveRatePool:
    """自适应限流并发池：遇 429 并发减半并按 Retry-After 退避，连续成功逐步恢复。"""

    def __init__(self, max_concurrency: int, min_spacing_sec: float = 0.05) -> None:
        self.max_concurrency = max(1, int(max_concurrency))
        self.current_limit = self.max_concurrency
        self.min_spacing_sec = max(0.0, float(min_spacing_sec))
        self._active = 0
        self._success_streak = 0
        self._pause_until = 0.0
        self._last_launch = 0.0
        self._cond = asyncio.Condition()

    async def acquire(self) -> None:
        async with self._cond:
            while True:
                now = time.monotonic()
                if now < self._pause_until:
                    await asyncio.sleep(min(2.0, self._pause_until - now))
                    continue
                if self._active < self.current_limit:
                    wait_gap = self._last_launch + self.min_spacing_sec - now
                    if wait_gap > 0:
                        await asyncio.sleep(wait_gap)
                    self._active += 1
                    self._last_launch = time.monotonic()
                    return
                await self._cond.wait()

    async def release(self, *, rate_limited: bool = False, retry_after: float | None = None) -> None:
        async with self._cond:
            self._active = max(0, self._active - 1)
            if rate_limited:
                self._success_streak = 0
                self.current_limit = max(1, self.current_limit // 2)
                pause = max(2.0, min(60.0, float(retry_after or 4.0)))
                self._pause_until = max(self._pause_until, time.monotonic() + pause)
                count_metric("rate_limited")
            else:
                self._success_streak += 1
                if self.current_limit < self.max_concurrency and self._success_streak >= self.current_limit:
                    self.current_limit += 1
                    self._success_streak = 0
            self._cond.notify_all()
