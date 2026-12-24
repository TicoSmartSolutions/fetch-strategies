"""Entrypoint of ``fetch-strategies``: ``python -m worker``.

Consumes ``debts.search.requested`` and ``bills.requested``, runs the fetch workflow (RF-9, RF-10)
and publishes ``debts.search.completed`` / ``bills.completed`` with the raw provider responses.
Every valid message produces exactly one ``completed`` event, a success or a failure: a provider
or orchestrator failure is a ``FAILED`` event, not a lost message.

Environment: ``ORCHESTRATOR_URL`` and ``MOCK_PROVIDERS_URL`` (required), ``MESSAGE_BROKER`` and
``RABBITMQ_URL`` (broker), ``FETCH_STRATEGIES_REPLICAS`` (optional, default ``1``) and
``LOG_LEVEL`` (optional). A wrong configuration stops the worker at startup. ``SIGTERM`` and
``SIGINT`` stop it cleanly: it stops consuming and finishes the messages in progress.

Composition root: this module only wires the pieces (dependency injection); the fetch rules live
in ``core.workflow`` and the providers in ``providers``.

Idempotency (RNF-6): the worker keeps no state. A redelivered message runs the fetch again, and
the ``completed`` event reuses an ``event_id`` derived from the requested one, so the inbox of the
consumer (``debts-search-api`` / ``payments-api``) discards the duplicate.
"""

import asyncio
import logging
import os
import signal
import sys
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from uuid import UUID, uuid5

import httpx
from pydantic import ValidationError
from vehicle_debts_common.clock import Clock, SystemClock
from vehicle_debts_common.contracts.base import ContractModel
from vehicle_debts_common.contracts.enums import BillStatus, SearchOutcome
from vehicle_debts_common.contracts.events import (
    BILLS_COMPLETED,
    BILLS_REQUESTED,
    DEBTS_SEARCH_COMPLETED,
    DEBTS_SEARCH_REQUESTED,
    BillsCompletedData,
    BillsRequestedData,
    DebtsSearchCompletedData,
    DebtsSearchRequestedData,
)
from vehicle_debts_common.http import build_http_client
from vehicle_debts_common.logging import configure_logging, log_context
from vehicle_debts_common.messaging.factory import (
    BrokerConfigurationError,
    MessageBroker,
    build_message_broker,
)
from vehicle_debts_common.messaging.ports import Envelope, MessageBus
from vehicle_debts_common.tracing import current_trace_context, new_trace_context, use_trace_context

from core.domain import (
    BillFetchRequest,
    Debt,
    FetchOutcome,
    FetchRequest,
    IssuedBill,
    to_found_debt,
)
from core.resilience import RateLimiterRegistry, parse_replicas
from core.workflow import (
    BillWorkflow,
    DebtSearchWorkflow,
    FetcherResultPublisher,
    FetchWorkflow,
    OrchestratorClient,
)
from providers.registry import build_family_registry

SERVICE_NAME = "fetch-strategies"
DEBT_SEARCH_QUEUE = f"{SERVICE_NAME}.{DEBTS_SEARCH_REQUESTED}"
BILLS_QUEUE = f"{SERVICE_NAME}.{BILLS_REQUESTED}"
ORCHESTRATOR_URL_ENV = "ORCHESTRATOR_URL"
MOCK_PROVIDERS_URL_ENV = "MOCK_PROVIDERS_URL"
STOP_SIGNALS = (signal.SIGTERM, signal.SIGINT)
EXIT_CONFIGURATION_ERROR = 1

_logger = logging.getLogger(__name__)


class ConfigurationError(ValueError):
    """A required environment variable is missing; raised at startup."""


class InvalidMessageError(ValueError):
    """The message does not follow the contract of its event; it ends in the dead-letter queue."""


def read_required_env(name: str, environ: Mapping[str, str] | None = None) -> str:
    """Reads a required environment variable.

    Raises:
        ConfigurationError: If the variable is missing or blank.
    """

    source = os.environ if environ is None else environ
    value = source.get(name, "").strip()
    if not value:
        raise ConfigurationError(f"{name} is required.")

    return value


@contextmanager
def _message_trace() -> Iterator[None]:
    """Keeps every log line and every outgoing event of a message inside its trace.

    The bus adapters already run the handler inside the ``traceparent`` of the message headers;
    this only guarantees a trace (and the ``trace_id`` in the logs) when a handler is called
    outside an adapter.
    """

    with use_trace_context(current_trace_context() or new_trace_context()):
        yield


def _parse[ModelT: ContractModel](model: type[ModelT], envelope: Envelope) -> ModelT:
    """Validates the ``data`` of the envelope.

    Raises:
        InvalidMessageError: If the data does not follow the contract. The validation details are
            not kept because they echo the input, which has personal data (the plate).
    """

    try:
        return model.model_validate(envelope.data)
    except ValidationError:
        _logger.error("invalid message received", extra={"event_type": envelope.type})
        raise InvalidMessageError(f"Invalid {envelope.type} message.") from None


async def _run_safely[RequestT: FetchRequest, PayloadT](
    workflow: FetchWorkflow[RequestT, PayloadT], request: RequestT
) -> FetchOutcome[PayloadT]:
    """Runs the workflow and turns an unexpected error into a failed outcome.

    The workflow already reports provider and orchestrator failures as outcomes. Any other error
    is a bug: it is logged with its traceback and the fetch is still reported as ``FAILED``, so
    the waiting API does not stay pending until its deadline.
    """

    try:
        return await workflow.run(request)
    except Exception:
        _logger.exception("unexpected error in the fetch workflow; reporting the fetch as failed")
        return FetchOutcome(success=False)


async def _publish_completed(
    bus: MessageBus, exchange: str, data: ContractModel, *, protocol_id: str, requested: Envelope
) -> None:
    """Publishes the ``completed`` event, routed by the protocol.

    The ``event_id`` is derived from the requested event, so a redelivery publishes the same id
    and the consumer processes it once.
    """

    completed_id: UUID = uuid5(requested.event_id, exchange)
    envelope = Envelope.create(exchange, data.to_data(), event_id=completed_id)
    await bus.publish(exchange, envelope, routing_key=protocol_id)


def _is_successful[PayloadT](outcome: FetchOutcome[PayloadT]) -> bool:
    """Tells whether the outcome has everything a ``SUCCESS`` event needs.

    ``debts-search-api`` rejects a ``SUCCESS`` without ``provider_responded_at``, so a success
    without it is reported as failed instead of poisoning the consumer.
    """

    return outcome.success and outcome.payload is not None and outcome.responded_at is not None


class DebtSearchConsumer:
    """Handles ``debts.search.requested``: searches the debts and publishes the result."""

    def __init__(self, workflow: FetchWorkflow[FetchRequest, list[Debt]], bus: MessageBus) -> None:
        """Creates the consumer.

        Args:
            workflow: Debt search workflow.
            bus: Publishes ``debts.search.completed``.
        """

        self._workflow = workflow
        self._bus = bus

    async def handle(self, envelope: Envelope) -> None:
        """Searches the debts of the message and always publishes ``debts.search.completed``.

        An invalid message or a broker failure raises, so the adapter redelivers it and, after
        the delivery limit, sends it to the dead-letter queue.

        Raises:
            InvalidMessageError: If the message does not follow the contract.
        """

        with _message_trace():
            requested = _parse(DebtsSearchRequestedData, envelope)
            with log_context(protocol_id=requested.protocol_id):
                _logger.info("debt search requested", extra={"search_id": requested.search_id})
                request = FetchRequest(
                    reference_id=requested.search_id,
                    protocol_id=requested.protocol_id,
                    plate=requested.plate,
                )
                outcome = await _run_safely(self._workflow, request)
                completed = self._to_completed(requested, outcome)
                await _publish_completed(
                    self._bus,
                    DEBTS_SEARCH_COMPLETED,
                    completed,
                    protocol_id=requested.protocol_id,
                    requested=envelope,
                )
                _logger.info("debt search completed", extra={"status": completed.status})

    @staticmethod
    def _to_completed(
        requested: DebtsSearchRequestedData, outcome: FetchOutcome[list[Debt]]
    ) -> DebtsSearchCompletedData:
        """Maps the outcome: the debts on success, only the raw responses on failure."""

        raw_responses = list(outcome.raw_responses)
        if not _is_successful(outcome) or outcome.fetcher is None or outcome.family is None:
            return DebtsSearchCompletedData(
                search_id=requested.search_id,
                plate=requested.plate,
                status=SearchOutcome.FAILED,
                raw_responses=raw_responses,
            )

        debts = [to_found_debt(debt, outcome.fetcher, outcome.family) for debt in outcome.payload]

        return DebtsSearchCompletedData(
            search_id=requested.search_id,
            plate=requested.plate,
            status=SearchOutcome.SUCCESS,
            provider_responded_at=outcome.responded_at,
            debts=debts,
            raw_responses=raw_responses,
        )


class BillConsumer:
    """Handles ``bills.requested``: issues the bill on the family of the debt search (RN-17)."""

    def __init__(
        self, workflow: FetchWorkflow[BillFetchRequest, IssuedBill], bus: MessageBus
    ) -> None:
        """Creates the consumer.

        Args:
            workflow: Bill workflow.
            bus: Publishes ``bills.completed``.
        """

        self._workflow = workflow
        self._bus = bus

    async def handle(self, envelope: Envelope) -> None:
        """Issues the bill of the message and always publishes ``bills.completed``.

        An invalid message or a broker failure raises, so the adapter redelivers it and, after
        the delivery limit, sends it to the dead-letter queue.

        Raises:
            InvalidMessageError: If the message does not follow the contract.
        """

        with _message_trace():
            requested = _parse(BillsRequestedData, envelope)
            with log_context(protocol_id=requested.protocol_id):
                _logger.info(
                    "bill requested",
                    extra={"request_id": requested.request_id, "item_id": requested.item_id},
                )
                request = BillFetchRequest(
                    reference_id=requested.request_id,
                    protocol_id=requested.protocol_id,
                    plate=requested.plate,
                    family=requested.family,
                    debt=requested.debt,
                )
                outcome = await _run_safely(self._workflow, request)
                completed = self._to_completed(requested, outcome)
                await _publish_completed(
                    self._bus,
                    BILLS_COMPLETED,
                    completed,
                    protocol_id=requested.protocol_id,
                    requested=envelope,
                )
                _logger.info("bill completed", extra={"status": completed.status})

    @staticmethod
    def _to_completed(
        requested: BillsRequestedData, outcome: FetchOutcome[IssuedBill]
    ) -> BillsCompletedData:
        """Maps the outcome: the provider answer on success, ``FAILED`` otherwise."""

        raw_responses = list(outcome.raw_responses)
        if not _is_successful(outcome):
            return BillsCompletedData(
                request_id=requested.request_id,
                item_id=requested.item_id,
                status=BillStatus.FAILED,
                raw_responses=raw_responses,
            )

        bill = outcome.payload

        return BillsCompletedData(
            request_id=requested.request_id,
            item_id=requested.item_id,
            status=bill.status,
            barcode=bill.barcode,
            amount=bill.amount,
            fetcher=outcome.fetcher,
            raw_responses=raw_responses,
        )


class FetchWorker:
    """Subscribes the consumers to their queues and runs until asked to stop."""

    def __init__(
        self,
        broker: MessageBroker,
        debt_search_consumer: DebtSearchConsumer,
        bill_consumer: BillConsumer,
    ) -> None:
        """Creates the worker.

        Args:
            broker: Message broker; closed when the worker stops.
            debt_search_consumer: Handler of ``debts.search.requested``.
            bill_consumer: Handler of ``bills.requested``.
        """

        self._broker = broker
        self._debt_search_consumer = debt_search_consumer
        self._bill_consumer = bill_consumer

    async def run(self, stop_event: asyncio.Event) -> None:
        """Consumes until ``stop_event`` is set, then waits for the messages in progress.

        Raises:
            TopologyNotFoundError: If a queue does not exist (the broker is not ready).
        """

        try:
            await self._broker.connect()  # Fails fast when the broker is unreachable.
            await self._broker.subscribe(DEBT_SEARCH_QUEUE, self._debt_search_consumer.handle)
            await self._broker.subscribe(BILLS_QUEUE, self._bill_consumer.handle)

            _logger.info("fetch worker started")
            await stop_event.wait()
        finally:
            _logger.info("fetch worker stopping")
            await self._broker.close()


def build_worker(
    broker: MessageBroker,
    *,
    orchestrator_http: httpx.AsyncClient,
    providers_http: httpx.AsyncClient,
    clock: Clock,
    replicas: int,
) -> FetchWorker:
    """Composes the worker with all its dependencies (the clients are owned by the caller).

    Both workflows share the registry and the rate limiters: the quota of a provider is spent by
    the debt searches and by the bills together.

    Args:
        broker: Message broker (bus used to consume and to publish).
        orchestrator_http: HTTP client whose base URL is ``ORCHESTRATOR_URL``.
        providers_http: HTTP client whose base URL is ``MOCK_PROVIDERS_URL``.
        clock: Source of the ``received_at`` of the raw responses.
        replicas: Pods sharing the quota of each provider (``FETCH_STRATEGIES_REPLICAS``).
    """

    selector = OrchestratorClient(orchestrator_http)
    registry = build_family_registry(providers_http)
    rate_limiters = RateLimiterRegistry(replicas)
    result_publisher = FetcherResultPublisher(broker)

    debt_search = DebtSearchWorkflow(
        selector=selector,
        registry=registry,
        rate_limiters=rate_limiters,
        result_publisher=result_publisher,
        clock=clock,
    )
    bills = BillWorkflow(
        selector=selector,
        registry=registry,
        rate_limiters=rate_limiters,
        result_publisher=result_publisher,
        clock=clock,
    )

    return FetchWorker(broker, DebtSearchConsumer(debt_search, broker), BillConsumer(bills, broker))


def _read_replicas() -> int:
    """Reads ``FETCH_STRATEGIES_REPLICAS``, turning an invalid value into a startup error."""

    try:
        return parse_replicas()
    except ValueError as error:
        raise ConfigurationError(str(error)) from error


async def serve(stop_event: asyncio.Event) -> None:
    """Builds the worker from the environment and runs it until ``stop_event`` is set.

    Raises:
        ConfigurationError: If a URL is missing or ``FETCH_STRATEGIES_REPLICAS`` is invalid.
        BrokerConfigurationError: If the messaging environment is invalid.
    """

    orchestrator_url = read_required_env(ORCHESTRATOR_URL_ENV)
    providers_url = read_required_env(MOCK_PROVIDERS_URL_ENV)
    replicas = _read_replicas()
    broker = build_message_broker()

    async with (
        build_http_client(base_url=orchestrator_url) as orchestrator_http,
        build_http_client(base_url=providers_url) as providers_http,
    ):
        worker = build_worker(
            broker,
            orchestrator_http=orchestrator_http,
            providers_http=providers_http,
            clock=SystemClock(),
            replicas=replicas,
        )
        await worker.run(stop_event)


async def run_until_signaled() -> None:
    """Runs the worker until ``SIGTERM`` or ``SIGINT`` arrives."""

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for stop_signal in STOP_SIGNALS:
        loop.add_signal_handler(stop_signal, stop_event.set)

    await serve(stop_event)


def main() -> None:
    """Starts the worker; exits with code 1 when the configuration is invalid."""

    configure_logging(SERVICE_NAME)
    try:
        asyncio.run(run_until_signaled())
    except (ConfigurationError, BrokerConfigurationError) as error:
        _logger.critical("invalid configuration: %s", error)
        sys.exit(EXIT_CONFIGURATION_ERROR)


if __name__ == "__main__":
    main()
