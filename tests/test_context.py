"""Tests of ``core.observability.context``."""

import pytest
from vehicle_debts_common.logging import get_log_context

from core.observability.context import with_log_fields
from tests.support import FAMILY_A


async def test_fields_are_present_in_the_logs_only_while_the_call_runs() -> None:
    """Durante a chamada os registros levam o parceiro, e depois dela o contexto é limpo."""

    # Arrange
    @with_log_fields(fetcher=FAMILY_A)
    async def call() -> dict[str, object]:
        return get_log_context()

    # Act
    inside = await call()

    # Assert
    assert inside == {"fetcher": FAMILY_A}
    assert get_log_context() == {}


async def test_result_and_arguments_of_the_call_are_preserved() -> None:
    """O que a chamada recebe e devolve não é alterado pelo registro de contexto."""

    # Arrange
    @with_log_fields(fetcher=FAMILY_A)
    async def call(left: int, right: int) -> int:
        """Soma."""

        return left + right

    # Act
    result = await call(2, right=3)

    # Assert
    assert result == 5
    assert call.__doc__ == "Soma."


async def test_field_outside_the_standard_ones_is_refused_when_the_call_runs() -> None:
    """Um campo de registro desconhecido (como um dado pessoal) é recusado na hora da chamada."""

    # Arrange
    @with_log_fields(placa="ABC1D23")
    async def call() -> None:
        return None

    # Act / Assert
    with pytest.raises(ValueError, match="Unknown log context fields"):
        await call()
