"""Tests of ``core.domain.requests``, ``core.domain.outcome`` and ``core.domain.responses``."""

import dataclasses

import pytest

from core.domain.outcome import FailureReason, FetchOutcome
from core.domain.requests import BillFetchRequest, FetchRequest
from core.domain.responses import ProviderReply
from tests.support import (
    FAMILY_A,
    PLATE,
    PROTOCOL_ID,
    REQUEST_ID,
    make_bill_debt,
    make_response,
)


def test_fetch_request_cannot_be_changed_after_it_is_created() -> None:
    """O pedido de busca é fechado: depois de criado, ninguém consegue trocar a placa."""

    # Arrange
    request = FetchRequest(reference_id=REQUEST_ID, protocol_id=PROTOCOL_ID, plate=PLATE)

    # Act / Assert
    with pytest.raises(dataclasses.FrozenInstanceError):
        request.plate = "XYZ9A87"  # type: ignore[misc]


def test_bill_request_is_a_fetch_request_with_family_and_debt() -> None:
    """O pedido de boleto é um pedido de busca que também exige a família e a dívida."""

    # Arrange / Act
    request = BillFetchRequest(
        reference_id=REQUEST_ID,
        protocol_id=PROTOCOL_ID,
        plate=PLATE,
        family=FAMILY_A,
        debt=make_bill_debt(),
    )

    # Assert
    assert isinstance(request, FetchRequest)
    assert (request.family, request.debt) == (FAMILY_A, make_bill_debt())


def test_failed_outcome_defaults_to_no_result_and_no_raw_answer() -> None:
    """Uma busca que falhou, sem nenhuma resposta do parceiro, não traz resultado nem respostas."""

    # Arrange / Act
    outcome: FetchOutcome[list[str]] = FetchOutcome(
        success=False, failure_reason=FailureReason.NO_FETCHER_AVAILABLE
    )

    # Assert
    assert (outcome.payload, outcome.fetcher, outcome.family, outcome.responded_at) == (
        None,
        None,
        None,
        None,
    )
    assert outcome.raw_responses == ()


def test_reply_keeps_the_normalized_result_with_the_raw_answer() -> None:
    """A resposta tratada guarda o resultado já normalizado junto da resposta bruta do parceiro."""

    # Arrange
    raw = make_response(body="corpo")

    # Act
    reply = ProviderReply(payload=["resultado"], raw=raw)

    # Assert
    assert (reply.payload, reply.raw) == (["resultado"], raw)
