"""End-to-end tests of the worker: the real wiring over the in-memory bus and fake HTTP services.

Only the external services are faked (orchestrator and providers, through ``httpx.MockTransport``);
the consumers, workflows, rate limits, resilience stack and provider adapters are the real ones
(TC-28, TC-30, TC-32, TC-33).
"""

import asyncio
import io
import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator, Mapping, Sequence
from typing import Any

import httpx
import pytest
from vehicle_debts_common.contracts.enums import (
    BillStatus,
    FetcherCategory,
    FetcherErrorType,
    SearchOutcome,
)
from vehicle_debts_common.contracts.events import (
    BILLS_COMPLETED,
    BILLS_REQUESTED,
    DEBTS_SEARCH_COMPLETED,
    DEBTS_SEARCH_REQUESTED,
    FETCHER_RESULTS,
    BillsCompletedData,
    BillsRequestedData,
    DebtsSearchCompletedData,
    DebtsSearchRequestedData,
    FetcherResultData,
)
from vehicle_debts_common.logging import configure_logging
from vehicle_debts_common.messaging.memory import InMemoryMessageBus
from vehicle_debts_common.messaging.ports import Envelope

import worker
from tests.conftest import ClientFactory, Handler
from tests.support import (
    BARCODE,
    CHANGED_AMOUNT,
    FAMILY_A,
    FAMILY_B,
    IPVA_AMOUNT,
    ITEM_ID,
    NOW,
    ORCHESTRATOR_URL,
    ORDER_ID,
    PLATE,
    PROTOCOL_ID,
    PROVIDERS_URL,
    REQUEST_ID,
    SEARCH_ID,
    FakeClock,
    HttpScript,
    json_response,
    make_bill_debt,
    make_debts,
    provider_a_bill_body,
    provider_a_debts_body,
    provider_b_bill_body,
    provider_b_debts_body,
    xml_response,
)

HTTP_UNAVAILABLE = 503
HTTP_NO_CONTENT = 204
DEBTS_PATH_A = f"/provider-a/debts/{PLATE}"
DEBTS_PATH_B = f"/provider-b/debts/{PLATE}"
BILLS_PATH_A = "/provider-a/bills"
BILLS_PATH_B = "/provider-b/bills"
DEBT_SEARCH = "debt-search"
BILLS = "bills"
GENEROUS_RATE_LIMIT = 120
ONE_CALL_PER_MINUTE = 1
TWO_CALLS_PER_MINUTE = 2
TWO_PODS = 2

type Starter = Callable[..., Awaitable[None]]


def selection(fetcher: str, rate_limit_per_minute: int = GENEROUS_RATE_LIMIT) -> dict[str, Any]:
    """Answer of the orchestrator choosing ``fetcher``, with a single attempt and no backoff."""

    return {
        "fetcher": fetcher,
        "family": fetcher,
        "timeout_ms": 3000,
        "rate_limit_per_minute": rate_limit_per_minute,
        "retry": {"max_attempts": 1, "backoff_base_ms": 0, "backoff_max_ms": 0, "jitter_ms": 0},
    }


class FakeOrchestrator:
    """Orchestrator that answers the next fetcher of the category, or 204 when there is none."""

    def __init__(self, selections: Mapping[str, Sequence[dict[str, Any]]]) -> None:
        """Creates the orchestrator; ``selections`` maps a category to its fetchers in order."""

        self._selections = selections
        self.requests: list[dict[str, Any]] = []

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        """Answers the selection by the number of fetchers already tried."""

        body = json.loads(request.content)
        self.requests.append(body)
        available = self._selections.get(body["category"], [])
        position = len(body["tried"])
        if position >= len(available):
            return httpx.Response(HTTP_NO_CONTENT)

        return json_response(json.dumps(available[position]))


class FakeProviders:
    """Providers service: one scripted list of answers per path."""

    def __init__(self, scripts: Mapping[str, HttpScript]) -> None:
        """Creates the service."""

        self.scripts = scripts

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        """Delegates to the script of the path."""

        return await self.scripts[request.url.path](request)


def providers(answers: Mapping[str, httpx.Response]) -> FakeProviders:
    """Builds the providers service that always gives the same answer on each path."""

    return FakeProviders({path: HttpScript(answer) for path, answer in answers.items()})


def provider_a_down_and_b_up() -> FakeProviders:
    """Providers where the A answers 503 and the B answers the debts in XML."""

    return providers(
        {
            DEBTS_PATH_A: json_response("erro", HTTP_UNAVAILABLE),
            DEBTS_PATH_B: xml_response(provider_b_debts_body()),
        }
    )


def a_then_b() -> FakeOrchestrator:
    """Orchestrator that offers the provider A and then the B for the debt search."""

    return FakeOrchestrator({DEBT_SEARCH: [selection(FAMILY_A), selection(FAMILY_B)]})


@pytest.fixture
def broker() -> InMemoryMessageBus:
    """In-memory broker, the same adapter the service uses with ``MESSAGE_BROKER=memory``."""

    return InMemoryMessageBus()


@pytest.fixture
async def started(
    broker: InMemoryMessageBus, http_client_factory: ClientFactory
) -> AsyncIterator[Starter]:
    """Factory that starts the real worker over the fake services and stops it at the end."""

    running: list[tuple[asyncio.Event, asyncio.Task[None]]] = []

    async def start(orchestrator: Handler, provider_service: Handler, replicas: int = 1) -> None:
        stop_event = asyncio.Event()
        fetch_worker = worker.build_worker(
            broker,
            orchestrator_http=http_client_factory(orchestrator, ORCHESTRATOR_URL),
            providers_http=http_client_factory(provider_service, PROVIDERS_URL),
            clock=FakeClock(),
            replicas=replicas,
        )
        task = asyncio.create_task(fetch_worker.run(stop_event))
        running.append((stop_event, task))
        await asyncio.sleep(0)

    yield start

    for stop_event, task in running:
        stop_event.set()
        await task


@pytest.fixture
def json_logs() -> Iterator[io.StringIO]:
    """Captures the JSON logs of the whole flow and restores the root logger afterwards."""

    root = logging.getLogger()
    handlers, level = list(root.handlers), root.level
    stream = io.StringIO()
    configure_logging(worker.SERVICE_NAME, level="INFO", stream=stream)

    yield stream

    root.handlers[:] = handlers
    root.setLevel(level)


def search_requested() -> Envelope:
    """``debts.search.requested`` of the reference search."""

    data = DebtsSearchRequestedData(search_id=SEARCH_ID, protocol_id=PROTOCOL_ID, plate=PLATE)

    return Envelope.create(DEBTS_SEARCH_REQUESTED, data.to_data())


async def search(broker: InMemoryMessageBus, requested: Envelope | None = None) -> None:
    """Publishes ``debts.search.requested``."""

    await broker.publish(
        DEBTS_SEARCH_REQUESTED, requested or search_requested(), routing_key=PROTOCOL_ID
    )


async def bill(broker: InMemoryMessageBus, family: str = FAMILY_A) -> None:
    """Publishes ``bills.requested`` of the IPVA."""

    data = BillsRequestedData(
        request_id=REQUEST_ID,
        order_id=ORDER_ID,
        item_id=ITEM_ID,
        protocol_id=PROTOCOL_ID,
        plate=PLATE,
        family=family,
        debt=make_bill_debt(),
    )
    await broker.publish(
        BILLS_REQUESTED,
        Envelope.create(BILLS_REQUESTED, data.to_data()),
        routing_key=PROTOCOL_ID,
    )


def published(broker: InMemoryMessageBus, exchange: str) -> list[Envelope]:
    """Envelopes published to the exchange."""

    return [item.envelope for item in broker.published if item.exchange == exchange]


def search_results(broker: InMemoryMessageBus) -> list[DebtsSearchCompletedData]:
    """Every ``debts.search.completed`` published."""

    return [
        DebtsSearchCompletedData.model_validate(envelope.data)
        for envelope in published(broker, DEBTS_SEARCH_COMPLETED)
    ]


def search_result(broker: InMemoryMessageBus) -> DebtsSearchCompletedData:
    """The only ``debts.search.completed`` published."""

    (completed,) = search_results(broker)

    return completed


def bill_result(broker: InMemoryMessageBus) -> BillsCompletedData:
    """The only ``bills.completed`` published."""

    (envelope,) = published(broker, BILLS_COMPLETED)

    return BillsCompletedData.model_validate(envelope.data)


def fetcher_results(broker: InMemoryMessageBus) -> list[FetcherResultData]:
    """``fetcher.results`` published, in order."""

    return [FetcherResultData.model_validate(e.data) for e in published(broker, FETCHER_RESULTS)]


class TestDebtSearch:
    """Debt search from the request to the published result."""

    async def test_provider_a_answers_and_the_debts_are_published(
        self, started: Starter, broker: InMemoryMessageBus
    ) -> None:
        """O Provedor A responde, e as dívidas da placa saem no resultado da busca, já no formato único."""

        # Arrange
        orchestrator = FakeOrchestrator({DEBT_SEARCH: [selection(FAMILY_A)]})
        service = providers({DEBTS_PATH_A: json_response(provider_a_debts_body())})
        await started(orchestrator, service)

        # Act
        await search(broker)

        # Assert
        completed = search_result(broker)
        assert completed.status is SearchOutcome.SUCCESS
        assert completed.provider_responded_at == NOW
        assert [(d.type, d.original_amount, d.fetcher, d.family) for d in completed.debts] == [
            (debt.type, debt.original_amount, FAMILY_A, FAMILY_A) for debt in make_debts()
        ]
        (raw,) = completed.raw_responses
        assert (raw.fetcher, raw.attempt, raw.status_code) == (FAMILY_A, 1, 200)
        assert raw.body == provider_a_debts_body()
        assert [result.success for result in fetcher_results(broker)] == [True]

    async def test_provider_a_down_falls_back_to_provider_b_with_the_same_debts(
        self, started: Starter, broker: InMemoryMessageBus
    ) -> None:
        """Com o Provedor A fora do ar, o B responde em XML e entrega as mesmas dívidas, marcadas como dele."""

        # Arrange
        orchestrator = a_then_b()
        await started(orchestrator, provider_a_down_and_b_up())

        # Act
        await search(broker)

        # Assert
        completed = search_result(broker)
        assert completed.status is SearchOutcome.SUCCESS
        assert {(debt.fetcher, debt.family) for debt in completed.debts} == {(FAMILY_B, FAMILY_B)}
        assert [debt.original_amount for debt in completed.debts] == [
            debt.original_amount for debt in make_debts()
        ]
        assert [(raw.fetcher, raw.status_code) for raw in completed.raw_responses] == [
            (FAMILY_A, HTTP_UNAVAILABLE),
            (FAMILY_B, 200),
        ]
        assert [request["tried"] for request in orchestrator.requests] == [[], [FAMILY_A]]

    async def test_each_provider_call_is_reported_to_the_orchestrator(
        self, started: Starter, broker: InMemoryMessageBus
    ) -> None:
        """A falha do Provedor A e o sucesso do B são informados ao orquestrador, cada um com seu tipo e categoria."""

        # Arrange
        await started(a_then_b(), provider_a_down_and_b_up())

        # Act
        await search(broker)

        # Assert
        failed, succeeded = fetcher_results(broker)
        assert (failed.fetcher, failed.success, failed.error_type) == (
            FAMILY_A,
            False,
            FetcherErrorType.UNAVAILABLE,
        )
        assert (succeeded.fetcher, succeeded.success, succeeded.error_type) == (
            FAMILY_B,
            True,
            None,
        )
        assert {(r.category, r.reference_id) for r in fetcher_results(broker)} == {
            (FetcherCategory.DEBT_SEARCH, SEARCH_ID)
        }

    async def test_all_providers_failing_publishes_a_failed_search_with_every_raw_answer(
        self, started: Starter, broker: InMemoryMessageBus
    ) -> None:
        """Se nenhum parceiro consegue responder, a busca é informada como falha e guarda todas as respostas recebidas."""

        # Arrange
        service = providers(
            {
                DEBTS_PATH_A: json_response("erro", HTTP_UNAVAILABLE),
                DEBTS_PATH_B: xml_response("erro", HTTP_UNAVAILABLE),
            }
        )
        await started(a_then_b(), service)

        # Act
        await search(broker)

        # Assert
        completed = search_result(broker)
        assert completed.status is SearchOutcome.FAILED
        assert (completed.debts, completed.provider_responded_at) == ([], None)
        assert [raw.fetcher for raw in completed.raw_responses] == [FAMILY_A, FAMILY_B]

    async def test_malicious_xml_from_provider_b_is_refused_and_the_search_fails(
        self, started: Starter, broker: InMemoryMessageBus
    ) -> None:
        """Uma resposta XML maliciosa do Provedor B é recusada, sem ler arquivos do servidor, e a busca falha."""

        # Arrange
        malicious = (
            '<?xml version="1.0"?>'
            '<!DOCTYPE response [<!ENTITY secret SYSTEM "file:///etc/passwd">]>'
            f"<response><plate>{PLATE}</plate><debts/></response>"
        )
        orchestrator = FakeOrchestrator({DEBT_SEARCH: [selection(FAMILY_B)]})
        await started(orchestrator, providers({DEBTS_PATH_B: xml_response(malicious)}))

        # Act
        await search(broker)

        # Assert
        assert search_result(broker).status is SearchOutcome.FAILED
        (result,) = fetcher_results(broker)
        assert result.error_type is FetcherErrorType.INVALID_RESPONSE

    async def test_orchestrator_down_publishes_a_failed_search(
        self, started: Starter, broker: InMemoryMessageBus
    ) -> None:
        """Com o orquestrador fora do ar, a busca é informada como falha em vez de ficar sem resposta."""

        # Arrange
        async def down(request: httpx.Request) -> httpx.Response:
            return httpx.Response(HTTP_UNAVAILABLE)

        await started(down, providers({DEBTS_PATH_A: json_response("{}")}))

        # Act
        await search(broker)

        # Assert
        completed = search_result(broker)
        assert (completed.status, completed.raw_responses) == (SearchOutcome.FAILED, [])
        assert published(broker, FETCHER_RESULTS) == []

    async def test_same_message_delivered_twice_publishes_the_same_result_id(
        self, started: Starter, broker: InMemoryMessageBus
    ) -> None:
        """Se a mesma busca é entregue duas vezes, o resultado sai nas duas com o mesmo identificador."""

        # Arrange
        orchestrator = FakeOrchestrator({DEBT_SEARCH: [selection(FAMILY_A)]})
        service = providers({DEBTS_PATH_A: json_response(provider_a_debts_body())})
        await started(orchestrator, service)
        requested = search_requested()

        # Act
        await search(broker, requested)
        await search(broker, requested)

        # Assert
        first, second = published(broker, DEBTS_SEARCH_COMPLETED)
        assert first.event_id == second.event_id

    async def test_logs_of_the_whole_flow_never_contain_the_plate(
        self, started: Starter, broker: InMemoryMessageBus, json_logs: io.StringIO
    ) -> None:
        """Nenhum registro do atendimento completo, nem dos parceiros, expõe a placa do veículo."""

        # Arrange
        await started(a_then_b(), provider_a_down_and_b_up())

        # Act
        await search(broker)

        # Assert
        output = json_logs.getvalue()
        lines = [json.loads(line) for line in output.splitlines()]
        handled = [line for line in lines if line.get("protocol_id") == PROTOCOL_ID]
        assert PLATE not in output
        assert handled
        assert all(line.get("trace_id") for line in handled)
        assert any(line.get("fetcher") == FAMILY_B for line in handled)


class TestBill:
    """Bill issuing from the request to the published result."""

    async def test_issued_bill_is_published_with_barcode_and_amount(
        self, started: Starter, broker: InMemoryMessageBus
    ) -> None:
        """O parceiro emite o boleto e o resultado sai com o código de barras e o valor."""

        # Arrange
        orchestrator = FakeOrchestrator({BILLS: [selection(FAMILY_A)]})
        service = providers({BILLS_PATH_A: json_response(provider_a_bill_body())})
        await started(orchestrator, service)

        # Act
        await bill(broker)

        # Assert
        completed = bill_result(broker)
        assert completed.status is BillStatus.ISSUED
        assert (completed.barcode, completed.amount, completed.fetcher) == (
            BARCODE,
            IPVA_AMOUNT,
            FAMILY_A,
        )
        (asked,) = orchestrator.requests
        assert (asked["category"], asked["family"]) == (BILLS, FAMILY_A)
        assert [result.category for result in fetcher_results(broker)] == [FetcherCategory.BILLS]

    async def test_bill_is_issued_on_provider_b_in_xml_when_the_debt_came_from_it(
        self, started: Starter, broker: InMemoryMessageBus
    ) -> None:
        """Para uma dívida do Provedor B, o boleto é pedido ao B em XML e volta emitido."""

        # Arrange
        orchestrator = FakeOrchestrator({BILLS: [selection(FAMILY_B)]})
        service = providers({BILLS_PATH_B: xml_response(provider_b_bill_body())})
        await started(orchestrator, service)

        # Act
        await bill(broker, FAMILY_B)

        # Assert
        completed = bill_result(broker)
        assert (completed.status, completed.barcode, completed.fetcher) == (
            BillStatus.ISSUED,
            BARCODE,
            FAMILY_B,
        )

    async def test_changed_amount_is_published_with_the_new_amount(
        self, started: Starter, broker: InMemoryMessageBus
    ) -> None:
        """Quando o parceiro informa que o valor mudou, o resultado traz o novo valor e nenhum código de barras."""

        # Arrange
        body = provider_a_bill_body(BillStatus.AMOUNT_CHANGED, barcode=None, amount="1650.00")
        orchestrator = FakeOrchestrator({BILLS: [selection(FAMILY_A)]})
        await started(orchestrator, providers({BILLS_PATH_A: json_response(body)}))

        # Act
        await bill(broker)

        # Assert
        completed = bill_result(broker)
        assert (completed.status, completed.amount, completed.barcode) == (
            BillStatus.AMOUNT_CHANGED,
            CHANGED_AMOUNT,
            None,
        )
        assert fetcher_results(broker)[0].success is True

    async def test_already_paid_debt_is_published_as_such(
        self, started: Starter, broker: InMemoryMessageBus
    ) -> None:
        """Quando a dívida já foi paga, o resultado informa isso e o parceiro não é considerado falho."""

        # Arrange
        body = provider_a_bill_body(BillStatus.ALREADY_PAID, barcode=None, amount=None)
        orchestrator = FakeOrchestrator({BILLS: [selection(FAMILY_A)]})
        await started(orchestrator, providers({BILLS_PATH_A: json_response(body)}))

        # Act
        await bill(broker)

        # Assert
        assert bill_result(broker).status is BillStatus.ALREADY_PAID
        assert fetcher_results(broker)[0].success is True

    async def test_provider_failure_publishes_a_failed_bill(
        self, started: Starter, broker: InMemoryMessageBus
    ) -> None:
        """Se o parceiro da dívida não consegue emitir o boleto, o pedido é informado como falha."""

        # Arrange
        orchestrator = FakeOrchestrator({BILLS: [selection(FAMILY_A)]})
        service = providers({BILLS_PATH_A: json_response("erro", HTTP_UNAVAILABLE)})
        await started(orchestrator, service)

        # Act
        await bill(broker)

        # Assert
        completed = bill_result(broker)
        assert (completed.status, completed.barcode, completed.amount) == (
            BillStatus.FAILED,
            None,
            None,
        )
        assert [raw.status_code for raw in completed.raw_responses] == [HTTP_UNAVAILABLE]


class TestSharedQuota:
    """The quota of a provider is spent by the searches and the bills together (TC-32)."""

    async def test_bill_is_skipped_when_the_search_already_used_the_quota_of_the_provider(
        self, started: Starter, broker: InMemoryMessageBus
    ) -> None:
        """A busca gasta a única consulta por minuto do parceiro, então o boleto não é pedido a ele."""

        # Arrange
        quota = [selection(FAMILY_A, ONE_CALL_PER_MINUTE)]
        orchestrator = FakeOrchestrator({DEBT_SEARCH: quota, BILLS: quota})
        bills_script = HttpScript(json_response(provider_a_bill_body()))
        service = FakeProviders(
            {
                DEBTS_PATH_A: HttpScript(json_response(provider_a_debts_body())),
                BILLS_PATH_A: bills_script,
            }
        )
        await started(orchestrator, service)
        await search(broker)

        # Act
        await bill(broker)

        # Assert
        assert bills_script.requests == []
        assert bill_result(broker).status is BillStatus.FAILED
        assert len(fetcher_results(broker)) == 1

    async def test_quota_of_the_provider_is_split_between_the_pods(
        self, started: Starter, broker: InMemoryMessageBus
    ) -> None:
        """Com duas réplicas, cada uma pode usar só metade do limite do parceiro."""

        # Arrange
        quota = [selection(FAMILY_A, TWO_CALLS_PER_MINUTE)]
        script = HttpScript(json_response(provider_a_debts_body()))
        await started(
            FakeOrchestrator({DEBT_SEARCH: quota}),
            FakeProviders({DEBTS_PATH_A: script}),
            TWO_PODS,
        )

        # Act
        await search(broker)
        await search(broker)

        # Assert
        assert len(script.requests) == 1
        assert [result.status for result in search_results(broker)] == [
            SearchOutcome.SUCCESS,
            SearchOutcome.FAILED,
        ]
