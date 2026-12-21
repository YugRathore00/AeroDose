"""Bounded, async-safe in-memory TTL cache with in-flight request deduplication.

Pure standard library implementation (zero Redis or external dependencies).
Never caches errors/exceptions. Intended for caching upstream OpenAQ responses
only — never mixes OpenAQ and CAMS data.
"""

from __future__ import annotations

import asyncio
from collections import OrderedDict
import time
from typing import Awaitable, Callable, Generic, Hashable, TypeVar

T = TypeVar("T")


class AsyncTTLCache(Generic[T]):
    """Thread/task-safe bounded TTL cache with per-key single-flight deduplication."""

    def __init__(
        self,
        *,
        ttl_seconds: float,
        max_entries: int = 500,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if ttl_seconds < 0:
            raise ValueError("ttl_seconds must be >= 0.")
        if max_entries < 1:
            raise ValueError("max_entries must be >= 1.")
        self._ttl_seconds = float(ttl_seconds)
        self._max_entries = int(max_entries)
        self._clock = clock
        self._entries: OrderedDict[Hashable, tuple[float, T]] = OrderedDict()
        self._inflight: dict[Hashable, asyncio.Future[T]] = {}
        self._lock = asyncio.Lock()

    def _purge_expired_locked(self, now: float) -> None:
        expired = [k for k, (exp, _) in self._entries.items() if exp <= now]
        for k in expired:
            self._entries.pop(k, None)

    def _evict_if_full_locked(self) -> None:
        while len(self._entries) >= self._max_entries:
            self._entries.popitem(last=False)

    async def get_or_load(
        self,
        key: Hashable,
        loader: Callable[[], Awaitable[T]],
    ) -> tuple[T, bool]:
        """Return ``(value, cache_hit)`` for ``key``.

        Concurrent callers requesting the same missing key await the same
        in-flight loader call. Exceptions are never cached and are propagated
        to all waiting callers.
        """
        if self._ttl_seconds == 0:
            return await loader(), False

        async with self._lock:
            now = self._clock()
            entry = self._entries.get(key)
            if entry is not None:
                expires_at, value = entry
                if expires_at > now:
                    self._entries.move_to_end(key)
                    return value, True
                self._entries.pop(key, None)

            existing_future = self._inflight.get(key)
            if existing_future is not None:
                is_owner = False
                future = existing_future
            else:
                is_owner = True
                loop = asyncio.get_running_loop()
                future = loop.create_future()
                self._inflight[key] = future

        if not is_owner:
            return await asyncio.shield(future), True

        try:
            value = await loader()
        except BaseException as exc:
            async with self._lock:
                self._inflight.pop(key, None)
            if not future.done():
                future.set_exception(exc)
                # Prevent "Future exception was never retrieved" when there are no waiters.
                future.exception()
            raise

        async with self._lock:
            now = self._clock()
            self._purge_expired_locked(now)
            self._evict_if_full_locked()
            self._entries[key] = (now + self._ttl_seconds, value)
            self._entries.move_to_end(key)
            self._inflight.pop(key, None)

        if not future.done():
            future.set_result(value)
        return value, False

    def clear(self) -> None:
        """Clear all cached entries (useful in tests)."""
        self._entries.clear()

    def __len__(self) -> int:
        return len(self._entries)
