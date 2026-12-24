"""Publishes ``fetcher.results`` (the outcome of every real fetcher call, RF-8)."""

import logging

from vehicle_debts_common.contracts.enums import FetcherCategory, FetcherErrorType
from vehicle_debts_common.contracts.events import FETCHER_RESULTS, FetcherResultData
from vehicle_debts_common.messaging.ports import Envelope, MessageBus

_logger = logging.getLogger(__name__)


class FetcherResultPublisher:
    """Builds and publishes one ``fetcher.results`` event per fetcher call.

    The event only feeds the circuit breaker of the orchestrator, so a broker failure is logged
    and does not abort the search (the ``completed`` event is the one that must not be lost).
    """

    def __init__(self, bus: MessageBus) -> None:
        """Creates the publisher.

        Args:
            bus: Message bus port (injected so tests can use the in-memory adapter).
        """

        self._bus = bus

    async def publish(
        self,
        *,
        fetcher: str,
        category: FetcherCategory,
        reference_id: str,
        protocol_id: str,
        duration_ms: int,
        attempts: int,
        error_type: FetcherErrorType | None,
    ) -> None:
        """Publishes the result; ``error_type`` ``None`` means success.

        The routing key is the ``protocol_id`` and the ``traceparent`` of the current trace is
        sent by the bus.
        """

        data = FetcherResultData(
            fetcher=fetcher,
            category=category,
            success=error_type is None,
            error_type=error_type,
            duration_ms=duration_ms,
            attempts=attempts,
            reference_id=reference_id,
        )
        envelope = Envelope.create(FETCHER_RESULTS, data.to_data())

        try:
            await self._bus.publish(FETCHER_RESULTS, envelope, routing_key=protocol_id)
        except Exception as error:
            # Best effort: losing a breaker input is better than losing the whole search.
            _logger.error(
                "failed to publish the fetcher result", extra={"error_type": type(error).__name__}
            )
