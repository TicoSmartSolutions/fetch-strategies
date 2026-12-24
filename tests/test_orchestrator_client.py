"""Tests of ``core.workflow.orchestrator_client``."""

import asyncio
import json

import httpx
import pytest
from vehicle_debts_common.contracts.enums import FetcherCategory
from vehicle_debts_common.contracts.fetchers import FetcherSelectionRequest
from vehicle_debts_common.resilience import RetryPolicy

from core.contracts.errors import OrchestratorUnavailableError
from core.workflow.orchestrator_client import SELECTION_PATH, OrchestratorClient
from tests.conftest import ClientFactory
from tests.support import (
    FAMILY_A,
    ORCHESTRATOR_URL,
    HttpScript,
    json_response,
)

NO_WAIT_RETRY = RetryPolicy(
    max_attempts=2, base_delay_seconds=0, max_delay_seconds=0, jitter_seconds=0
)
SHORT_TIMEOUT_SECONDS = 0.02
LONG_SLEEP_SECONDS = 5.0
HTTP_OK = 200
HTTP_NO_CONTENT = 204
HTTP_NOT_FOUND = 404
HTTP_SERVER_ERROR = 500
SELECTION_BODY = json.dumps(
    {
        "fetcher": FAMILY_A,
        "family": FAMILY_A,
        "timeout_ms": 3000,
        "rate_limit_per_minute": 120,
        "retry": {
            "max_attempts": 2,
            "backoff_base_ms": 200,
            "backoff_max_ms": 1000,
            "jitter_ms": 100,
        },
    }
)


@pytest.fixture
def selection_request() -> FetcherSelectionRequest:
    """Request of a debt search that already tried the fetcher B."""

    return FetcherSelectionRequest(category=FetcherCategory.DEBT_SEARCH, tried=["provider_b"])


def _client(factory: ClientFactory, script: HttpScript) -> OrchestratorClient:
    """Builds the orchestrator client over the scripted HTTP answers."""

    http = factory(script, ORCHESTRATOR_URL)

    return OrchestratorClient(http, retry_policy=NO_WAIT_RETRY)


async def test_selection_is_returned_with_the_policy_of_the_fetcher(
    http_client_factory: ClientFactory, selection_request: FetcherSelectionRequest
) -> None:
    """O orquestrador escolhe um parceiro e o serviço recebe o tempo limite, a cota e as tentativas."""

    # Arrange
    script = HttpScript(json_response(SELECTION_BODY))
    client = _client(http_client_factory, script)

    # Act
    selection = await client.select(selection_request)

    # Assert
    assert selection is not None
    assert (selection.fetcher, selection.timeout_ms, selection.rate_limit_per_minute) == (
        FAMILY_A,
        3000,
        120,
    )
    assert selection.retry.max_attempts == 2


async def test_request_carries_the_category_family_and_fetchers_already_tried(
    http_client_factory: ClientFactory,
) -> None:
    """O pedido ao orquestrador informa a categoria, a família do boleto e os parceiros já tentados."""

    # Arrange
    script = HttpScript(json_response(SELECTION_BODY))
    client = _client(http_client_factory, script)
    request = FetcherSelectionRequest(
        category=FetcherCategory.BILLS, family=FAMILY_A, tried=["provider_b"]
    )

    # Act
    await client.select(request)

    # Assert
    (sent,) = script.requests
    assert (sent.method, sent.url.path) == ("POST", SELECTION_PATH)
    assert json.loads(sent.content) == {
        "category": "bills",
        "family": FAMILY_A,
        "tried": ["provider_b"],
    }


async def test_no_content_means_there_is_no_fetcher_left(
    http_client_factory: ClientFactory, selection_request: FetcherSelectionRequest
) -> None:
    """Quando o orquestrador não tem mais nenhum parceiro, o serviço fica sem opção."""

    # Arrange
    client = _client(http_client_factory, HttpScript(httpx.Response(HTTP_NO_CONTENT)))

    # Act
    selection = await client.select(selection_request)

    # Assert
    assert selection is None


async def test_server_error_is_retried_once_and_the_selection_is_used(
    http_client_factory: ClientFactory, selection_request: FetcherSelectionRequest
) -> None:
    """Quando o orquestrador falha uma vez e depois responde, a escolha é aproveitada."""

    # Arrange
    script = HttpScript(httpx.Response(HTTP_SERVER_ERROR), json_response(SELECTION_BODY))
    client = _client(http_client_factory, script)

    # Act
    selection = await client.select(selection_request)

    # Assert
    assert selection is not None
    assert len(script.requests) == 2


async def test_orchestrator_that_keeps_failing_is_reported_as_unavailable(
    http_client_factory: ClientFactory, selection_request: FetcherSelectionRequest
) -> None:
    """Quando o orquestrador continua com erro depois das tentativas, ele é dado como fora do ar."""

    # Arrange
    script = HttpScript(httpx.Response(HTTP_SERVER_ERROR))
    client = _client(http_client_factory, script)

    # Act / Assert
    with pytest.raises(OrchestratorUnavailableError):
        await client.select(selection_request)

    assert len(script.requests) == 2


async def test_client_error_is_not_retried(
    http_client_factory: ClientFactory, selection_request: FetcherSelectionRequest
) -> None:
    """Quando o orquestrador recusa o pedido, não adianta repetir: ele é dado como fora do ar."""

    # Arrange
    script = HttpScript(httpx.Response(HTTP_NOT_FOUND))
    client = _client(http_client_factory, script)

    # Act / Assert
    with pytest.raises(OrchestratorUnavailableError):
        await client.select(selection_request)

    assert len(script.requests) == 1


async def test_network_failure_is_reported_as_unavailable(
    http_client_factory: ClientFactory, selection_request: FetcherSelectionRequest
) -> None:
    """Quando não é possível nem conectar no orquestrador, o serviço o considera fora do ar."""

    # Arrange
    script = HttpScript(httpx.ConnectError("sem rede"))
    client = _client(http_client_factory, script)

    # Act / Assert
    with pytest.raises(OrchestratorUnavailableError):
        await client.select(selection_request)

    assert len(script.requests) == 2


async def test_slow_orchestrator_is_cut_by_the_timeout(
    http_client_factory: ClientFactory, selection_request: FetcherSelectionRequest
) -> None:
    """Quando o orquestrador demora demais, a espera é cortada e ele é dado como fora do ar."""

    # Arrange
    async def slow(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(LONG_SLEEP_SECONDS)
        return json_response(SELECTION_BODY)

    http = http_client_factory(slow, ORCHESTRATOR_URL)
    client = OrchestratorClient(
        http, timeout_seconds=SHORT_TIMEOUT_SECONDS, retry_policy=NO_WAIT_RETRY
    )

    # Act / Assert
    with pytest.raises(OrchestratorUnavailableError):
        await client.select(selection_request)


@pytest.mark.parametrize("body", ["{}", "isto não é json", '{"fetcher": "provider_a"}'])
async def test_invalid_body_is_reported_as_unavailable(
    http_client_factory: ClientFactory, selection_request: FetcherSelectionRequest, body: str
) -> None:
    """Quando o orquestrador responde algo fora do combinado, ele é dado como fora do ar."""

    # Arrange
    client = _client(http_client_factory, HttpScript(json_response(body)))

    # Act / Assert
    with pytest.raises(OrchestratorUnavailableError, match="invalid body"):
        await client.select(selection_request)
