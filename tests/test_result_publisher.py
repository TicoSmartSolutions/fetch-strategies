"""Tests of ``core.workflow.result_publisher`` (TC-33)."""

import logging

import pytest
from vehicle_debts_common.contracts.enums import FetcherCategory, FetcherErrorType
from vehicle_debts_common.contracts.events import FETCHER_RESULTS, FetcherResultData
from vehicle_debts_common.messaging.memory import InMemoryMessageBus
from vehicle_debts_common.messaging.ports import Envelope
from vehicle_debts_common.tracing import new_trace_context, use_trace_context

from core.workflow.result_publisher import FetcherResultPublisher
from tests.support import FAMILY_A, PROTOCOL_ID, SEARCH_ID

DURATION_MS = 120
ATTEMPTS = 2


class FailingBus:
    """Bus whose broker is down."""

    async def publish(self, exchange: str, envelope: Envelope, routing_key: str = "") -> None:
        """Always fails."""

        raise ConnectionError("broker fora do ar")


async def _publish(publisher: FetcherResultPublisher, error_type: FetcherErrorType | None) -> None:
    """Publishes the result of one call of the fetcher A."""

    await publisher.publish(
        fetcher=FAMILY_A,
        category=FetcherCategory.DEBT_SEARCH,
        reference_id=SEARCH_ID,
        protocol_id=PROTOCOL_ID,
        duration_ms=DURATION_MS,
        attempts=ATTEMPTS,
        error_type=error_type,
    )


async def test_successful_call_is_published_as_success(bus: InMemoryMessageBus) -> None:
    """Quando o parceiro respondeu bem, o resultado publicado conta um sucesso com a duração."""

    # Arrange
    publisher = FetcherResultPublisher(bus)

    # Act
    await _publish(publisher, error_type=None)

    # Assert
    (message,) = bus.published
    data = FetcherResultData.model_validate(message.envelope.data)
    assert data.success is True
    assert (data.fetcher, data.category, data.reference_id) == (
        FAMILY_A,
        FetcherCategory.DEBT_SEARCH,
        SEARCH_ID,
    )
    assert (data.duration_ms, data.attempts, data.error_type) == (DURATION_MS, ATTEMPTS, None)


@pytest.mark.parametrize("error_type", list(FetcherErrorType))
async def test_failed_call_is_published_with_the_type_of_the_failure(
    bus: InMemoryMessageBus, error_type: FetcherErrorType
) -> None:
    """Quando o parceiro falhou, o resultado publicado conta a falha e o seu tipo."""

    # Arrange
    publisher = FetcherResultPublisher(bus)

    # Act
    await _publish(publisher, error_type=error_type)

    # Assert
    data = FetcherResultData.model_validate(bus.published[0].envelope.data)
    assert (data.success, data.error_type) == (False, error_type)


async def test_result_is_routed_by_the_protocol_inside_the_trace_of_the_message(
    bus: InMemoryMessageBus,
) -> None:
    """O resultado sai identificado pelo protocolo e dentro do mesmo rastreio da mensagem."""

    # Arrange
    publisher = FetcherResultPublisher(bus)
    trace = new_trace_context()

    # Act
    with use_trace_context(trace):
        await _publish(publisher, error_type=None)

    # Assert
    (message,) = bus.published
    assert (message.exchange, message.routing_key) == (FETCHER_RESULTS, PROTOCOL_ID)
    assert message.envelope.type == FETCHER_RESULTS
    assert trace.trace_id in message.headers["traceparent"]


async def test_each_result_has_its_own_event_id(bus: InMemoryMessageBus) -> None:
    """Cada chamada real ao parceiro gera um evento distinto."""

    # Arrange
    publisher = FetcherResultPublisher(bus)

    # Act
    await _publish(publisher, error_type=None)
    await _publish(publisher, error_type=None)

    # Assert
    first, second = bus.published
    assert first.envelope.event_id != second.envelope.event_id


async def test_broker_failure_is_logged_and_does_not_stop_the_search(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Se o resultado não puder ser publicado, o erro é registrado e a busca continua."""

    # Arrange
    publisher = FetcherResultPublisher(FailingBus())

    # Act
    with caplog.at_level(logging.ERROR):
        await _publish(publisher, error_type=None)

    # Assert
    (record,) = [item for item in caplog.records if item.levelno == logging.ERROR]
    assert record.error_type == "ConnectionError"  # type: ignore[attr-defined]
    assert "broker fora do ar" not in caplog.text
