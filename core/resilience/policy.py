"""Conversion of the retry policy of the orchestrator to the one of the shared resilience module."""

from vehicle_debts_common.contracts.fetchers import RetryPolicy as ContractRetryPolicy
from vehicle_debts_common.resilience import RetryPolicy

_MILLISECONDS_PER_SECOND = 1000.0


def to_retry_policy(policy: ContractRetryPolicy) -> RetryPolicy:
    """Converts the contract policy (milliseconds) to the resilience policy (seconds)."""

    return RetryPolicy(
        max_attempts=policy.max_attempts,
        base_delay_seconds=policy.backoff_base_ms / _MILLISECONDS_PER_SECOND,
        max_delay_seconds=policy.backoff_max_ms / _MILLISECONDS_PER_SECOND,
        jitter_seconds=policy.jitter_ms / _MILLISECONDS_PER_SECOND,
    )


def to_timeout_seconds(timeout_ms: int) -> float:
    """Converts the timeout of the contract (milliseconds) to seconds."""

    return timeout_ms / _MILLISECONDS_PER_SECOND
