"""Tests of ``core.resilience.classification``."""

import httpx
import pytest
from vehicle_debts_common.contracts.enums import FetcherErrorType
from vehicle_debts_common.resilience import CallTimeoutError

from core.contracts.errors import (
    InvalidProviderResponseError,
    ProviderTimeoutError,
    ProviderUnavailableError,
)
from core.resilience.classification import (
    classify_error,
    is_retryable_fetch_error,
    raw_response_of,
)
from tests.support import make_response

TIMEOUT_SECONDS = 1.0
HTTP_UNAVAILABLE = 503
HTTP_NOT_FOUND = 404


def _status_error(status_code: int) -> httpx.HTTPStatusError:
    """Builds the ``httpx`` error of an answer with the given status."""

    request = httpx.Request("GET", "http://providers.test/x")

    return httpx.HTTPStatusError(
        "erro", request=request, response=httpx.Response(status_code, request=request)
    )


class TestClassifyError:
    """Failure type reported to the circuit breaker."""

    @pytest.mark.parametrize(
        ("error", "expected"),
        [
            (ProviderTimeoutError("x"), FetcherErrorType.TIMEOUT),
            (ProviderUnavailableError("x"), FetcherErrorType.UNAVAILABLE),
            (InvalidProviderResponseError("x"), FetcherErrorType.INVALID_RESPONSE),
        ],
    )
    def test_fetcher_error_reports_its_own_type(
        self, error: Exception, expected: FetcherErrorType
    ) -> None:
        """Uma falha do parceiro já conhecida é registrada com o seu próprio tipo."""

        # Arrange / Act
        error_type = classify_error(error)

        # Assert
        assert error_type is expected

    @pytest.mark.parametrize(
        "error", [CallTimeoutError(TIMEOUT_SECONDS), httpx.ReadTimeout("lento")]
    )
    def test_any_timeout_is_reported_as_timeout(self, error: BaseException) -> None:
        """Qualquer estouro de tempo é registrado como demora do parceiro."""

        # Arrange / Act
        error_type = classify_error(error)

        # Assert
        assert error_type is FetcherErrorType.TIMEOUT

    @pytest.mark.parametrize("error", [httpx.ConnectError("fora"), RuntimeError("inesperado")])
    def test_other_errors_are_reported_as_unavailable(self, error: BaseException) -> None:
        """Falha de rede ou erro inesperado é registrado como parceiro indisponível."""

        # Arrange / Act
        error_type = classify_error(error)

        # Assert
        assert error_type is FetcherErrorType.UNAVAILABLE


class TestIsRetryableFetchError:
    """Retry decision."""

    @pytest.mark.parametrize(
        "error",
        [
            ProviderTimeoutError("x"),
            ProviderUnavailableError("x"),
            CallTimeoutError(TIMEOUT_SECONDS),
            httpx.ConnectError("fora"),
            _status_error(HTTP_UNAVAILABLE),
        ],
    )
    def test_transient_failures_are_retried(self, error: Exception) -> None:
        """Falhas passageiras (demora, parceiro fora, erro 503) são tentadas de novo."""

        # Arrange / Act
        retryable = is_retryable_fetch_error(error)

        # Assert
        assert retryable is True

    @pytest.mark.parametrize(
        "error",
        [InvalidProviderResponseError("x"), _status_error(HTTP_NOT_FOUND), ValueError("x")],
    )
    def test_permanent_failures_are_not_retried(self, error: Exception) -> None:
        """Resposta inválida, erro do cliente ou erro de programação não são repetidos."""

        # Arrange / Act
        retryable = is_retryable_fetch_error(error)

        # Assert
        assert retryable is False


class TestRawResponseOf:
    """Raw answer attached to a failure."""

    def test_answer_attached_to_the_failure_is_returned(self) -> None:
        """Quando o parceiro respondeu antes de falhar, a resposta recebida é devolvida."""

        # Arrange
        raw = make_response(status_code=503)
        error = ProviderUnavailableError("x", raw_response=raw)

        # Act
        found = raw_response_of(error)

        # Assert
        assert found is raw

    @pytest.mark.parametrize("error", [ProviderTimeoutError("x"), RuntimeError("x")])
    def test_failure_without_answer_returns_nothing(self, error: BaseException) -> None:
        """Quando não houve resposta do parceiro, não há nada a devolver."""

        # Arrange / Act
        found = raw_response_of(error)

        # Assert
        assert found is None
