"""Tests of ``providers.transport``."""

import httpx
import pytest

from core.contracts.errors import (
    InvalidProviderResponseError,
    ProviderTimeoutError,
    ProviderUnavailableError,
)
from providers.transport import ProviderTransport, path_segment
from tests.conftest import ClientFactory
from tests.support import (
    JSON_CONTENT_TYPE,
    XML_CONTENT_TYPE,
    HttpScript,
    json_response,
    xml_response,
)

DEBTS_PATH = "/provider-a/debts/ABC1D23"
BILLS_PATH = "/provider-a/bills"


def _transport(factory: ClientFactory, script: HttpScript) -> ProviderTransport:
    """Builds the transport over the scripted HTTP answers."""

    return ProviderTransport(factory(script))


class TestPathSegment:
    """Value used inside the URL path."""

    @pytest.mark.parametrize(
        ("value", "expected"),
        [("ABC1D23", "ABC1D23"), ("../admin", "..%2Fadmin"), ("a b?c#d", "a%20b%3Fc%23d")],
    )
    def test_special_characters_cannot_escape_the_path_segment(
        self, value: str, expected: str
    ) -> None:
        """Barras, espaços e símbolos na placa não conseguem mudar o caminho chamado no parceiro."""

        # Arrange / Act
        segment = path_segment(value)

        # Assert
        assert segment == expected


class TestSuccess:
    """Answers with a 2xx status."""

    async def test_get_returns_the_raw_answer(self, http_client_factory: ClientFactory) -> None:
        """Uma consulta bem-sucedida devolve o código, o formato e o texto recebidos do parceiro."""

        # Arrange
        script = HttpScript(json_response('{"ok": true}'))
        transport = _transport(http_client_factory, script)

        # Act
        raw = await transport.get(DEBTS_PATH)

        # Assert
        assert (raw.status_code, raw.content_type, raw.body) == (
            200,
            JSON_CONTENT_TYPE,
            '{"ok": true}',
        )
        (request,) = script.requests
        assert (request.method, request.url.path) == ("GET", DEBTS_PATH)

    async def test_post_sends_the_text_body_with_its_content_type(
        self, http_client_factory: ClientFactory
    ) -> None:
        """Um pedido de boleto envia o texto no formato do parceiro e informa o tipo do conteúdo."""

        # Arrange
        script = HttpScript(xml_response("<response/>"))
        transport = _transport(http_client_factory, script)

        # Act
        raw = await transport.post(
            BILLS_PATH, body="<request>ç</request>", content_type=XML_CONTENT_TYPE
        )

        # Assert
        (request,) = script.requests
        assert request.method == "POST"
        assert request.headers["content-type"] == XML_CONTENT_TYPE
        assert request.content == "<request>ç</request>".encode()
        assert raw.content_type == XML_CONTENT_TYPE

    @pytest.mark.parametrize("status_code", [200, 201, 299])
    async def test_every_2xx_status_is_a_success(
        self, http_client_factory: ClientFactory, status_code: int
    ) -> None:
        """Qualquer código de sucesso (2xx) é aceito como resposta do parceiro."""

        # Arrange
        transport = _transport(http_client_factory, HttpScript(json_response("{}", status_code)))

        # Act
        raw = await transport.get(DEBTS_PATH)

        # Assert
        assert raw.status_code == status_code

    async def test_answer_without_content_type_has_an_empty_one(
        self, http_client_factory: ClientFactory
    ) -> None:
        """Quando o parceiro não informa o tipo do conteúdo, ele fica vazio."""

        # Arrange
        script = HttpScript(httpx.Response(200, content=b"ok"))
        transport = _transport(http_client_factory, script)

        # Act
        raw = await transport.get(DEBTS_PATH)

        # Assert
        assert (raw.content_type, raw.body) == ("", "ok")


class TestFailure:
    """Answers and errors that become a fetcher error."""

    @pytest.mark.parametrize("status_code", [500, 502, 503, 599, 408, 429])
    async def test_transient_status_is_a_provider_unavailable_error_with_the_answer(
        self, http_client_factory: ClientFactory, status_code: int
    ) -> None:
        """Erro do servidor, tempo esgotado ou excesso de pedidos é falha passageira e guarda a resposta."""

        # Arrange
        script = HttpScript(json_response("indisponivel", status_code))
        transport = _transport(http_client_factory, script)

        # Act
        with pytest.raises(ProviderUnavailableError) as raised:
            await transport.get(DEBTS_PATH)

        # Assert
        assert raised.value.raw_response is not None
        assert (raised.value.raw_response.status_code, raised.value.raw_response.body) == (
            status_code,
            "indisponivel",
        )
        assert "indisponivel" not in str(raised.value)

    @pytest.mark.parametrize("status_code", [301, 400, 404, 422])
    async def test_other_status_is_an_invalid_response_with_the_answer(
        self, http_client_factory: ClientFactory, status_code: int
    ) -> None:
        """Qualquer outro código fora de 2xx é resposta inválida e não vale repetir."""

        # Arrange
        transport = _transport(http_client_factory, HttpScript(json_response("nao", status_code)))

        # Act
        with pytest.raises(InvalidProviderResponseError) as raised:
            await transport.get(DEBTS_PATH)

        # Assert
        assert raised.value.raw_response is not None
        assert raised.value.raw_response.status_code == status_code

    async def test_timeout_is_a_provider_timeout_error(
        self, http_client_factory: ClientFactory
    ) -> None:
        """Quando o parceiro demora a responder, a falha é de tempo esgotado."""

        # Arrange
        transport = _transport(http_client_factory, HttpScript(httpx.ReadTimeout("lento")))

        # Act / Assert
        with pytest.raises(ProviderTimeoutError) as raised:
            await transport.get(DEBTS_PATH)

        assert raised.value.raw_response is None

    async def test_network_failure_is_a_provider_unavailable_error(
        self, http_client_factory: ClientFactory
    ) -> None:
        """Quando não é possível conectar no parceiro, ele é considerado indisponível."""

        # Arrange
        transport = _transport(http_client_factory, HttpScript(httpx.ConnectError("sem rede")))

        # Act / Assert
        with pytest.raises(ProviderUnavailableError):
            await transport.post(BILLS_PATH, body="{}", content_type=JSON_CONTENT_TYPE)

    async def test_undecodable_body_is_an_invalid_response(
        self, http_client_factory: ClientFactory
    ) -> None:
        """Quando o conteúdo do parceiro não pode ser decodificado, a resposta é inválida."""

        # Arrange
        transport = _transport(http_client_factory, HttpScript(httpx.DecodingError("gzip")))

        # Act / Assert
        with pytest.raises(InvalidProviderResponseError, match="decoded"):
            await transport.get(DEBTS_PATH)
