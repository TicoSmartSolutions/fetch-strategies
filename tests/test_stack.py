"""Tests of ``core.resilience.stack``: the guarded call of one fetcher (TC-30)."""

import logging
from collections.abc import Awaitable, Callable

import pytest
from vehicle_debts_common.logging import get_log_context
from vehicle_debts_common.resilience import CallTimeoutError

from core.contracts.errors import InvalidProviderResponseError, ProviderUnavailableError
from core.domain.responses import ProviderReply
from core.resilience.attempts import AttemptRecorder
from core.resilience.rate_limit import FetcherQuota, RateLimitedError, SlidingWindow
from core.resilience.stack import guard_provider_call
from tests.support import (
    FAMILY_A,
    LONG_SLEEP_SECONDS,
    SHORT_TIMEOUT_MS,
    FakeClock,
    FakeMonotonic,
    ScriptedProvider,
    Slow,
    make_debts_reply,
    make_response,
    make_selection,
)

HTTP_UNAVAILABLE = 503
THREE_ATTEMPTS = 3


@pytest.fixture
def recorder(clock: FakeClock) -> AttemptRecorder:
    """Empty recorder of the fetcher A."""

    return AttemptRecorder(FAMILY_A, clock)


@pytest.fixture
def quota(monotonic: FakeMonotonic) -> FetcherQuota:
    """Quota with plenty of room."""

    return FetcherQuota(SlidingWindow(monotonic), 100)


def _guard(
    provider: ScriptedProvider,
    *,
    recorder: AttemptRecorder,
    quota: FetcherQuota,
    max_attempts: int = 2,
    timeout_ms: int = 1000,
) -> Callable[[], Awaitable[ProviderReply]]:
    """Guards the call of the scripted provider with the selection of the fetcher A."""

    return guard_provider_call(
        lambda: provider.query("ABC1D23"),
        selection=make_selection(FAMILY_A, max_attempts=max_attempts, timeout_ms=timeout_ms),
        quota=quota,
        recorder=recorder,
        operation="fetcher.debt-search",
    )


def _unavailable() -> ProviderUnavailableError:
    """Transient failure with the raw answer of the provider."""

    return ProviderUnavailableError(
        "fora", raw_response=make_response(status_code=HTTP_UNAVAILABLE)
    )


async def test_healthy_provider_answers_in_the_first_attempt(
    recorder: AttemptRecorder, quota: FetcherQuota
) -> None:
    """Quando o parceiro responde bem, a consulta termina na primeira tentativa."""

    # Arrange
    reply = make_debts_reply()
    guarded = _guard(ScriptedProvider(reply), recorder=recorder, quota=quota)

    # Act
    result = await guarded()

    # Assert
    assert result is reply
    assert recorder.attempts == 1


async def test_transient_failure_is_retried_and_every_attempt_is_recorded(
    recorder: AttemptRecorder, quota: FetcherQuota
) -> None:
    """Quando o parceiro falha uma vez e depois responde, a segunda tentativa traz o resultado."""

    # Arrange
    provider = ScriptedProvider(_unavailable(), make_debts_reply())
    guarded = _guard(provider, recorder=recorder, quota=quota)

    # Act
    await guarded()

    # Assert
    assert provider.calls == 2
    assert recorder.attempts == 2
    assert [item.attempt for item in recorder.raw_responses] == [1, 2]


async def test_failure_is_raised_after_the_attempts_of_the_policy_run_out(
    recorder: AttemptRecorder, quota: FetcherQuota
) -> None:
    """Quando o parceiro continua fora, a consulta desiste ao esgotar as tentativas da política."""

    # Arrange
    provider = ScriptedProvider(*(_unavailable() for _ in range(THREE_ATTEMPTS)))
    guarded = _guard(provider, recorder=recorder, quota=quota, max_attempts=THREE_ATTEMPTS)

    # Act
    with pytest.raises(ProviderUnavailableError):
        await guarded()

    # Assert
    assert provider.calls == THREE_ATTEMPTS
    assert recorder.attempts == THREE_ATTEMPTS
    assert isinstance(recorder.last_error, ProviderUnavailableError)


async def test_invalid_answer_is_not_retried(
    recorder: AttemptRecorder, quota: FetcherQuota
) -> None:
    """Quando o parceiro responde algo fora do formato, não adianta repetir a chamada."""

    # Arrange
    provider = ScriptedProvider(InvalidProviderResponseError("formato"), make_debts_reply())
    guarded = _guard(provider, recorder=recorder, quota=quota)

    # Act
    with pytest.raises(InvalidProviderResponseError):
        await guarded()

    # Assert
    assert provider.calls == 1


async def test_slow_provider_is_cut_by_the_timeout_and_retried(
    recorder: AttemptRecorder, quota: FetcherQuota
) -> None:
    """Quando o parceiro demora mais que o tempo limite, a chamada é cortada e tentada de novo."""

    # Arrange
    provider = ScriptedProvider(Slow(LONG_SLEEP_SECONDS), Slow(LONG_SLEEP_SECONDS))
    guarded = _guard(provider, recorder=recorder, quota=quota, timeout_ms=SHORT_TIMEOUT_MS)

    # Act
    with pytest.raises(CallTimeoutError):
        await guarded()

    # Assert
    assert provider.calls == 2
    assert recorder.attempts == 2


async def test_every_attempt_takes_a_slot_and_a_full_window_stops_the_retry(
    recorder: AttemptRecorder, monotonic: FakeMonotonic
) -> None:
    """Quando só resta uma vaga, a segunda tentativa não chama o parceiro e o limite é avisado."""

    # Arrange
    one_slot = FetcherQuota(SlidingWindow(monotonic), 1)
    provider = ScriptedProvider(_unavailable(), make_debts_reply())
    guarded = _guard(provider, recorder=recorder, quota=one_slot)

    # Act
    with pytest.raises(RateLimitedError):
        await guarded()

    # Assert
    assert provider.calls == 1
    assert recorder.attempts == 1
    assert isinstance(recorder.last_error, ProviderUnavailableError)


async def test_call_skipped_by_the_rate_limit_is_not_counted_as_an_attempt(
    recorder: AttemptRecorder, monotonic: FakeMonotonic
) -> None:
    """Quando a cota já acabou antes da primeira chamada, nenhuma tentativa é contada."""

    # Arrange
    window = SlidingWindow(monotonic)
    window.try_acquire(1)
    provider = ScriptedProvider(make_debts_reply())
    guarded = _guard(provider, recorder=recorder, quota=FetcherQuota(window, 1))

    # Act
    with pytest.raises(RateLimitedError):
        await guarded()

    # Assert
    assert (provider.calls, recorder.attempts, recorder.last_error) == (0, 0, None)


async def test_logs_of_the_call_carry_the_fetcher_and_the_attempt(
    recorder: AttemptRecorder, quota: FetcherQuota, caplog: pytest.LogCaptureFixture
) -> None:
    """Todo registro da chamada identifica o parceiro e o número da tentativa."""

    # Arrange
    seen: list[dict[str, object]] = []

    async def query() -> ProviderReply:
        seen.append(get_log_context())

        return make_debts_reply()

    guarded = guard_provider_call(
        query,
        selection=make_selection(FAMILY_A),
        quota=quota,
        recorder=recorder,
        operation="fetcher.debt-search",
    )

    # Act
    with caplog.at_level(logging.INFO):
        await guarded()

    # Assert
    assert seen == [{"fetcher": FAMILY_A, "attempt": 1}]
    assert any(
        getattr(record, "operation", None) == "fetcher.debt-search" for record in caplog.records
    )
