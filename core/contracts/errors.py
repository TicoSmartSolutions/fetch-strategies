"""Errors of the fetchers.

Adapters raise ``FetcherError`` subclasses; the workflow maps any other error with
``core.resilience.classification``. Messages must never carry personal data (RNF-4).
"""

from typing import ClassVar

from vehicle_debts_common.contracts.enums import FetcherErrorType

from core.domain.responses import ProviderResponse


class FetcherError(Exception):
    """Base error of a fetcher call.

    Attributes:
        error_type: Failure type reported in ``fetcher.results`` (feeds the circuit breaker).
        retryable: Whether the retry policy may repeat the call.
        raw_response: Raw answer received before the failure, when there was one (kept for audit).
    """

    error_type: ClassVar[FetcherErrorType] = FetcherErrorType.UNAVAILABLE
    retryable: ClassVar[bool] = False

    def __init__(self, message: str, *, raw_response: ProviderResponse | None = None) -> None:
        """Creates the error.

        Args:
            message: Short description, without personal data.
            raw_response: Raw answer received, if any.
        """

        super().__init__(message)
        self.raw_response = raw_response


class ProviderTimeoutError(FetcherError):
    """The provider did not answer in time. Retryable."""

    error_type = FetcherErrorType.TIMEOUT
    retryable = True


class ProviderUnavailableError(FetcherError):
    """The provider is down or answered with a transient error (5xx, 429...). Retryable."""

    error_type = FetcherErrorType.UNAVAILABLE
    retryable = True


class InvalidProviderResponseError(FetcherError):
    """The provider answered, but the body is not in the expected format. Not retryable."""

    error_type = FetcherErrorType.INVALID_RESPONSE
    retryable = False


class OrchestratorUnavailableError(Exception):
    """``fetcher-orchestrator-api`` could not give a valid answer, even after the retries."""


class UnknownFetcherError(LookupError):
    """The orchestrator selected a fetcher this service has no family for."""
