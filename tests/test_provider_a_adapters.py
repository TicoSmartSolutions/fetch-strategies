"""Tests of ``providers.provider_a.adapters`` (TC-28, TC-30, TC-32)."""

import json
from decimal import Decimal

import httpx
import pytest
from vehicle_debts_common.contracts.enums import BillStatus

from core.contracts.errors import (
    InvalidProviderResponseError,
    ProviderTimeoutError,
    ProviderUnavailableError,
)
from providers.provider_a.adapters import (
    BILLS_PATH,
    DEBTS_PATH_TEMPLATE,
    ProviderABillIssuer,
    ProviderADebtQuery,
)
from providers.transport import ProviderTransport
from tests.conftest import ClientFactory
from tests.support import (
    BARCODE,
    CHANGED_AMOUNT,
    IPVA_AMOUNT,
    JSON_CONTENT_TYPE,
    PLATE,
    HttpScript,
    json_response,
    make_bill_debt,
    make_debts,
    provider_a_bill_body,
    provider_a_debts_body,
)


def _transport(factory: ClientFactory, script: HttpScript) -> ProviderTransport:
    """Builds the transport over the scripted HTTP answers."""

    return ProviderTransport(factory(script))


class TestDebtQuery:
    """Adapter of the debt query."""

    async def test_debts_of_the_plate_are_returned_in_the_single_format(
        self, http_client_factory: ClientFactory
    ) -> None:
        """A consulta ao Provedor A devolve as dívidas da placa no formato único, com a resposta bruta."""

        # Arrange
        body = provider_a_debts_body()
        script = HttpScript(json_response(body))
        query = ProviderADebtQuery(_transport(http_client_factory, script))

        # Act
        reply = await query.query(PLATE)

        # Assert
        assert reply.payload == make_debts()
        assert (reply.raw.status_code, reply.raw.content_type, reply.raw.body) == (
            200,
            JSON_CONTENT_TYPE,
            body,
        )
        (request,) = script.requests
        assert (request.method, request.url.path) == (
            "GET",
            DEBTS_PATH_TEMPLATE.format(plate=PLATE),
        )

    async def test_plate_cannot_change_the_path_called_on_the_provider(
        self, http_client_factory: ClientFactory
    ) -> None:
        """Uma placa com barras não consegue levar a chamada para outro endereço do parceiro."""

        # Arrange
        script = HttpScript(json_response(provider_a_debts_body(plate="A/../B")))
        query = ProviderADebtQuery(_transport(http_client_factory, script))

        # Act
        await query.query("A/../B")

        # Assert
        assert script.requests[0].url.raw_path == b"/provider-a/debts/A%2F..%2FB"

    async def test_every_query_goes_to_the_provider_without_cache(
        self, http_client_factory: ClientFactory
    ) -> None:
        """Cada consulta é feita de novo no parceiro; nada é reaproveitado de uma consulta anterior."""

        # Arrange
        script = HttpScript(json_response(provider_a_debts_body()))
        query = ProviderADebtQuery(_transport(http_client_factory, script))

        # Act
        await query.query(PLATE)
        await query.query(PLATE)

        # Assert
        assert len(script.requests) == 2

    async def test_answer_in_the_wrong_format_is_an_invalid_response_with_the_raw_answer(
        self, http_client_factory: ClientFactory
    ) -> None:
        """Quando o parceiro responde algo fora do formato, a falha guarda a resposta recebida."""

        # Arrange
        script = HttpScript(json_response("<xml>não é json</xml>"))
        query = ProviderADebtQuery(_transport(http_client_factory, script))

        # Act
        with pytest.raises(InvalidProviderResponseError) as raised:
            await query.query(PLATE)

        # Assert
        assert raised.value.raw_response is not None
        assert raised.value.raw_response.body == "<xml>não é json</xml>"

    @pytest.mark.parametrize(
        ("step", "expected"),
        [
            (json_response("erro", 503), ProviderUnavailableError),
            (httpx.ReadTimeout("lento"), ProviderTimeoutError),
            (httpx.ConnectError("fora"), ProviderUnavailableError),
        ],
        ids=["erro-503", "demora", "sem-conexao"],
    )
    async def test_provider_failure_is_reported_as_a_fetcher_error(
        self,
        http_client_factory: ClientFactory,
        step: httpx.Response | Exception,
        expected: type[Exception],
    ) -> None:
        """Parceiro fora do ar ou lento resulta numa falha que o serviço sabe tentar de novo."""

        # Arrange
        query = ProviderADebtQuery(_transport(http_client_factory, HttpScript(step)))

        # Act / Assert
        with pytest.raises(expected):
            await query.query(PLATE)


class TestBillIssuer:
    """Adapter of the bill issuer."""

    async def test_request_is_posted_as_json_and_the_issued_bill_is_returned(
        self, http_client_factory: ClientFactory
    ) -> None:
        """O pedido de boleto vai em JSON ao Provedor A e o boleto emitido volta com o código de barras."""

        # Arrange
        script = HttpScript(json_response(provider_a_bill_body()))
        issuer = ProviderABillIssuer(_transport(http_client_factory, script))
        debt = make_bill_debt()

        # Act
        reply = await issuer.issue(PLATE, debt)

        # Assert
        assert (reply.payload.status, reply.payload.barcode, reply.payload.amount) == (
            BillStatus.ISSUED,
            BARCODE,
            IPVA_AMOUNT,
        )
        (request,) = script.requests
        assert (request.method, request.url.path) == ("POST", BILLS_PATH)
        assert request.headers["content-type"] == JSON_CONTENT_TYPE
        assert json.loads(request.content) == {"plate": PLATE, "debt": debt.to_data()}

    @pytest.mark.parametrize(
        ("body", "status", "amount"),
        [
            (
                provider_a_bill_body(BillStatus.AMOUNT_CHANGED, barcode=None, amount="1650.00"),
                BillStatus.AMOUNT_CHANGED,
                CHANGED_AMOUNT,
            ),
            (
                provider_a_bill_body(BillStatus.ALREADY_PAID, barcode=None, amount=None),
                BillStatus.ALREADY_PAID,
                None,
            ),
        ],
        ids=["valor-mudou", "ja-pago"],
    )
    async def test_changed_or_paid_debt_is_a_valid_reply_and_not_an_error(
        self,
        http_client_factory: ClientFactory,
        body: str,
        status: BillStatus,
        amount: Decimal | None,
    ) -> None:
        """Débito com valor alterado ou já pago é uma resposta válida do parceiro, informada ao pedido."""

        # Arrange
        script = HttpScript(json_response(body))
        issuer = ProviderABillIssuer(_transport(http_client_factory, script))

        # Act
        reply = await issuer.issue(PLATE, make_bill_debt())

        # Assert
        assert (reply.payload.status, reply.payload.amount) == (status, amount)
        assert reply.payload.barcode is None

    async def test_every_bill_request_does_a_hot_query_on_the_provider(
        self, http_client_factory: ClientFactory
    ) -> None:
        """Cada pedido de boleto é feito de novo no parceiro, sem reaproveitar resposta anterior."""

        # Arrange
        script = HttpScript(json_response(provider_a_bill_body()))
        issuer = ProviderABillIssuer(_transport(http_client_factory, script))

        # Act
        await issuer.issue(PLATE, make_bill_debt())
        await issuer.issue(PLATE, make_bill_debt())

        # Assert
        assert len(script.requests) == 2

    async def test_inconsistent_bill_is_an_invalid_response_with_the_raw_answer(
        self, http_client_factory: ClientFactory
    ) -> None:
        """Boleto emitido sem código de barras é resposta inválida e a resposta bruta é guardada."""

        # Arrange
        body = provider_a_bill_body(BillStatus.ISSUED, barcode=None)
        issuer = ProviderABillIssuer(
            _transport(http_client_factory, HttpScript(json_response(body)))
        )

        # Act
        with pytest.raises(InvalidProviderResponseError) as raised:
            await issuer.issue(PLATE, make_bill_debt())

        # Assert
        assert raised.value.raw_response is not None
        assert raised.value.raw_response.body == body

    async def test_provider_down_is_reported_as_a_fetcher_error(
        self, http_client_factory: ClientFactory
    ) -> None:
        """Quando o parceiro está fora do ar na emissão do boleto, a falha é passageira."""

        # Arrange
        issuer = ProviderABillIssuer(
            _transport(http_client_factory, HttpScript(json_response("erro", 502)))
        )

        # Act / Assert
        with pytest.raises(ProviderUnavailableError):
            await issuer.issue(PLATE, make_bill_debt())
