"""Decorator that binds log context fields (``fetcher``, ``protocol_id``...) to a call.

The ``trace_id`` is bound by the worker when it enters the trace of the message, and the
``attempt`` by ``with_retry``; every log line of the call carries all of them (RNF-5).
"""

import functools
from collections.abc import Awaitable, Callable
from typing import Any

from vehicle_debts_common.logging import log_context


def with_log_fields[**P, R](
    **fields: Any,
) -> Callable[[Callable[P, Awaitable[R]]], Callable[P, Awaitable[R]]]:
    """Binds the fields to the log context while the decorated call runs.

    Args:
        **fields: Any of ``vehicle_debts_common.logging.LOG_CONTEXT_FIELDS``. Never personal data.

    Raises:
        ValueError: (when the call runs) if a field is not a standard context field.
    """

    def decorator(func: Callable[P, Awaitable[R]]) -> Callable[P, Awaitable[R]]:
        @functools.wraps(func)
        async def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
            with log_context(**fields):
                return await func(*args, **kwargs)

        return wrapper

    return decorator
