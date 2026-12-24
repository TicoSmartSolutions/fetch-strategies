"""Tests of ``providers.provider_b.adapters`` (TC-28, TC-29, TC-30, TC-32)."""

from decimal import Decimal
from xml.etree import ElementTree

import httpx
import pytest
from vehicle_debts_common.contracts.enums import BillStatus

from core.contracts.errors import (
    InvalidProviderResponseError,
    ProviderTimeoutError,
    ProviderUnavailableError,
)
from providers.provider_b.adapters import (
    BILLS_PATH,
    DEBTS_PATH_TEMPLATE,
    ProviderBBillIssuer,
    ProviderBDebtQuery,
)
from providers.transport import ProviderTransport
from tests.conftest import ClientFactory
from tests.support import (
    BARCODE,
    CHANGED_AMOUNT,
    IPVA_AMOUNT,
    PLATE,
    XML_CONTENT_TYPE,
    HttpScript,
    make_bill_debt,
    make_debts,
    provider_b_bill_body,
    provider_b_debts_body,
    xml_response,
)

XXE_BODY = (
    '<?xml version="1.0"?>'
    '<!DOCTYPE response [<!ENTITY secret SYSTEM "file:///etc/passwd">]>'
    "<response><plate>&secret;</plate><debts/></response>"
)


def _transport(factory: ClientFactory, script: HttpScript) -> ProviderTransport:
    """Builds the transport over the scripted HTTP answers."""

    return ProviderTransport(factory(script))


class TestDebtQuery:
    """Adapter of the debt query."""

    async def test_debts_of_the_plate_are_returned_in_the_single_format(
        self, http_client_factory: ClientFactory
    ) -> None:
        """A consulta ao Provedor B devolve as dívidas da placa no mesmo formato do Provedor A."""

        # Arrange
        body = provider_b_debts_body()
        script = HttpScript(xml_response(body))
        query = ProviderBDebtQuery(_transport(http_client_factory, script))

        # Act
        reply = await query.query(PLATE)

        # Assert
        assert reply.payload == make_debts()
        assert (reply.raw.status_code, reply.raw.content_type, reply.raw.body) == (
            200,
            XML_CONTENT_TYPE,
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
        script = HttpScript(xml_response(provider_b_debts_body(plate="A/../B")))
        query = ProviderBDebtQuery(_transport(http_client_factory, script))

        # Act
        await query.query("A/../B")

        # Assert
        assert script.requests[0].url.raw_path == b"/provider-b/debts/A%2F..%2FB"

    async def test_every_query_goes_to_the_provider_without_cache(
        self, http_client_factory: ClientFactory
    ) -> None:
        """Cada consulta é feita de novo no parceiro; nada é reaproveitado de uma consulta anterior."""

        # Arrange
        script = HttpScript(xml_response(provider_b_debts_body()))
        query = ProviderBDebtQuery(_transport(http_client_factory, script))

        # Act
        await query.query(PLATE)
        await query.query(PLATE)

        # Assert
        assert len(script.requests) == 2

    async def test_malicious_xml_is_refused_and_the_raw_answer_is_kept(
        self, http_client_factory: ClientFactory
    ) -> None:
        """Uma resposta com XML malicioso é recusada, sem ler arquivos do servidor, e fica guardada."""

        # Arrange
        script = HttpScript(xml_response(XXE_BODY))
        query = ProviderBDebtQuery(_transport(http_client_factory, script))

        # Act
        with pytest.raises(InvalidProviderResponseError) as raised:
            await query.query(PLATE)

        # Assert
        assert raised.value.raw_response is not None
        assert raised.value.raw_response.body == XXE_BODY

    @pytest.mark.parametrize(
        ("step", "expected"),
        [
            (xml_response("erro", 503), ProviderUnavailableError),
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
        query = ProviderBDebtQuery(_transport(http_client_factory, HttpScript(step)))

        # Act / Assert
        with pytest.raises(expected):
            await query.query(PLATE)


class TestBillIssuer:
    """Adapter of the bill issuer."""

    async def test_request_is_posted_as_xml_and_the_issued_bill_is_returned(
        self, http_client_factory: ClientFactory
    ) -> None:
        """O pedido de boleto vai em XML ao Provedor B e o boleto emitido volta com o código de barras."""

        # Arrange
        script = HttpScript(xml_response(provider_b_bill_body()))
        issuer = ProviderBBillIssuer(_transport(http_client_factory, script))

        # Act
        reply = await issuer.issue(PLATE, make_bill_debt())

        # Assert
        assert (reply.payload.status, reply.payload.barcode, reply.payload.amount) == (
            BillStatus.ISSUED,
            BARCODE,
            IPVA_AMOUNT,
        )
        (request,) = script.requests
        assert (request.method, request.url.path) == ("POST", BILLS_PATH)
        assert request.headers["content-type"] == XML_CONTENT_TYPE
        sent = ElementTree.fromstring(request.content)  # Our own XML, built by the adapter.
        assert sent.findtext("plate") == PLATE
        assert sent.findtext("debt/value") == "1500.00"

    @pytest.mark.parametrize(
        ("body", "status", "amount"),
        [
            (
                provider_b_bill_body(BillStatus.AMOUNT_CHANGED, barcode=None, amount="1650.00"),
                BillStatus.AMOUNT_CHANGED,
                CHANGED_AMOUNT,
            ),
            (
                provider_b_bill_body(BillStatus.ALREADY_PAID, barcode=None, amount=None),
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
        issuer = ProviderBBillIssuer(
            _transport(http_client_factory, HttpScript(xml_response(body)))
        )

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
        script = HttpScript(xml_response(provider_b_bill_body()))
        issuer = ProviderBBillIssuer(_transport(http_client_factory, script))

        # Act
        await issuer.issue(PLATE, make_bill_debt())
        await issuer.issue(PLATE, make_bill_debt())

        # Assert
        assert len(script.requests) == 2

    async def test_malicious_xml_is_refused_and_the_raw_answer_is_kept(
        self, http_client_factory: ClientFactory
    ) -> None:
        """Uma resposta de boleto com XML malicioso é recusada e a resposta bruta é guardada."""

        # Arrange
        issuer = ProviderBBillIssuer(
            _transport(http_client_factory, HttpScript(xml_response(XXE_BODY)))
        )

        # Act
        with pytest.raises(InvalidProviderResponseError) as raised:
            await issuer.issue(PLATE, make_bill_debt())

        # Assert
        assert raised.value.raw_response is not None
        assert raised.value.raw_response.body == XXE_BODY

    async def test_provider_down_is_reported_as_a_fetcher_error(
        self, http_client_factory: ClientFactory
    ) -> None:
        """Quando o parceiro está fora do ar na emissão do boleto, a falha é passageira."""

        # Arrange
        issuer = ProviderBBillIssuer(
            _transport(http_client_factory, HttpScript(xml_response("erro", 502)))
        )

        # Act / Assert
        with pytest.raises(ProviderUnavailableError):
            await issuer.issue(PLATE, make_bill_debt())
