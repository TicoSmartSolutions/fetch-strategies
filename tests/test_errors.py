"""Tests of ``core.contracts.errors``."""

import pytest
from vehicle_debts_common.contracts.enums import FetcherErrorType

from core.contracts.errors import (
    FetcherError,
    InvalidProviderResponseError,
    ProviderTimeoutError,
    ProviderUnavailableError,
)
from tests.support import make_response


@pytest.mark.parametrize(
    ("error_class", "error_type", "retryable"),
    [
        (FetcherError, FetcherErrorType.UNAVAILABLE, False),
        (ProviderTimeoutError, FetcherErrorType.TIMEOUT, True),
        (ProviderUnavailableError, FetcherErrorType.UNAVAILABLE, True),
        (InvalidProviderResponseError, FetcherErrorType.INVALID_RESPONSE, False),
    ],
)
def test_each_failure_reports_its_type_and_whether_it_is_worth_retrying(
    error_class: type[FetcherError], error_type: FetcherErrorType, retryable: bool
) -> None:
    """Cada falha do parceiro informa seu tipo e se vale a pena tentar de novo."""

    # Arrange / Act
    error = error_class("falha")

    # Assert
    assert (error.error_type, error.retryable) == (error_type, retryable)


def test_failure_keeps_the_raw_answer_for_audit() -> None:
    """Quando o parceiro respondeu antes de falhar, a resposta recebida fica guardada na falha."""

    # Arrange
    raw = make_response(body="erro", status_code=503)

    # Act
    error = ProviderUnavailableError("indisponível", raw_response=raw)

    # Assert
    assert error.raw_response is raw


def test_failure_without_answer_has_no_raw_response() -> None:
    """Quando o parceiro nem respondeu, a falha não carrega resposta."""

    # Arrange / Act
    error = ProviderTimeoutError("demorou")

    # Assert
    assert error.raw_response is None
