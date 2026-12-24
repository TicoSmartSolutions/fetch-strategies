"""Tests of the fetch workflow (Template Method) with its debt search and bill variants.

Covers TC-30 (fallback, retry and deadline), TC-32 (quota and hot query) and TC-33
(``fetcher.results`` of every real call).
"""

from collections.abc import Callable
from dataclasses import dataclass

import pytest
from vehicle_debts_common.contracts.enums import (
    BillStatus,
    FetcherCategory,
    FetcherErrorType,
)
from vehicle_debts_common.contracts.events import FETCHER_RESULTS, FetcherResultData
from vehicle_debts_common.messaging.memory import InMemoryMessageBus

from core.contracts.errors import (
    InvalidProviderResponseError,
    OrchestratorUnavailableError,
    ProviderTimeoutError,
    ProviderUnavailableError,
)
from core.domain.outcome import FailureReason
from core.domain.requests import BillFetchRequest, FetchRequest
from core.resilience.rate_limit import RateLimiterRegistry
from core.workflow.bills import BillWorkflow
from core.workflow.debt_search import DebtSearchWorkflow
from core.workflow.fetch_workflow import DEFAULT_DEADLINE_SECONDS
from core.workflow.result_publisher import FetcherResultPublisher
from providers.registry import FetcherFamilyRegistry
from tests.support import (
    FAMILY_A,
    FAMILY_B,
    NOW,
    PLATE,
    PROTOCOL_ID,
    REQUEST_ID,
    SEARCH_ID,
    SHORT_TIMEOUT_MS,
    FakeClock,
    FakeFamily,
    FakeMonotonic,
    ScriptedProvider,
    ScriptedSelector,
    Slow,
    make_bill_debt,
    make_bill_reply,
    make_debts,
    make_debts_reply,
    make_response,
    make_selection,
)

DEADLINE_SECONDS = 10.0
PLATFORM_SEARCH_DEADLINE_SECONDS = 30.0
UNKNOWN_FETCHER = "provider_z"
HTTP_UNAVAILABLE = 503
ONE_CALL_PER_MINUTE = 1
TWO_ATTEMPTS = 2
THREE_ATTEMPTS = 3
SECOND_MS = 1000
DURATION_SECONDS = 0.25
DURATION_MS = 250

SEARCH_REQUEST = FetchRequest(reference_id=SEARCH_ID, protocol_id=PROTOCOL_ID, plate=PLATE)


def _bill_request(family: str = FAMILY_A) -> BillFetchRequest:
    """Bill request of the IPVA found by the family."""

    return BillFetchRequest(
        reference_id=REQUEST_ID,
        protocol_id=PROTOCOL_ID,
        plate=PLATE,
        family=family,
        debt=make_bill_debt(),
    )


@dataclass
class Harness:
    """Collaborators of a workflow, with the providers and the orchestrator scripted."""

    selector: ScriptedSelector
    provider_a: ScriptedProvider
    provider_b: ScriptedProvider
    bus: InMemoryMessageBus
    clock: FakeClock
    monotonic: Callable[[], float]
    rate_limiters: RateLimiterRegistry

    @property
    def registry(self) -> FetcherFamilyRegistry:
        """Registry with the two scripted families."""

        return FetcherFamilyRegistry(
            [FakeFamily(FAMILY_A, self.provider_a), FakeFamily(FAMILY_B, self.provider_b)]
        )

    def _kwargs(self, deadline_seconds: float) -> dict:
        """Constructor arguments shared by the workflows."""

        return {
            "selector": self.selector,
            "registry": self.registry,
            "rate_limiters": self.rate_limiters,
            "result_publisher": FetcherResultPublisher(self.bus),
            "clock": self.clock,
            "deadline_seconds": deadline_seconds,
            "monotonic": self.monotonic,
        }

    def search(self, deadline_seconds: float = DEADLINE_SECONDS) -> DebtSearchWorkflow:
        """Debt search workflow."""

        return DebtSearchWorkflow(**self._kwargs(deadline_seconds))

    def bill(self, deadline_seconds: float = DEADLINE_SECONDS) -> BillWorkflow:
        """Bill workflow."""

        return BillWorkflow(**self._kwargs(deadline_seconds))

    def results(self) -> list[FetcherResultData]:
        """``fetcher.results`` published so far."""

        return [
            FetcherResultData.model_validate(message.envelope.data)
            for message in self.bus.published
            if message.exchange == FETCHER_RESULTS
        ]


def _harness(
    selector: ScriptedSelector,
    provider_a: ScriptedProvider | None = None,
    provider_b: ScriptedProvider | None = None,
    *,
    bus: InMemoryMessageBus,
    clock: FakeClock,
    monotonic: FakeMonotonic,
) -> Harness:
    """Builds the harness with empty providers when none is given."""

    return Harness(
        selector=selector,
        provider_a=provider_a or ScriptedProvider(),
        provider_b=provider_b or ScriptedProvider(),
        bus=bus,
        clock=clock,
        monotonic=monotonic,
        rate_limiters=RateLimiterRegistry(monotonic=monotonic),
    )


type Build = Callable[..., Harness]


class ExpiringMonotonic:
    """Monotonic clock that reads zero at the start of the run and past the deadline after."""

    def __init__(self) -> None:
        """Creates the clock before its first reading."""

        self._reads = 0

    def __call__(self) -> float:
        """Returns zero the first time and a reading past the deadline afterwards."""

        self._reads += 1

        return 0.0 if self._reads == 1 else DEADLINE_SECONDS + 1


@pytest.fixture
def build(bus: InMemoryMessageBus, clock: FakeClock, monotonic: FakeMonotonic) -> Build:
    """Factory of harnesses over the shared in-memory bus and fake clocks."""

    def factory(
        selector: ScriptedSelector,
        provider_a: ScriptedProvider | None = None,
        provider_b: ScriptedProvider | None = None,
    ) -> Harness:
        return _harness(selector, provider_a, provider_b, bus=bus, clock=clock, monotonic=monotonic)

    return factory


class TestConstruction:
    """Arguments of the workflow."""

    @pytest.mark.parametrize("deadline_seconds", [0, -1.0])
    def test_deadline_must_be_positive(self, build, deadline_seconds: float) -> None:
        """Um prazo zerado ou negativo para a busca é recusado logo na montagem do serviço."""

        # Arrange
        harness = build(ScriptedSelector())

        # Act / Assert
        with pytest.raises(ValueError, match="deadline_seconds"):
            harness.search(deadline_seconds)

    def test_default_deadline_matches_the_search_deadline_of_the_platform(self) -> None:
        """O prazo padrão do serviço é de 30 segundos, o mesmo da busca de débitos."""

        # Arrange / Act / Assert
        assert DEFAULT_DEADLINE_SECONDS == PLATFORM_SEARCH_DEADLINE_SECONDS


class TestDebtSearch:
    """Debt search with fallback between the fetchers."""

    async def test_first_fetcher_answers_and_the_debts_are_returned(self, build) -> None:
        """O primeiro parceiro responde e as dívidas da placa são devolvidas já no formato único."""

        # Arrange
        harness = build(
            ScriptedSelector(make_selection(FAMILY_A)), ScriptedProvider(make_debts_reply())
        )

        # Act
        outcome = await harness.search().run(SEARCH_REQUEST)

        # Assert
        assert outcome.success is True
        assert outcome.payload == make_debts()
        assert (outcome.fetcher, outcome.family) == (FAMILY_A, FAMILY_A)
        assert outcome.failure_reason is None
        assert harness.provider_a.plates == [PLATE]

    async def test_instant_of_the_answer_is_the_one_of_the_successful_call(self, build) -> None:
        """O horário da resposta informado é o de quando o parceiro respondeu com sucesso."""

        # Arrange
        harness = build(
            ScriptedSelector(make_selection(FAMILY_A)), ScriptedProvider(make_debts_reply())
        )

        # Act
        outcome = await harness.search().run(SEARCH_REQUEST)

        # Assert
        assert outcome.responded_at == NOW
        assert [item.received_at for item in outcome.raw_responses] == [NOW]

    async def test_orchestrator_is_asked_for_the_debt_search_with_no_family(self, build) -> None:
        """Na busca de débitos qualquer parceiro serve, então o orquestrador é consultado sem família."""

        # Arrange
        harness = build(
            ScriptedSelector(make_selection(FAMILY_A)), ScriptedProvider(make_debts_reply())
        )

        # Act
        await harness.search().run(SEARCH_REQUEST)

        # Assert
        (request,) = harness.selector.requests
        assert request.category is FetcherCategory.DEBT_SEARCH
        assert request.family is None
        assert request.tried == []

    async def test_success_is_reported_to_the_orchestrator_with_the_time_spent(
        self, build, monotonic: FakeMonotonic
    ) -> None:
        """Cada consulta ao parceiro é informada ao orquestrador, com o tempo gasto e sem falha."""

        # Arrange
        provider = ScriptedProvider(
            make_debts_reply(), on_call=lambda: monotonic.advance(DURATION_SECONDS)
        )
        harness = build(ScriptedSelector(make_selection(FAMILY_A)), provider)

        # Act
        await harness.search().run(SEARCH_REQUEST)

        # Assert
        (result,) = harness.results()
        assert (result.fetcher, result.category, result.reference_id) == (
            FAMILY_A,
            FetcherCategory.DEBT_SEARCH,
            SEARCH_ID,
        )
        assert (result.success, result.error_type, result.attempts) == (True, None, 1)
        assert result.duration_ms == DURATION_MS
        assert harness.bus.published[0].routing_key == PROTOCOL_ID

    async def test_transient_failure_is_retried_on_the_same_fetcher(self, build) -> None:
        """Se o parceiro falha de forma passageira, a consulta é repetida nele e dá certo."""

        # Arrange
        provider = ScriptedProvider(ProviderUnavailableError("fora"), make_debts_reply())
        harness = build(ScriptedSelector(make_selection(FAMILY_A)), provider)

        # Act
        outcome = await harness.search().run(SEARCH_REQUEST)

        # Assert
        assert outcome.success is True
        assert provider.calls == TWO_ATTEMPTS
        (result,) = harness.results()
        assert (result.success, result.attempts) == (True, TWO_ATTEMPTS)

    async def test_fetcher_that_keeps_failing_gives_way_to_the_next_one(self, build) -> None:
        """Esgotadas as tentativas no primeiro parceiro, o segundo é consultado e as dívidas vêm dele."""

        # Arrange
        provider_a = ScriptedProvider(
            ProviderUnavailableError("fora"), ProviderUnavailableError("fora")
        )
        provider_b = ScriptedProvider(make_debts_reply())
        selector = ScriptedSelector(make_selection(FAMILY_A), make_selection(FAMILY_B))
        harness = build(selector, provider_a, provider_b)

        # Act
        outcome = await harness.search().run(SEARCH_REQUEST)

        # Assert
        assert (outcome.success, outcome.fetcher) == (True, FAMILY_B)
        assert provider_a.calls == TWO_ATTEMPTS
        assert provider_b.calls == 1
        assert [request.tried for request in selector.requests] == [[], [FAMILY_A]]

    async def test_each_fetcher_reports_its_own_result_to_the_orchestrator(self, build) -> None:
        """O parceiro que falhou e o que atendeu são informados separadamente ao orquestrador."""

        # Arrange
        provider_a = ScriptedProvider(
            ProviderUnavailableError("fora"), ProviderUnavailableError("fora")
        )
        provider_b = ScriptedProvider(make_debts_reply())
        selector = ScriptedSelector(make_selection(FAMILY_A), make_selection(FAMILY_B))
        harness = build(selector, provider_a, provider_b)

        # Act
        await harness.search().run(SEARCH_REQUEST)

        # Assert
        failed, succeeded = harness.results()
        assert (failed.fetcher, failed.success, failed.error_type, failed.attempts) == (
            FAMILY_A,
            False,
            FetcherErrorType.UNAVAILABLE,
            TWO_ATTEMPTS,
        )
        assert (succeeded.fetcher, succeeded.success, succeeded.error_type) == (
            FAMILY_B,
            True,
            None,
        )

    async def test_every_answer_received_is_kept_even_from_the_failed_fetcher(self, build) -> None:
        """As respostas brutas de todos os parceiros, inclusive do que falhou, ficam guardadas."""

        # Arrange
        failed_answer = make_response("erro", HTTP_UNAVAILABLE)
        provider_a = ScriptedProvider(
            ProviderUnavailableError("fora", raw_response=failed_answer),
            ProviderUnavailableError("fora", raw_response=failed_answer),
        )
        provider_b = ScriptedProvider(make_debts_reply())
        selector = ScriptedSelector(make_selection(FAMILY_A), make_selection(FAMILY_B))
        harness = build(selector, provider_a, provider_b)

        # Act
        outcome = await harness.search().run(SEARCH_REQUEST)

        # Assert
        assert [(item.fetcher, item.status_code) for item in outcome.raw_responses] == [
            (FAMILY_A, HTTP_UNAVAILABLE),
            (FAMILY_A, HTTP_UNAVAILABLE),
            (FAMILY_B, 200),
        ]

    async def test_slow_fetcher_is_reported_as_a_timeout_and_the_next_one_is_used(
        self, build
    ) -> None:
        """Um parceiro lento demais é cortado, informado como demora, e o próximo é consultado."""

        # Arrange
        provider_a = ScriptedProvider(Slow(5.0), Slow(5.0))
        provider_b = ScriptedProvider(make_debts_reply())
        selector = ScriptedSelector(
            make_selection(FAMILY_A, timeout_ms=SHORT_TIMEOUT_MS), make_selection(FAMILY_B)
        )
        harness = build(selector, provider_a, provider_b)

        # Act
        outcome = await harness.search().run(SEARCH_REQUEST)

        # Assert
        assert (outcome.success, outcome.fetcher) == (True, FAMILY_B)
        assert harness.results()[0].error_type is FetcherErrorType.TIMEOUT

    @pytest.mark.parametrize(
        ("error", "expected"),
        [
            (ProviderTimeoutError("lento"), FetcherErrorType.TIMEOUT),
            (InvalidProviderResponseError("estranho"), FetcherErrorType.INVALID_RESPONSE),
            (ConnectionError("rede"), FetcherErrorType.UNAVAILABLE),
        ],
        ids=["demora", "resposta-invalida", "falha-inesperada"],
    )
    async def test_failure_type_is_reported_to_the_orchestrator(
        self, build, error: Exception, expected: FetcherErrorType
    ) -> None:
        """O tipo de falha do parceiro (demora, resposta inválida ou indisponível) é informado."""

        # Arrange
        provider_a = ScriptedProvider(error, error)
        selector = ScriptedSelector(make_selection(FAMILY_A), None)
        harness = build(selector, provider_a)

        # Act
        await harness.search().run(SEARCH_REQUEST)

        # Assert
        assert harness.results()[0].error_type is expected

    async def test_invalid_answer_is_not_retried(self, build) -> None:
        """Uma resposta fora do formato não é repetida no mesmo parceiro: o próximo é consultado."""

        # Arrange
        provider_a = ScriptedProvider(InvalidProviderResponseError("estranho"))
        provider_b = ScriptedProvider(make_debts_reply())
        selector = ScriptedSelector(make_selection(FAMILY_A), make_selection(FAMILY_B))
        harness = build(selector, provider_a, provider_b)

        # Act
        outcome = await harness.search().run(SEARCH_REQUEST)

        # Assert
        assert (outcome.fetcher, provider_a.calls) == (FAMILY_B, 1)
        assert harness.results()[0].attempts == 1

    async def test_all_fetchers_failing_ends_the_search_as_failed(self, build) -> None:
        """Quando todos os parceiros falham e o orquestrador não tem mais nenhum, a busca falha."""

        # Arrange
        provider_a = ScriptedProvider(InvalidProviderResponseError("estranho"))
        provider_b = ScriptedProvider(InvalidProviderResponseError("estranho"))
        selector = ScriptedSelector(make_selection(FAMILY_A), make_selection(FAMILY_B), None)
        harness = build(selector, provider_a, provider_b)

        # Act
        outcome = await harness.search().run(SEARCH_REQUEST)

        # Assert
        assert outcome.success is False
        assert outcome.failure_reason is FailureReason.NO_FETCHER_AVAILABLE
        assert (outcome.payload, outcome.fetcher, outcome.family, outcome.responded_at) == (
            None,
            None,
            None,
            None,
        )
        assert len(harness.results()) == TWO_ATTEMPTS

    async def test_no_fetcher_at_all_ends_the_search_as_failed_without_calling_providers(
        self, build
    ) -> None:
        """Sem nenhum parceiro disponível desde o início, a busca falha sem consultar ninguém."""

        # Arrange
        harness = build(ScriptedSelector(None))

        # Act
        outcome = await harness.search().run(SEARCH_REQUEST)

        # Assert
        assert outcome.failure_reason is FailureReason.NO_FETCHER_AVAILABLE
        assert harness.provider_a.calls == harness.provider_b.calls == 0
        assert harness.results() == []

    async def test_orchestrator_down_ends_the_search_as_failed(self, build: Build) -> None:
        """Se o orquestrador está fora do ar, a busca termina como falha em vez de ficar parada."""

        # Arrange
        harness = build(ScriptedSelector(OrchestratorUnavailableError("fora")))

        # Act
        outcome = await harness.search().run(SEARCH_REQUEST)

        # Assert
        assert (outcome.success, outcome.failure_reason) == (
            False,
            FailureReason.ORCHESTRATOR_UNAVAILABLE,
        )

    async def test_orchestrator_failure_after_a_failed_fetcher_keeps_the_answers_received(
        self, build
    ) -> None:
        """Se o orquestrador cai depois de um parceiro falhar, as respostas já recebidas são mantidas."""

        # Arrange
        failed_answer = make_response("erro", HTTP_UNAVAILABLE)
        provider_a = ScriptedProvider(InvalidProviderResponseError("x", raw_response=failed_answer))
        selector = ScriptedSelector(make_selection(FAMILY_A), OrchestratorUnavailableError("fora"))
        harness = build(selector, provider_a)

        # Act
        outcome = await harness.search().run(SEARCH_REQUEST)

        # Assert
        assert outcome.failure_reason is FailureReason.ORCHESTRATOR_UNAVAILABLE
        assert [item.status_code for item in outcome.raw_responses] == [HTTP_UNAVAILABLE]

    async def test_deadline_passed_before_the_first_fetcher_fails_without_calling_anyone(
        self, build: Build
    ) -> None:
        """Com o prazo da busca já vencido, nenhum parceiro é consultado e a busca falha por prazo."""

        # Arrange
        harness = build(ScriptedSelector())
        harness.monotonic = ExpiringMonotonic()

        # Act
        outcome = await harness.search().run(SEARCH_REQUEST)

        # Assert
        assert outcome.failure_reason is FailureReason.DEADLINE_EXCEEDED
        assert harness.selector.requests == []

    async def test_deadline_passed_while_a_fetcher_works_stops_the_fallback(
        self, build, monotonic: FakeMonotonic
    ) -> None:
        """Se o prazo vence enquanto o primeiro parceiro trabalha, o seguinte não é consultado."""

        # Arrange
        provider_a = ScriptedProvider(
            InvalidProviderResponseError("estranho"),
            on_call=lambda: monotonic.advance(DEADLINE_SECONDS + 1),
        )
        selector = ScriptedSelector(make_selection(FAMILY_A), make_selection(FAMILY_B))
        harness = build(selector, provider_a)

        # Act
        outcome = await harness.search().run(SEARCH_REQUEST)

        # Assert
        assert outcome.failure_reason is FailureReason.DEADLINE_EXCEEDED
        assert harness.provider_b.calls == 0
        assert len(selector.requests) == 1
        assert len(harness.results()) == 1

    async def test_orchestrator_repeating_a_fetcher_ends_the_search_instead_of_looping(
        self, build
    ) -> None:
        """Se o orquestrador devolve de novo um parceiro já tentado, a busca termina em vez de repetir."""

        # Arrange
        provider_a = ScriptedProvider(InvalidProviderResponseError("estranho"))
        selector = ScriptedSelector(make_selection(FAMILY_A), make_selection(FAMILY_A))
        harness = build(selector, provider_a)

        # Act
        outcome = await harness.search().run(SEARCH_REQUEST)

        # Assert
        assert outcome.failure_reason is FailureReason.NO_FETCHER_AVAILABLE
        assert provider_a.calls == 1

    async def test_unknown_fetcher_is_skipped_without_calling_or_reporting(self, build) -> None:
        """Um parceiro que o serviço não conhece é pulado, sem consulta e sem resultado informado."""

        # Arrange
        provider_b = ScriptedProvider(make_debts_reply())
        selector = ScriptedSelector(make_selection(UNKNOWN_FETCHER), make_selection(FAMILY_B))
        harness = build(selector, provider_b=provider_b)

        # Act
        outcome = await harness.search().run(SEARCH_REQUEST)

        # Assert
        assert (outcome.success, outcome.fetcher) == (True, FAMILY_B)
        assert [result.fetcher for result in harness.results()] == [FAMILY_B]
        assert selector.requests[1].tried == [UNKNOWN_FETCHER]


class TestRateLimit:
    """Quota of the pod (TC-32)."""

    async def test_exhausted_quota_skips_the_fetcher_without_calling_or_reporting(
        self, build
    ) -> None:
        """Sem cota no parceiro, ele é pulado: não é consultado nem contado como falha dele."""

        # Arrange
        provider_a = ScriptedProvider(make_debts_reply())
        provider_b = ScriptedProvider(make_debts_reply())
        selector = ScriptedSelector(
            make_selection(FAMILY_A, rate_limit_per_minute=ONE_CALL_PER_MINUTE),
            make_selection(FAMILY_A, rate_limit_per_minute=ONE_CALL_PER_MINUTE),
            make_selection(FAMILY_B),
        )
        harness = build(selector, provider_a, provider_b)
        first = await harness.search().run(SEARCH_REQUEST)

        # Act
        second = await harness.search().run(SEARCH_REQUEST)

        # Assert
        assert (first.fetcher, second.fetcher) == (FAMILY_A, FAMILY_B)
        assert provider_a.calls == 1
        assert [result.fetcher for result in harness.results()] == [FAMILY_A, FAMILY_B]

    async def test_quota_ending_on_a_retry_reports_the_failure_that_came_before(
        self, build
    ) -> None:
        """Se a cota acaba na repetição, vale a falha anterior do parceiro, informada com 1 tentativa."""

        # Arrange
        provider_a = ScriptedProvider(ProviderUnavailableError("fora"))
        provider_b = ScriptedProvider(make_debts_reply())
        selector = ScriptedSelector(
            make_selection(FAMILY_A, rate_limit_per_minute=ONE_CALL_PER_MINUTE),
            make_selection(FAMILY_B),
        )
        harness = build(selector, provider_a, provider_b)

        # Act
        outcome = await harness.search().run(SEARCH_REQUEST)

        # Assert
        assert (outcome.success, outcome.fetcher) == (True, FAMILY_B)
        failed = harness.results()[0]
        assert (failed.fetcher, failed.error_type, failed.attempts) == (
            FAMILY_A,
            FetcherErrorType.UNAVAILABLE,
            1,
        )

    async def test_quota_is_shared_between_search_and_bill_of_the_same_fetcher(self, build) -> None:
        """A cota de um parceiro vale para a busca e para o boleto juntos."""

        # Arrange
        provider_a = ScriptedProvider(make_debts_reply(), make_bill_reply())
        selector = ScriptedSelector(
            make_selection(FAMILY_A, rate_limit_per_minute=ONE_CALL_PER_MINUTE),
            make_selection(FAMILY_A, rate_limit_per_minute=ONE_CALL_PER_MINUTE),
            None,
        )
        harness = build(selector, provider_a)
        await harness.search().run(SEARCH_REQUEST)

        # Act
        outcome = await harness.bill().run(_bill_request())

        # Assert
        assert outcome.failure_reason is FailureReason.NO_FETCHER_AVAILABLE
        assert provider_a.calls == 1


class TestBill:
    """Bill issuing with the family of the debt search."""

    async def test_orchestrator_is_asked_for_the_bills_of_the_same_family(self, build) -> None:
        """O boleto é pedido ao mesmo parceiro que encontrou a dívida, e o orquestrador é avisado disso."""

        # Arrange
        provider_b = ScriptedProvider(make_bill_reply())
        selector = ScriptedSelector(make_selection(FAMILY_B))
        harness = build(selector, provider_b=provider_b)

        # Act
        await harness.bill().run(_bill_request(FAMILY_B))

        # Assert
        (request,) = selector.requests
        assert request.category is FetcherCategory.BILLS
        assert request.family == FAMILY_B

    async def test_bill_is_issued_for_the_plate_and_the_debt_with_a_hot_query(self, build) -> None:
        """O boleto é pedido ao parceiro com a placa e a dívida escolhida, e volta com o código de barras."""

        # Arrange
        provider_a = ScriptedProvider(make_bill_reply())
        harness = build(ScriptedSelector(make_selection(FAMILY_A)), provider_a)

        # Act
        outcome = await harness.bill().run(_bill_request())

        # Assert
        assert outcome.success is True
        assert outcome.payload is not None
        assert outcome.payload.status is BillStatus.ISSUED
        assert (provider_a.plates, provider_a.debts) == ([PLATE], [make_bill_debt()])

    async def test_bill_result_is_reported_in_the_bills_category(self, build) -> None:
        """O resultado do boleto é informado ao orquestrador na categoria de boletos."""

        # Arrange
        harness = build(
            ScriptedSelector(make_selection(FAMILY_A)), ScriptedProvider(make_bill_reply())
        )

        # Act
        await harness.bill().run(_bill_request())

        # Assert
        (result,) = harness.results()
        assert (result.category, result.reference_id, result.success) == (
            FetcherCategory.BILLS,
            REQUEST_ID,
            True,
        )

    @pytest.mark.parametrize("status", [BillStatus.AMOUNT_CHANGED, BillStatus.ALREADY_PAID])
    async def test_changed_or_paid_debt_is_a_success_and_not_a_fetcher_failure(
        self, build, status: BillStatus
    ) -> None:
        """Débito com valor alterado ou já pago é uma resposta válida: nada de tentar outro parceiro."""

        # Arrange
        provider_a = ScriptedProvider(make_bill_reply(status))
        harness = build(ScriptedSelector(make_selection(FAMILY_A)), provider_a)

        # Act
        outcome = await harness.bill().run(_bill_request())

        # Assert
        assert outcome.success is True
        assert outcome.payload is not None
        assert outcome.payload.status is status
        assert harness.results()[0].success is True

    async def test_bill_failing_on_the_family_ends_as_failed_when_there_is_no_other(
        self, build
    ) -> None:
        """Se o parceiro do boleto falha e não há outro da mesma família, o pedido termina como falha."""

        # Arrange
        provider_a = ScriptedProvider(InvalidProviderResponseError("estranho"))
        harness = build(ScriptedSelector(make_selection(FAMILY_A), None), provider_a)

        # Act
        outcome = await harness.bill().run(_bill_request())

        # Assert
        assert (outcome.success, outcome.failure_reason) == (
            False,
            FailureReason.NO_FETCHER_AVAILABLE,
        )
