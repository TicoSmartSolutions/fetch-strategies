"""Records what really happened in the attempts of one fetcher call."""

import functools
from collections.abc import Awaitable, Callable

from vehicle_debts_common.clock import Clock
from vehicle_debts_common.contracts.events import RawResponse

from core.domain.responses import ProviderReply, ProviderResponse
from core.resilience.classification import raw_response_of


class AttemptRecorder:
    """Keeps the attempts that reached the provider: count, raw answers and the last error.

    The workflow uses it to fill ``fetcher.results.attempts``, the raw responses of the final
    event and to tell a real failure from a call skipped by the rate limit.
    """

    def __init__(self, fetcher: str, clock: Clock) -> None:
        """Creates an empty recorder.

        Args:
            fetcher: Fetcher the attempts belong to.
            clock: Source of ``received_at``.
        """

        self._fetcher = fetcher
        self._clock = clock
        self._raw_responses: list[RawResponse] = []
        self._attempts = 0
        self._last_error: Exception | None = None

    @property
    def attempts(self) -> int:
        """Number of attempts that reached the provider."""

        return self._attempts

    @property
    def last_error(self) -> Exception | None:
        """Error of the last attempt, or ``None`` if it succeeded or there was none."""

        return self._last_error

    @property
    def raw_responses(self) -> list[RawResponse]:
        """Copy of the raw answers received so far, one per attempt that got an answer."""

        return list(self._raw_responses)

    def start_attempt(self) -> int:
        """Counts a new attempt and returns its number (starting at 1)."""

        self._attempts += 1
        self._last_error = None

        return self._attempts

    def record_reply(self, attempt: int, response: ProviderResponse) -> None:
        """Stores the raw answer of an attempt."""

        self._raw_responses.append(
            RawResponse(
                fetcher=self._fetcher,
                attempt=attempt,
                status_code=response.status_code,
                content_type=response.content_type,
                body=response.body,
                received_at=self._clock.now(),
            )
        )

    def record_failure(self, attempt: int, error: Exception) -> None:
        """Stores the error of an attempt and its raw answer, if the provider answered."""

        self._last_error = error
        response = raw_response_of(error)
        if response is not None:
            self.record_reply(attempt, response)


def with_attempt_recording[**P, R](
    recorder: AttemptRecorder,
) -> Callable[[Callable[P, Awaitable[ProviderReply[R]]]], Callable[P, Awaitable[ProviderReply[R]]]]:
    """Decorator: reports every call to the recorder (count, raw answer, error).

    Apply it between the rate limit and the call, so a call skipped by the rate limit is not
    counted as an attempt.
    """

    def decorator(
        func: Callable[P, Awaitable[ProviderReply[R]]],
    ) -> Callable[P, Awaitable[ProviderReply[R]]]:
        @functools.wraps(func)
        async def wrapper(*args: P.args, **kwargs: P.kwargs) -> ProviderReply[R]:
            attempt = recorder.start_attempt()
            try:
                reply = await func(*args, **kwargs)
            except Exception as error:
                recorder.record_failure(attempt, error)
                raise

            recorder.record_reply(attempt, reply.raw)

            return reply

        return wrapper

    return decorator
