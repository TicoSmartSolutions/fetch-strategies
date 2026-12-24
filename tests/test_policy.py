"""Tests of ``core.resilience.policy``."""

from vehicle_debts_common.contracts.fetchers import RetryPolicy as ContractRetryPolicy

from core.resilience.policy import to_retry_policy, to_timeout_seconds

TIMEOUT_MS = 2500
TIMEOUT_SECONDS = 2.5


def test_retry_policy_of_the_orchestrator_is_converted_from_milliseconds_to_seconds() -> None:
    """A política de tentativas do orquestrador, em milissegundos, vira segundos no serviço."""

    # Arrange
    policy = ContractRetryPolicy(
        max_attempts=3, backoff_base_ms=200, backoff_max_ms=1000, jitter_ms=50
    )

    # Act
    converted = to_retry_policy(policy)

    # Assert
    assert (
        converted.max_attempts,
        converted.base_delay_seconds,
        converted.max_delay_seconds,
        converted.jitter_seconds,
    ) == (3, 0.2, 1.0, 0.05)


def test_timeout_of_the_orchestrator_is_converted_to_seconds() -> None:
    """O tempo limite do orquestrador, em milissegundos, vira segundos."""

    # Arrange / Act
    seconds = to_timeout_seconds(TIMEOUT_MS)

    # Assert
    assert seconds == TIMEOUT_SECONDS
