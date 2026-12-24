"""Maps any error of a provider call to a failure type and a retry decision."""

import httpx
from vehicle_debts_common.contracts.enums import FetcherErrorType
from vehicle_debts_common.http import is_retryable_http_error
from vehicle_debts_common.resilience import CallTimeoutError, is_retryable

from core.contracts.errors import FetcherError
from core.domain.responses import ProviderResponse


def classify_error(error: BaseException) -> FetcherErrorType:
    """Returns the ``fetcher.results`` error type of an error.

    ``FetcherError`` carries its own type; timeouts are ``TIMEOUT``; everything else (network,
    unexpected errors) is ``UNAVAILABLE``.
    """

    if isinstance(error, FetcherError):
        return error.error_type

    if isinstance(error, CallTimeoutError | httpx.TimeoutException):
        return FetcherErrorType.TIMEOUT

    return FetcherErrorType.UNAVAILABLE


def is_retryable_fetch_error(error: Exception) -> bool:
    """Retry predicate: errors marked as retryable and transient ``httpx`` errors."""

    return is_retryable(error) or is_retryable_http_error(error)


def raw_response_of(error: BaseException) -> ProviderResponse | None:
    """Returns the raw answer attached to a failure, if the provider answered."""

    if isinstance(error, FetcherError):
        return error.raw_response

    return None
