"""Tests of ``worker``: consumers, message handling and the worker loop (TC-30, TC-32, TC-33)."""

import asyncio
import io
import json
import logging
import runpy
import signal
from collections.abc import Iterator
from typing import Any
from uuid import UUID, uuid5

import pytest
from vehicle_debts_common.contracts.enums import BillStatus, DebtType, SearchOutcome
from vehicle_debts_common.contracts.events import (
    BILLS_COMPLETED,
    BILLS_REQUESTED,
    DEBTS_SEARCH_COMPLETED,
    DEBTS_SEARCH_REQUESTED,
    BillsCompletedData,
    BillsRequestedData,
    DebtsSearchCompletedData,
    DebtsSearchRequestedData,
    FoundDebt,
    RawResponse,
)
from vehicle_debts_common.logging import configure_logging
from vehicle_debts_common.messaging.memory import InMemoryMessageBus
from vehicle_debts_common.messaging.ports import Envelope
from vehicle_debts_common.tracing import current_trace_context, new_trace_context, use_trace_context

import worker
from core.domain.outcome import FailureReason, FetchOutcome
from core.domain.requests import BillFetchRequest, FetchRequest
from tests.support import (
    BARCODE,
    CHANGED_AMOUNT,
    FAMILY_A,
    IPVA_AMOUNT,
    IPVA_DUE_DATE,
    ITEM_ID,
    MULTA_AMOUNT,
    MULTA_DUE_DATE,
    NOW,
    ORDER_ID,
    PLATE,
    PROTOCOL_ID,
    REQUEST_ID,
    SEARCH_ID,
    make_bill_debt,
    make_bill_reply,
    make_debts,
)

OTHER_PLATE = "XYZ9A87"
HTTP_UNAVAILABLE = 503
ONE_ATTEMPT = 1
SECOND_ATTEMPT = 2
SCOPE_ENV = (
    "ORCHESTRATOR_URL",
    "MOCK_PROVIDERS_URL",
    "FETCH_STRATEGIES_REPLICAS",
    "MESSAGE_BROKER",
)


def raw_response(attempt: int = ONE_ATTEMPT, status_code: int = 200) -> RawResponse:
    """Raw answer of the fetcher A received at the reference instant."""

    return RawResponse(
        fetcher=FAMILY_A,
        attempt=attempt,
        status_code=status_code,
        content_type="application/json",
        body="{}",
        received_at=NOW,
    )


def debts_outcome(**changes: Any) -> FetchOutcome:
    """Successful outcome of a debt search; ``changes`` override the fields."""

    fields: dict[str, Any] = {
        "success": True,
        "payload": make_debts(),
        "fetcher": FAMILY_A,
        "family": FAMILY_A,
        "responded_at": NOW,
        "raw_responses": (raw_response(),),
    }
    fields.update(changes)

    return FetchOutcome(**fields)


def bill_outcome(status: BillStatus = BillStatus.ISSUED, **changes: Any) -> FetchOutcome:
    """Successful outcome of a bill; ``changes`` override the fields."""

    fields: dict[str, Any] = {
        "success": True,
        "payload": make_bill_reply(status).payload,
        "fetcher": FAMILY_A,
        "family": FAMILY_A,
        "responded_at": NOW,
        "raw_responses": (raw_response(),),
    }
    fields.update(changes)

    return FetchOutcome(**fields)


def failed_outcome(reason: FailureReason = FailureReason.NO_FETCHER_AVAILABLE) -> FetchOutcome:
    """Failed outcome that kept the raw answer of a fetcher that failed."""

    return FetchOutcome(
        success=False,
        failure_reason=reason,
        raw_responses=(raw_response(status_code=HTTP_UNAVAILABLE),),
    )


class StubWorkflow:
    """Workflow that returns a preset outcome (or raises) and records the requests it received."""

    def __init__(self, result: FetchOutcome | Exception) -> None:
        """Creates the stub."""

        self._result = result
        self.requests: list[Any] = []

    async def run(self, request: Any) -> FetchOutcome:
        """Records the request and returns the outcome."""

        self.requests.append(request)
        if isinstance(self._result, Exception):
            raise self._result

        return self._result


class FailingBus:
    """Bus whose broker is down."""

    async def publish(self, exchange: str, envelope: Envelope, routing_key: str = "") -> None:
        """Always fails."""

        raise ConnectionError("broker fora do ar")


def debts_requested(plate: str = PLATE) -> Envelope:
    """``debts.search.requested`` of the reference search."""

    data = DebtsSearchRequestedData(search_id=SEARCH_ID, protocol_id=PROTOCOL_ID, plate=plate)

    return Envelope.create(DEBTS_SEARCH_REQUESTED, data.to_data())


def bills_requested() -> Envelope:
    """``bills.requested`` of the IPVA found by the fetcher A."""

    data = BillsRequestedData(
        request_id=REQUEST_ID,
        order_id=ORDER_ID,
        item_id=ITEM_ID,
        protocol_id=PROTOCOL_ID,
        plate=PLATE,
        family=FAMILY_A,
        debt=make_bill_debt(),
    )

    return Envelope.create(BILLS_REQUESTED, data.to_data())


def debts_completed(bus: InMemoryMessageBus) -> DebtsSearchCompletedData:
    """The only ``debts.search.completed`` published."""

    (message,) = bus.published
    assert (message.exchange, message.routing_key) == (DEBTS_SEARCH_COMPLETED, PROTOCOL_ID)

    return DebtsSearchCompletedData.model_validate(message.envelope.data)


def bills_completed(bus: InMemoryMessageBus) -> BillsCompletedData:
    """The only ``bills.completed`` published."""

    (message,) = bus.published
    assert (message.exchange, message.routing_key) == (BILLS_COMPLETED, PROTOCOL_ID)

    return BillsCompletedData.model_validate(message.envelope.data)


@pytest.fixture
def restore_root_logger() -> Iterator[None]:
    """Gives the root logger back as it was (``main`` and the tests reconfigure it)."""

    root = logging.getLogger()
    handlers, level = list(root.handlers), root.level

    yield

    root.handlers[:] = handlers
    root.setLevel(level)


@pytest.fixture
def json_logs(restore_root_logger: None) -> io.StringIO:
    """Captures the JSON logs of the service."""

    stream = io.StringIO()
    configure_logging(worker.SERVICE_NAME, level="INFO", stream=stream)

    return stream


@pytest.fixture
def clean_env(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    """Environment without any variable the worker reads."""

    for name in SCOPE_ENV:
        monkeypatch.delenv(name, raising=False)

    return monkeypatch


class TestReadRequiredEnv:
    """Required environment variables."""

    def test_value_is_read_without_the_surrounding_spaces(self) -> None:
        """O endereço configurado é lido sem os espaços que sobram nas pontas."""

        # Arrange
        environ = {"ORCHESTRATOR_URL": "  http://orquestrador  "}

        # Act
        value = worker.read_required_env("ORCHESTRATOR_URL", environ)

        # Assert
        assert value == "http://orquestrador"

    @pytest.mark.parametrize("environ", [{}, {"ORCHESTRATOR_URL": "   "}], ids=["ausente", "vazio"])
    def test_missing_or_blank_value_stops_the_startup(self, environ: dict[str, str]) -> None:
        """Faltando o endereço de um serviço obrigatório, o serviço não sobe e informa qual falta."""

        # Arrange / Act / Assert
        with pytest.raises(worker.ConfigurationError, match="ORCHESTRATOR_URL"):
            worker.read_required_env("ORCHESTRATOR_URL", environ)

    def test_process_environment_is_used_when_none_is_given(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Sem um ambiente informado, o serviço lê as variáveis do próprio processo."""

        # Arrange
        monkeypatch.setenv("ORCHESTRATOR_URL", "http://do-processo")

        # Act
        value = worker.read_required_env("ORCHESTRATOR_URL")

        # Assert
        assert value == "http://do-processo"


class TestDebtSearchConsumer:
    """Handling of ``debts.search.requested``."""

    async def test_found_debts_are_published_as_a_successful_search(
        self, bus: InMemoryMessageBus
    ) -> None:
        """Com as dívidas encontradas, o resultado da busca sai como sucesso, com o parceiro de cada dívida."""

        # Arrange
        stub = StubWorkflow(debts_outcome())
        consumer = worker.DebtSearchConsumer(stub, bus)

        # Act
        await consumer.handle(debts_requested())

        # Assert
        completed = debts_completed(bus)
        assert (completed.search_id, completed.plate) == (SEARCH_ID, PLATE)
        assert completed.status is SearchOutcome.SUCCESS
        assert completed.provider_responded_at == NOW
        assert completed.debts == [
            FoundDebt(
                type=DebtType.IPVA,
                original_amount=IPVA_AMOUNT,
                due_date=IPVA_DUE_DATE,
                fetcher=FAMILY_A,
                family=FAMILY_A,
            ),
            FoundDebt(
                type=DebtType.MULTA,
                original_amount=MULTA_AMOUNT,
                due_date=MULTA_DUE_DATE,
                fetcher=FAMILY_A,
                family=FAMILY_A,
            ),
        ]
        assert completed.raw_responses == [raw_response()]

    async def test_vehicle_without_debts_is_still_a_successful_search(
        self, bus: InMemoryMessageBus
    ) -> None:
        """Um veículo sem dívidas é uma busca bem-sucedida, com a lista de dívidas vazia."""

        # Arrange
        consumer = worker.DebtSearchConsumer(StubWorkflow(debts_outcome(payload=[])), bus)

        # Act
        await consumer.handle(debts_requested())

        # Assert
        completed = debts_completed(bus)
        assert (completed.status, completed.debts) == (SearchOutcome.SUCCESS, [])

    async def test_workflow_receives_the_search_and_the_protocol_of_the_message(
        self, bus: InMemoryMessageBus
    ) -> None:
        """A busca é pedida com a placa, o protocolo e o código da busca recebidos na mensagem."""

        # Arrange
        stub = StubWorkflow(debts_outcome())
        consumer = worker.DebtSearchConsumer(stub, bus)

        # Act
        await consumer.handle(debts_requested())

        # Assert
        assert stub.requests == [
            FetchRequest(reference_id=SEARCH_ID, protocol_id=PROTOCOL_ID, plate=PLATE)
        ]

    @pytest.mark.parametrize(
        "reason",
        [
            FailureReason.NO_FETCHER_AVAILABLE,
            FailureReason.ORCHESTRATOR_UNAVAILABLE,
            FailureReason.DEADLINE_EXCEEDED,
        ],
    )
    async def test_failed_search_is_published_as_failed_with_the_raw_answers(
        self, bus: InMemoryMessageBus, reason: FailureReason
    ) -> None:
        """Quando nenhum parceiro consegue responder, a busca é informada como falha, sem perder as respostas recebidas."""

        # Arrange
        consumer = worker.DebtSearchConsumer(StubWorkflow(failed_outcome(reason)), bus)

        # Act
        await consumer.handle(debts_requested())

        # Assert
        completed = debts_completed(bus)
        assert completed.status is SearchOutcome.FAILED
        assert (completed.debts, completed.provider_responded_at) == ([], None)
        assert completed.raw_responses == [raw_response(status_code=HTTP_UNAVAILABLE)]

    @pytest.mark.parametrize(
        "changes",
        [
            {"payload": None},
            {"responded_at": None},
            {"fetcher": None},
            {"family": None},
            {"success": False},
        ],
        ids=["sem-dividas", "sem-horario", "sem-parceiro", "sem-familia", "sem-sucesso"],
    )
    async def test_incomplete_success_is_published_as_failed(
        self, bus: InMemoryMessageBus, changes: dict[str, Any]
    ) -> None:
        """Um sucesso sem todos os dados necessários é informado como falha, para não travar quem espera."""

        # Arrange
        consumer = worker.DebtSearchConsumer(StubWorkflow(debts_outcome(**changes)), bus)

        # Act
        await consumer.handle(debts_requested())

        # Assert
        assert debts_completed(bus).status is SearchOutcome.FAILED

    async def test_unexpected_error_is_logged_and_the_search_is_published_as_failed(
        self, bus: InMemoryMessageBus, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Se algo inesperado quebra a busca, o erro é registrado e a busca é informada como falha."""

        # Arrange
        consumer = worker.DebtSearchConsumer(StubWorkflow(RuntimeError("defeito")), bus)

        # Act
        with caplog.at_level(logging.ERROR):
            await consumer.handle(debts_requested())

        # Assert
        assert debts_completed(bus).status is SearchOutcome.FAILED
        (record,) = [item for item in caplog.records if item.levelno == logging.ERROR]
        assert record.exc_info is not None
        assert record.exc_info[0] is RuntimeError
        assert PLATE not in record.getMessage()

    async def test_completed_event_reuses_an_id_derived_from_the_requested_one(
        self, bus: InMemoryMessageBus
    ) -> None:
        """Se a mesma mensagem chega duas vezes, o resultado sai com o mesmo identificador e é descartado como duplicado."""

        # Arrange
        consumer = worker.DebtSearchConsumer(StubWorkflow(debts_outcome()), bus)
        requested = debts_requested()

        # Act
        await consumer.handle(requested)
        await consumer.handle(requested)

        # Assert
        expected: UUID = uuid5(requested.event_id, DEBTS_SEARCH_COMPLETED)
        assert [message.envelope.event_id for message in bus.published] == [expected, expected]

    async def test_different_requests_produce_different_completed_ids(
        self, bus: InMemoryMessageBus
    ) -> None:
        """Mensagens diferentes geram resultados com identificadores diferentes."""

        # Arrange
        consumer = worker.DebtSearchConsumer(StubWorkflow(debts_outcome()), bus)

        # Act
        await consumer.handle(debts_requested())
        await consumer.handle(debts_requested())

        # Assert
        first, second = bus.published
        assert first.envelope.event_id != second.envelope.event_id

    async def test_invalid_message_is_refused_without_publishing_or_exposing_the_plate(
        self, bus: InMemoryMessageBus, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Uma mensagem fora do contrato é recusada, nada é publicado e a placa não aparece no erro nem no registro."""

        # Arrange
        stub = StubWorkflow(debts_outcome())
        consumer = worker.DebtSearchConsumer(stub, bus)
        invalid = Envelope.create(DEBTS_SEARCH_REQUESTED, {"search_id": SEARCH_ID, "plate": PLATE})

        # Act
        with caplog.at_level(logging.ERROR), pytest.raises(worker.InvalidMessageError) as raised:
            await consumer.handle(invalid)

        # Assert
        assert (bus.published, stub.requests) == ([], [])
        assert PLATE not in str(raised.value)
        assert PLATE not in caplog.text
        assert raised.value.__cause__ is None

    async def test_failure_to_publish_the_result_is_raised_so_the_message_is_redelivered(
        self,
    ) -> None:
        """Se o resultado não puder ser publicado, o erro sobe para a mensagem ser entregue de novo."""

        # Arrange
        consumer = worker.DebtSearchConsumer(StubWorkflow(debts_outcome()), FailingBus())

        # Act / Assert
        with pytest.raises(ConnectionError):
            await consumer.handle(debts_requested())

    async def test_result_goes_out_inside_the_trace_of_the_message(
        self, bus: InMemoryMessageBus
    ) -> None:
        """O resultado é publicado dentro do mesmo rastreio da mensagem recebida."""

        # Arrange
        consumer = worker.DebtSearchConsumer(StubWorkflow(debts_outcome()), bus)
        trace = new_trace_context()

        # Act
        with use_trace_context(trace):
            await consumer.handle(debts_requested())

        # Assert
        assert trace.trace_id in bus.published[0].headers["traceparent"]

    async def test_message_without_a_trace_gets_a_new_one_that_ends_with_the_message(
        self, bus: InMemoryMessageBus
    ) -> None:
        """Mensagem que chega sem rastreio ganha um novo, usado na resposta, e que não vaza para a próxima."""

        # Arrange
        consumer = worker.DebtSearchConsumer(StubWorkflow(debts_outcome()), bus)
        assert current_trace_context() is None

        # Act
        await consumer.handle(debts_requested())

        # Assert
        assert "traceparent" in bus.published[0].headers
        assert current_trace_context() is None

    async def test_logs_carry_the_trace_and_the_protocol_and_never_the_plate(
        self, bus: InMemoryMessageBus, json_logs: io.StringIO
    ) -> None:
        """Os registros do atendimento trazem o rastreio e o protocolo, e nunca a placa do veículo."""

        # Arrange
        consumer = worker.DebtSearchConsumer(StubWorkflow(debts_outcome()), bus)

        # Act
        await consumer.handle(debts_requested())

        # Assert
        lines = [json.loads(line) for line in json_logs.getvalue().splitlines()]
        assert [line["message"] for line in lines] == [
            "debt search requested",
            "debt search completed",
        ]
        assert all(line["protocol_id"] == PROTOCOL_ID and line["trace_id"] for line in lines)
        assert PLATE not in json_logs.getvalue()


class TestBillConsumer:
    """Handling of ``bills.requested``."""

    async def test_issued_bill_is_published_with_barcode_amount_and_fetcher(
        self, bus: InMemoryMessageBus
    ) -> None:
        """O boleto emitido sai com o código de barras, o valor e o parceiro que o emitiu."""

        # Arrange
        consumer = worker.BillConsumer(StubWorkflow(bill_outcome()), bus)

        # Act
        await consumer.handle(bills_requested())

        # Assert
        completed = bills_completed(bus)
        assert (completed.request_id, completed.item_id) == (REQUEST_ID, ITEM_ID)
        assert completed.status is BillStatus.ISSUED
        assert (completed.barcode, completed.amount, completed.fetcher) == (
            BARCODE,
            IPVA_AMOUNT,
            FAMILY_A,
        )
        assert completed.raw_responses == [raw_response()]

    async def test_workflow_receives_the_plate_the_family_and_the_debt_of_the_message(
        self, bus: InMemoryMessageBus
    ) -> None:
        """O boleto é pedido com a placa, o parceiro que achou a dívida e a dívida escolhida."""

        # Arrange
        stub = StubWorkflow(bill_outcome())
        consumer = worker.BillConsumer(stub, bus)

        # Act
        await consumer.handle(bills_requested())

        # Assert
        assert stub.requests == [
            BillFetchRequest(
                reference_id=REQUEST_ID,
                protocol_id=PROTOCOL_ID,
                plate=PLATE,
                family=FAMILY_A,
                debt=make_bill_debt(),
            )
        ]

    async def test_changed_amount_is_published_with_the_new_amount_and_no_barcode(
        self, bus: InMemoryMessageBus
    ) -> None:
        """Quando o valor da dívida mudou, o resultado informa o novo valor e nenhum código de barras."""

        # Arrange
        consumer = worker.BillConsumer(StubWorkflow(bill_outcome(BillStatus.AMOUNT_CHANGED)), bus)

        # Act
        await consumer.handle(bills_requested())

        # Assert
        completed = bills_completed(bus)
        assert (completed.status, completed.amount, completed.barcode) == (
            BillStatus.AMOUNT_CHANGED,
            CHANGED_AMOUNT,
            None,
        )

    async def test_already_paid_debt_is_published_without_barcode_and_amount(
        self, bus: InMemoryMessageBus
    ) -> None:
        """Quando a dívida já estava paga, o resultado informa isso, sem código de barras nem valor."""

        # Arrange
        consumer = worker.BillConsumer(StubWorkflow(bill_outcome(BillStatus.ALREADY_PAID)), bus)

        # Act
        await consumer.handle(bills_requested())

        # Assert
        completed = bills_completed(bus)
        assert (completed.status, completed.amount, completed.barcode) == (
            BillStatus.ALREADY_PAID,
            None,
            None,
        )

    @pytest.mark.parametrize(
        "outcome",
        [
            failed_outcome(),
            bill_outcome(payload=None),
            bill_outcome(responded_at=None),
            bill_outcome(success=False),
        ],
        ids=["falhou", "sem-boleto", "sem-horario", "sem-sucesso"],
    )
    async def test_failed_or_incomplete_outcome_is_published_as_failed(
        self, bus: InMemoryMessageBus, outcome: FetchOutcome
    ) -> None:
        """Se não foi possível emitir o boleto, o pedido é informado como falha, com as respostas recebidas."""

        # Arrange
        consumer = worker.BillConsumer(StubWorkflow(outcome), bus)

        # Act
        await consumer.handle(bills_requested())

        # Assert
        completed = bills_completed(bus)
        assert completed.status is BillStatus.FAILED
        assert (completed.barcode, completed.amount, completed.fetcher) == (None, None, None)
        assert completed.raw_responses == list(outcome.raw_responses)

    async def test_unexpected_error_is_logged_and_the_bill_is_published_as_failed(
        self, bus: InMemoryMessageBus, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Se algo inesperado quebra a emissão, o erro é registrado e o pedido é informado como falha."""

        # Arrange
        consumer = worker.BillConsumer(StubWorkflow(RuntimeError("defeito")), bus)

        # Act
        with caplog.at_level(logging.ERROR):
            await consumer.handle(bills_requested())

        # Assert
        assert bills_completed(bus).status is BillStatus.FAILED
        assert any(item.exc_info and item.exc_info[0] is RuntimeError for item in caplog.records)

    async def test_completed_event_reuses_an_id_derived_from_the_requested_one(
        self, bus: InMemoryMessageBus
    ) -> None:
        """Se o pedido de boleto chega duas vezes, o resultado sai com o mesmo identificador."""

        # Arrange
        consumer = worker.BillConsumer(StubWorkflow(bill_outcome()), bus)
        requested = bills_requested()

        # Act
        await consumer.handle(requested)
        await consumer.handle(requested)

        # Assert
        expected = uuid5(requested.event_id, BILLS_COMPLETED)
        assert [message.envelope.event_id for message in bus.published] == [expected, expected]

    async def test_invalid_message_is_refused_without_publishing(
        self, bus: InMemoryMessageBus
    ) -> None:
        """Um pedido de boleto fora do contrato é recusado e nada é publicado."""

        # Arrange
        stub = StubWorkflow(bill_outcome())
        consumer = worker.BillConsumer(stub, bus)
        invalid = Envelope.create(BILLS_REQUESTED, {"request_id": REQUEST_ID, "plate": PLATE})

        # Act / Assert
        with pytest.raises(worker.InvalidMessageError):
            await consumer.handle(invalid)
        assert (bus.published, stub.requests) == ([], [])

    async def test_failure_to_publish_the_result_is_raised_so_the_message_is_redelivered(
        self,
    ) -> None:
        """Se o resultado do boleto não puder ser publicado, o erro sobe para a mensagem ser entregue de novo."""

        # Arrange
        consumer = worker.BillConsumer(StubWorkflow(bill_outcome()), FailingBus())

        # Act / Assert
        with pytest.raises(ConnectionError):
            await consumer.handle(bills_requested())

    async def test_logs_carry_the_trace_and_the_protocol_and_never_the_plate(
        self, bus: InMemoryMessageBus, json_logs: io.StringIO
    ) -> None:
        """Os registros do boleto trazem o rastreio e o protocolo, e nunca a placa do veículo."""

        # Arrange
        consumer = worker.BillConsumer(StubWorkflow(bill_outcome()), bus)

        # Act
        await consumer.handle(bills_requested())

        # Assert
        lines = [json.loads(line) for line in json_logs.getvalue().splitlines()]
        assert [line["message"] for line in lines] == ["bill requested", "bill completed"]
        assert all(line["protocol_id"] == PROTOCOL_ID and line["trace_id"] for line in lines)
        assert PLATE not in json_logs.getvalue()


class TestFetchWorker:
    """Loop that consumes the two queues until it is asked to stop."""

    @staticmethod
    def _worker(
        bus: InMemoryMessageBus, debts: Any = None, bills: Any = None
    ) -> worker.FetchWorker:
        """Worker over the in-memory bus with stub workflows."""

        return worker.FetchWorker(
            bus,
            worker.DebtSearchConsumer(debts or StubWorkflow(debts_outcome()), bus),
            worker.BillConsumer(bills or StubWorkflow(bill_outcome()), bus),
        )

    async def test_worker_answers_both_kinds_of_message_while_running(
        self, bus: InMemoryMessageBus
    ) -> None:
        """Enquanto o serviço está no ar, ele atende tanto as buscas de dívidas quanto os pedidos de boleto."""

        # Arrange
        stop_event = asyncio.Event()
        task = asyncio.create_task(self._worker(bus).run(stop_event))
        await asyncio.sleep(0)

        # Act
        await bus.publish(DEBTS_SEARCH_REQUESTED, debts_requested(), routing_key=PROTOCOL_ID)
        await bus.publish(BILLS_REQUESTED, bills_requested(), routing_key=PROTOCOL_ID)
        stop_event.set()
        await task

        # Assert
        completed = [
            message.exchange for message in bus.published if message.exchange.endswith("completed")
        ]
        assert completed == [DEBTS_SEARCH_COMPLETED, BILLS_COMPLETED]

    async def test_worker_stops_consuming_and_closes_the_broker_when_asked_to_stop(
        self, bus: InMemoryMessageBus
    ) -> None:
        """Ao ser mandado parar, o serviço encerra a conexão com o broker e não atende mais mensagens."""

        # Arrange
        stop_event = asyncio.Event()
        task = asyncio.create_task(self._worker(bus).run(stop_event))
        await asyncio.sleep(0)

        # Act
        stop_event.set()
        await task

        # Assert
        with pytest.raises(RuntimeError, match="closed"):
            await bus.publish(DEBTS_SEARCH_REQUESTED, debts_requested(), routing_key=PROTOCOL_ID)

    async def test_message_that_cannot_be_processed_ends_in_the_dead_letter_queue(
        self, bus: InMemoryMessageBus
    ) -> None:
        """Uma mensagem inválida, entregue várias vezes sem sucesso, vai para a fila de mensagens mortas."""

        # Arrange
        stop_event = asyncio.Event()
        task = asyncio.create_task(self._worker(bus).run(stop_event))
        await asyncio.sleep(0)
        invalid = Envelope.create(DEBTS_SEARCH_REQUESTED, {"plate": PLATE})

        # Act
        await bus.publish(DEBTS_SEARCH_REQUESTED, invalid, routing_key=PROTOCOL_ID)
        stop_event.set()
        await task

        # Assert
        assert bus.dead_letters[worker.DEBT_SEARCH_QUEUE] == [invalid]
        assert [message.exchange for message in bus.published] == [DEBTS_SEARCH_REQUESTED]

    async def test_broker_is_closed_even_when_the_startup_fails(self) -> None:
        """Se o serviço não consegue conectar ao broker, ele ainda libera os recursos antes de falhar."""

        # Arrange
        broker = UnreachableBroker()
        failing_worker = worker.FetchWorker(
            broker,
            worker.DebtSearchConsumer(StubWorkflow(debts_outcome()), broker),
            worker.BillConsumer(StubWorkflow(bill_outcome()), broker),
        )

        # Act
        with pytest.raises(ConnectionError):
            await failing_worker.run(asyncio.Event())

        # Assert
        assert broker.closed is True


class UnreachableBroker:
    """Broker that cannot be reached."""

    def __init__(self) -> None:
        """Creates the broker open."""

        self.closed = False

    async def connect(self) -> None:
        """Always fails."""

        raise ConnectionError("broker inacessível")

    async def close(self) -> None:
        """Records that the resources were released."""

        self.closed = True


class TestServe:
    """Startup from the environment."""

    async def test_missing_orchestrator_url_stops_the_startup(
        self, clean_env: pytest.MonkeyPatch
    ) -> None:
        """Sem o endereço do orquestrador, o serviço não sobe."""

        # Arrange
        clean_env.setenv("MOCK_PROVIDERS_URL", "http://parceiros.test")

        # Act / Assert
        with pytest.raises(worker.ConfigurationError, match="ORCHESTRATOR_URL"):
            await worker.serve(asyncio.Event())

    async def test_missing_providers_url_stops_the_startup(
        self, clean_env: pytest.MonkeyPatch
    ) -> None:
        """Sem o endereço dos parceiros, o serviço não sobe."""

        # Arrange
        clean_env.setenv("ORCHESTRATOR_URL", "http://orquestrador.test")

        # Act / Assert
        with pytest.raises(worker.ConfigurationError, match="MOCK_PROVIDERS_URL"):
            await worker.serve(asyncio.Event())

    @pytest.mark.parametrize("replicas", ["abc", "0"])
    async def test_invalid_number_of_replicas_stops_the_startup(
        self, clean_env: pytest.MonkeyPatch, replicas: str
    ) -> None:
        """Um número de réplicas inválido faz o serviço falhar na subida, com a variável identificada."""

        # Arrange
        clean_env.setenv("ORCHESTRATOR_URL", "http://orquestrador.test")
        clean_env.setenv("MOCK_PROVIDERS_URL", "http://parceiros.test")
        clean_env.setenv("FETCH_STRATEGIES_REPLICAS", replicas)

        # Act / Assert
        with pytest.raises(worker.ConfigurationError, match="FETCH_STRATEGIES_REPLICAS"):
            await worker.serve(asyncio.Event())

    async def test_unknown_message_broker_stops_the_startup(
        self, clean_env: pytest.MonkeyPatch
    ) -> None:
        """Um broker de mensagens desconhecido impede o serviço de subir."""

        # Arrange
        clean_env.setenv("ORCHESTRATOR_URL", "http://orquestrador.test")
        clean_env.setenv("MOCK_PROVIDERS_URL", "http://parceiros.test")
        clean_env.setenv("MESSAGE_BROKER", "inexistente")

        # Act / Assert
        with pytest.raises(worker.BrokerConfigurationError):
            await worker.serve(asyncio.Event())

    async def test_service_starts_and_stops_cleanly_with_a_valid_environment(
        self, clean_env: pytest.MonkeyPatch, json_logs: io.StringIO
    ) -> None:
        """Com o ambiente correto, o serviço sobe, fica à escuta e para limpo quando mandado parar."""

        # Arrange
        clean_env.setenv("ORCHESTRATOR_URL", "http://orquestrador.test")
        clean_env.setenv("MOCK_PROVIDERS_URL", "http://parceiros.test")
        clean_env.setenv("MESSAGE_BROKER", "memory")
        stop_event = asyncio.Event()
        stop_event.set()

        # Act
        await asyncio.wait_for(worker.serve(stop_event), timeout=5)

        # Assert
        messages = [json.loads(line)["message"] for line in json_logs.getvalue().splitlines()]
        assert messages == ["fetch worker started", "fetch worker stopping"]


class TestRunUntilSignaled:
    """Shutdown by signal."""

    @pytest.mark.parametrize("stop_signal", worker.STOP_SIGNALS, ids=["SIGTERM", "SIGINT"])
    async def test_termination_signal_stops_the_service(
        self, monkeypatch: pytest.MonkeyPatch, stop_signal: int
    ) -> None:
        """Ao receber o pedido de desligamento do sistema, o serviço para de forma limpa."""

        # Arrange
        stopped = False

        async def fake_serve(stop_event: asyncio.Event) -> None:
            nonlocal stopped
            signal.raise_signal(stop_signal)
            await stop_event.wait()
            stopped = True

        monkeypatch.setattr(worker, "serve", fake_serve)

        # Act
        try:
            await asyncio.wait_for(worker.run_until_signaled(), timeout=5)
        finally:
            loop = asyncio.get_running_loop()
            for registered in worker.STOP_SIGNALS:
                loop.remove_signal_handler(registered)

        # Assert
        assert stopped is True


class TestMain:
    """Process entrypoint."""

    def test_invalid_configuration_exits_with_code_one(
        self,
        clean_env: pytest.MonkeyPatch,
        restore_root_logger: None,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """Com a configuração inválida, o processo termina com erro e o motivo fica registrado."""

        # Arrange / Act
        with pytest.raises(SystemExit) as raised:
            worker.main()

        # Assert
        assert raised.value.code == worker.EXIT_CONFIGURATION_ERROR
        assert "ORCHESTRATOR_URL is required" in capsys.readouterr().out

    def test_invalid_broker_exits_with_code_one(
        self, clean_env: pytest.MonkeyPatch, restore_root_logger: None
    ) -> None:
        """Com o broker de mensagens inválido, o processo termina com erro."""

        # Arrange
        clean_env.setenv("ORCHESTRATOR_URL", "http://orquestrador.test")
        clean_env.setenv("MOCK_PROVIDERS_URL", "http://parceiros.test")
        clean_env.setenv("MESSAGE_BROKER", "inexistente")

        # Act
        with pytest.raises(SystemExit) as raised:
            worker.main()

        # Assert
        assert raised.value.code == worker.EXIT_CONFIGURATION_ERROR

    def test_process_returns_normally_when_the_service_stops(
        self,
        monkeypatch: pytest.MonkeyPatch,
        restore_root_logger: None,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """Quando o serviço é encerrado normalmente, o processo termina sem erro."""

        # Arrange
        async def stopped_service() -> None:
            return None

        monkeypatch.setattr(worker, "run_until_signaled", stopped_service)

        # Act
        worker.main()

        # Assert
        assert capsys.readouterr().out == ""

    def test_running_the_module_as_a_script_starts_the_service(
        self, clean_env: pytest.MonkeyPatch, restore_root_logger: None
    ) -> None:
        """Executar o arquivo como programa inicia o serviço, que sai com erro se faltar configuração."""

        # Arrange / Act
        with pytest.raises(SystemExit) as raised:
            runpy.run_module("worker", run_name="__main__")

        # Assert
        assert raised.value.code == worker.EXIT_CONFIGURATION_ERROR
