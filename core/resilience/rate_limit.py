"""Rate limit that protects the provider: one in-memory sliding window per pod and fetcher.

The orchestrator returns the limit for all pods together; each pod keeps ``limit / replicas``
(``FETCH_STRATEGIES_REPLICAS``). There is no shared counter, so the split is fixed (known
limitation, see AGENTS.md).

The partner quota is per provider, so the window of a fetcher counts **all** its calls, whatever
the category (debt search or bill). The orchestrator may configure a different limit per category
and fetcher, and may change it without a restart. Each call is admitted against **its own**
limit, but the counting is never reset: changing or alternating limits cannot release extra calls.
"""

import functools
import math
import os
import time
from collections import deque
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass

REPLICAS_ENV = "FETCH_STRATEGIES_REPLICAS"
DEFAULT_REPLICAS = 1
WINDOW_SECONDS = 60.0
_MINIMUM_SHARE = 1


class RateLimitedError(Exception):
    """The window of the fetcher has no room left; the provider was not called."""


def parse_replicas(environ: Mapping[str, str] | None = None) -> int:
    """Reads the number of pods from ``FETCH_STRATEGIES_REPLICAS`` (default ``1``).

    Call it on startup: a wrong value must stop the service instead of breaking the quota.

    Raises:
        ValueError: If the value is not an integer greater than zero.
    """

    source = os.environ if environ is None else environ
    raw_value = source.get(REPLICAS_ENV, "").strip()
    if not raw_value:
        return DEFAULT_REPLICAS

    try:
        replicas = int(raw_value)
    except ValueError as error:
        raise ValueError(f"{REPLICAS_ENV} must be an integer.") from error

    if replicas < 1:
        raise ValueError(f"{REPLICAS_ENV} must be at least 1.")

    return replicas


class SlidingWindow:
    """Sliding window of 60 s: remembers when each admitted call happened.

    A call is admitted only if fewer than ``max_calls`` calls were admitted in the last 60 s, so
    no 60 s interval ever holds more than ``max_calls`` calls (no burst of two quotas after an
    idle period). The limit is an argument of each call, not state, so changing it never resets
    the counting.

    It is not thread-safe; it is meant for one asyncio event loop (``try_acquire`` never awaits,
    so the check and the record cannot be interleaved by another task).
    """

    def __init__(self, monotonic: Callable[[], float] = time.monotonic) -> None:
        """Creates an empty window.

        Args:
            monotonic: Monotonic clock in seconds (replaceable in tests).
        """

        self._monotonic = monotonic
        self._admitted_at: deque[float] = deque()

    def try_acquire(self, max_calls: int) -> bool:
        """Admits one call if the last 60 s hold fewer than ``max_calls`` calls.

        Returns ``False`` (without waiting and without counting) when there is no room.

        Raises:
            ValueError: If ``max_calls`` is lower than one.
        """

        if max_calls < _MINIMUM_SHARE:
            raise ValueError("max_calls must be at least 1.")

        now = self._monotonic()
        self._discard_expired(now)
        if len(self._admitted_at) >= max_calls:
            return False

        self._admitted_at.append(now)

        return True

    def _discard_expired(self, now: float) -> None:
        """Forgets the calls that left the window (a monotonic clock never goes back)."""

        window_start = now - WINDOW_SECONDS
        while self._admitted_at and self._admitted_at[0] <= window_start:
            self._admitted_at.popleft()


@dataclass(frozen=True, slots=True)
class FetcherQuota:
    """The shared window of a fetcher plus the share of this pod for one category limit."""

    window: SlidingWindow
    max_calls: int

    def try_acquire(self) -> bool:
        """Admits one call against the share of this pod. Never waits."""

        return self.window.try_acquire(self.max_calls)


def pod_share(rate_limit_per_minute: int, replicas: int) -> int:
    """Calls per minute of one pod: ``rate_limit_per_minute / replicas`` rounded down.

    It is never below one, so a fetcher is not blocked when there are more pods than calls per
    minute.

    Raises:
        ValueError: If the limit or the number of pods is lower than one.
    """

    if rate_limit_per_minute < 1 or replicas < 1:
        raise ValueError("rate_limit_per_minute and replicas must be at least 1.")

    return max(_MINIMUM_SHARE, math.floor(rate_limit_per_minute / replicas))


class RateLimiterRegistry:
    """One sliding window per fetcher, shared by every category that uses it."""

    def __init__(
        self, replicas: int = DEFAULT_REPLICAS, monotonic: Callable[[], float] = time.monotonic
    ) -> None:
        """Creates the registry.

        Args:
            replicas: Number of pods sharing the provider quota.
            monotonic: Monotonic clock in seconds (replaceable in tests).
        """

        if replicas < 1:
            raise ValueError("replicas must be at least 1.")

        self._replicas = replicas
        self._monotonic = monotonic
        self._windows: dict[str, SlidingWindow] = {}

    def bucket_for(self, fetcher: str, rate_limit_per_minute: int) -> FetcherQuota:
        """Returns the quota the next call of the fetcher is admitted against.

        The window is created once per fetcher and never replaced, so a new or different limit
        (another category, or a reload by the orchestrator) applies to the calls already counted
        instead of starting from zero.

        Raises:
            ValueError: If the limit is lower than one.
        """

        max_calls = pod_share(rate_limit_per_minute, self._replicas)
        window = self._windows.get(fetcher)
        if window is None:
            window = SlidingWindow(self._monotonic)
            self._windows[fetcher] = window

        return FetcherQuota(window, max_calls)


def with_rate_limit[**P, R](
    quota: FetcherQuota,
) -> Callable[[Callable[P, Awaitable[R]]], Callable[P, Awaitable[R]]]:
    """Decorator: takes one slot of the window before each call; ``RateLimitedError`` if full.

    Apply it **inside** ``with_retry`` so every attempt, including retries, takes a slot.
    ``RateLimitedError`` is not retryable.
    """

    def decorator(func: Callable[P, Awaitable[R]]) -> Callable[P, Awaitable[R]]:
        @functools.wraps(func)
        async def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
            if not quota.try_acquire():
                raise RateLimitedError("The rate limit of the fetcher is exhausted in this pod.")

            return await func(*args, **kwargs)

        return wrapper

    return decorator
