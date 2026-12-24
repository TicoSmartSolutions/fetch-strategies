"""Builds the guarded version of a provider call (Decorator stack, RNF-7)."""

from collections.abc import Awaitable, Callable

from vehicle_debts_common.contracts.fetchers import FetcherSelectionResponse
from vehicle_debts_common.resilience import with_logging, with_retry, with_timeout

from core.domain.responses import ProviderReply
from core.observability.context import with_log_fields
from core.resilience.attempts import AttemptRecorder, with_attempt_recording
from core.resilience.classification import is_retryable_fetch_error
from core.resilience.policy import to_retry_policy, to_timeout_seconds
from core.resilience.rate_limit import FetcherQuota, with_rate_limit


def guard_provider_call[R](
    call: Callable[[], Awaitable[ProviderReply[R]]],
    *,
    selection: FetcherSelectionResponse,
    quota: FetcherQuota,
    recorder: AttemptRecorder,
    operation: str,
) -> Callable[[], Awaitable[ProviderReply[R]]]:
    """Wraps a provider call with the cross-cutting concerns of the selected fetcher.

    From the outside in: log fields → retry (policy of the orchestrator) → rate limit (one
    window slot **per attempt**) → attempt recording → structured log → timeout. A call skipped
    by the rate limit raises ``RateLimitedError`` and is not recorded as an attempt.

    Args:
        call: The raw call of an adapter (no arguments; bind them before).
        selection: Timeout and retry policy chosen by the orchestrator.
        quota: Share of this pod in the sliding window of the fetcher.
        recorder: Receives the attempts that reach the provider.
        operation: Name used in the log line (for example ``"fetcher.debt-search"``).

    Returns:
        The decorated call.
    """

    timed = with_timeout(to_timeout_seconds(selection.timeout_ms))(call)
    logged = with_logging(operation)(timed)
    recorded = with_attempt_recording(recorder)(logged)
    limited = with_rate_limit(quota)(recorded)
    retried = with_retry(to_retry_policy(selection.retry), retry_on=is_retryable_fetch_error)(
        limited
    )

    return with_log_fields(fetcher=selection.fetcher)(retried)
