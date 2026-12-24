"""Tests of ``core.domain.debt``: the single debt format and the bill reply."""

from datetime import date
from decimal import Decimal

import pytest
from pydantic import ValidationError
from vehicle_debts_common.contracts.enums import BillStatus, DebtType

from core.domain.debt import Debt, IssuedBill, to_found_debt
from tests.support import (
    BARCODE,
    FAMILY_A,
    IPVA_AMOUNT,
    IPVA_DUE_DATE,
    make_debts,
)


class TestDebt:
    """Normalized debt."""

    def test_amount_is_kept_with_two_places(self) -> None:
        """O valor da dívida é guardado com duas casas decimais, sem perder centavos."""

        # Arrange / Act
        debt = Debt(type=DebtType.MULTA, original_amount="300.5", due_date=date(2024, 2, 15))

        # Assert
        assert debt.original_amount == Decimal("300.50")

    @pytest.mark.parametrize("amount", ["0", "-10.00"])
    def test_debt_without_positive_amount_is_refused(self, amount: str) -> None:
        """Uma dívida com valor zero ou negativo não é aceita."""

        # Arrange / Act / Assert
        with pytest.raises(ValidationError):
            Debt(type=DebtType.IPVA, original_amount=amount, due_date=IPVA_DUE_DATE)

    def test_unknown_type_is_refused(self) -> None:
        """Um tipo de dívida que a plataforma não conhece é recusado, e não descartado."""

        # Arrange / Act / Assert
        with pytest.raises(ValidationError):
            Debt(type="LICENCIAMENTO", original_amount=IPVA_AMOUNT, due_date=IPVA_DUE_DATE)


class TestIssuedBill:
    """Business answer of the provider to a bill request."""

    def test_issued_bill_carries_barcode_and_amount(self) -> None:
        """Um boleto emitido traz o código de barras e o valor."""

        # Arrange / Act
        bill = IssuedBill(status=BillStatus.ISSUED, barcode=BARCODE, amount=IPVA_AMOUNT)

        # Assert
        assert (bill.barcode, bill.amount) == (BARCODE, IPVA_AMOUNT)

    @pytest.mark.parametrize(
        ("barcode", "amount"), [(None, IPVA_AMOUNT), (BARCODE, None), (None, None)]
    )
    def test_issued_bill_without_barcode_or_amount_is_refused(
        self, barcode: str | None, amount: Decimal | None
    ) -> None:
        """Um boleto emitido sem código de barras ou sem valor é considerado resposta inválida."""

        # Arrange / Act / Assert
        with pytest.raises(ValidationError, match="requires barcode and amount"):
            IssuedBill(status=BillStatus.ISSUED, barcode=barcode, amount=amount)

    def test_changed_amount_is_a_valid_answer(self) -> None:
        """Quando o valor do débito mudou, o novo valor do parceiro é uma resposta válida."""

        # Arrange / Act
        bill = IssuedBill(status=BillStatus.AMOUNT_CHANGED, amount="1650.00")

        # Assert
        assert (bill.status, bill.amount, bill.barcode) == (
            BillStatus.AMOUNT_CHANGED,
            Decimal("1650.00"),
            None,
        )

    def test_already_paid_debt_is_a_valid_answer(self) -> None:
        """Quando o débito já foi pago, isso é uma resposta válida e não uma falha."""

        # Arrange / Act
        bill = IssuedBill(status=BillStatus.ALREADY_PAID)

        # Assert
        assert bill.status is BillStatus.ALREADY_PAID

    def test_failed_status_is_not_a_provider_answer(self) -> None:
        """Falha não é resposta do parceiro: ela deve ser tratada como erro da chamada."""

        # Arrange / Act / Assert
        with pytest.raises(ValidationError, match="FAILED is not a provider reply"):
            IssuedBill(status=BillStatus.FAILED)


def test_found_debt_adds_the_fetcher_and_the_family_that_found_it() -> None:
    """A dívida encontrada leva o parceiro e a família que a acharam, para o boleto sair da mesma."""

    # Arrange
    debt = make_debts()[0]

    # Act
    found = to_found_debt(debt, "provider_a", FAMILY_A)

    # Assert
    assert (found.type, found.original_amount, found.due_date) == (
        DebtType.IPVA,
        IPVA_AMOUNT,
        IPVA_DUE_DATE,
    )
    assert (found.fetcher, found.family) == ("provider_a", FAMILY_A)
