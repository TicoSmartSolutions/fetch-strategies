"""Tests of ``providers.provider_a.payloads``: JSON to the single debt format (TC-28)."""

import json
from datetime import date
from decimal import Decimal

import pytest
from vehicle_debts_common.contracts.enums import BillStatus, DebtType

from core.domain.debt import Debt
from providers.provider_a import payloads
from tests.support import (
    BARCODE,
    IPVA_AMOUNT,
    PLATE,
    make_bill_debt,
    make_debts,
    provider_a_bill_body,
    provider_a_debts_body,
)

OTHER_PLATE = "XYZ9A87"


class TestParseDebts:
    """Answer of ``GET /provider-a/debts/{plate}``."""

    def test_debts_become_the_single_debt_format(self) -> None:
        """A resposta em JSON do Provedor A vira a lista de dívidas no formato único."""

        # Arrange
        body = provider_a_debts_body()

        # Act
        debts = payloads.parse_debts(body, PLATE)

        # Assert
        assert debts == make_debts()

    def test_amount_keeps_its_exact_cents(self) -> None:
        """O valor com centavos chega exato, sem erro de arredondamento de número decimal."""

        # Arrange
        body = (
            f'{{"vehicle": "{PLATE}", "debts": '
            '[{"type": "MULTA", "amount": 300.50, "due_date": "2024-02-15"}]}'
        )

        # Act
        (debt,) = payloads.parse_debts(body, PLATE)

        # Assert
        assert debt.original_amount == Decimal("300.50")
        assert (debt.type, debt.due_date) == (DebtType.MULTA, date(2024, 2, 15))

    def test_vehicle_without_debts_gives_an_empty_list(self) -> None:
        """Um veículo sem dívidas resulta numa lista vazia."""

        # Arrange
        body = json.dumps({"vehicle": PLATE, "debts": []})

        # Act
        debts = payloads.parse_debts(body, PLATE)

        # Assert
        assert debts == []

    def test_fields_added_by_the_provider_are_ignored(self) -> None:
        """Campos novos que o parceiro passe a enviar não atrapalham a leitura."""

        # Arrange
        body = json.dumps(
            {
                "vehicle": PLATE,
                "owner": "campo novo",
                "debts": [{"type": "IPVA", "amount": 10, "due_date": "2024-01-10", "extra": True}],
            }
        )

        # Act
        debts = payloads.parse_debts(body, PLATE)

        # Assert
        assert debts == [
            Debt(type=DebtType.IPVA, original_amount=Decimal("10"), due_date=date(2024, 1, 10))
        ]

    def test_plate_is_compared_ignoring_hyphen_and_case(self) -> None:
        """A placa devolvida em outro formato, mas do mesmo veículo, é aceita."""

        # Arrange
        body = provider_a_debts_body(plate="abc-1d23")

        # Act
        debts = payloads.parse_debts(body, PLATE)

        # Assert
        assert len(debts) == 2

    def test_answer_about_another_vehicle_is_refused(self) -> None:
        """Se o parceiro respondeu sobre outro veículo, as dívidas dele não são atribuídas a este."""

        # Arrange
        body = provider_a_debts_body(plate=OTHER_PLATE)

        # Act / Assert
        with pytest.raises(ValueError, match="different plate"):
            payloads.parse_debts(body, PLATE)

    @pytest.mark.parametrize(
        "body",
        [
            "isto não é json",
            "[]",
            '{"vehicle": "ABC1D23"}',
            '{"debts": []}',
            '{"vehicle": "ABC1D23", "debts": [{"type": "IPVA", "amount": 1}]}',
            '{"vehicle": "ABC1D23", "debts": [{"type": "TAXA", "amount": 1, "due_date": "2024-01-10"}]}',
            '{"vehicle": "ABC1D23", "debts": [{"type": "IPVA", "amount": 0, "due_date": "2024-01-10"}]}',
            '{"vehicle": "ABC1D23", "debts": [{"type": "IPVA", "amount": "x", "due_date": "2024-01-10"}]}',
            '{"vehicle": "ABC1D23", "debts": [{"type": "IPVA", "amount": 1, "due_date": "10/01/2024"}]}',
        ],
        ids=[
            "nao-json",
            "lista",
            "sem-dividas",
            "sem-veiculo",
            "sem-vencimento",
            "tipo-desconhecido",
            "valor-zero",
            "valor-texto",
            "data-invalida",
        ],
    )
    def test_malformed_or_incomplete_answer_is_refused(self, body: str) -> None:
        """Resposta mal formada, incompleta ou com tipo de dívida desconhecido é recusada."""

        # Arrange / Act / Assert
        with pytest.raises(ValueError):  # Pydantic's ValidationError is a ValueError.
            payloads.parse_debts(body, PLATE)


class TestParseBill:
    """Answer of ``POST /provider-a/bills``."""

    def test_issued_bill_has_barcode_and_amount(self) -> None:
        """Um boleto emitido traz o código de barras e o valor."""

        # Arrange
        body = provider_a_bill_body(BillStatus.ISSUED)

        # Act
        bill = payloads.parse_bill(body, PLATE)

        # Assert
        assert (bill.status, bill.barcode, bill.amount) == (BillStatus.ISSUED, BARCODE, IPVA_AMOUNT)

    def test_changed_amount_has_the_new_amount_and_no_barcode(self) -> None:
        """Quando o valor mudou, a resposta traz o novo valor e nenhum código de barras."""

        # Arrange
        body = provider_a_bill_body(BillStatus.AMOUNT_CHANGED, barcode=None, amount="1650.00")

        # Act
        bill = payloads.parse_bill(body, PLATE)

        # Assert
        assert (bill.status, bill.barcode, bill.amount) == (
            BillStatus.AMOUNT_CHANGED,
            None,
            Decimal("1650.00"),
        )

    def test_already_paid_debt_has_no_barcode_and_no_amount(self) -> None:
        """Quando o débito já foi pago, a resposta não traz código de barras nem valor."""

        # Arrange
        body = provider_a_bill_body(BillStatus.ALREADY_PAID, barcode=None, amount=None)

        # Act
        bill = payloads.parse_bill(body, PLATE)

        # Assert
        assert (bill.status, bill.barcode, bill.amount) == (BillStatus.ALREADY_PAID, None, None)

    def test_answer_about_another_vehicle_is_refused(self) -> None:
        """Se o boleto respondido é de outro veículo, a resposta é recusada."""

        # Arrange
        body = provider_a_bill_body(plate=OTHER_PLATE)

        # Act / Assert
        with pytest.raises(ValueError, match="different plate"):
            payloads.parse_bill(body, PLATE)

    @pytest.mark.parametrize(
        "body",
        [
            "isto não é json",
            provider_a_bill_body(BillStatus.FAILED, barcode=None, amount=None),
            provider_a_bill_body(BillStatus.ISSUED, barcode=None),
            provider_a_bill_body(BillStatus.ISSUED, amount=None),
            '{"plate": "ABC1D23", "status": "OUTRO"}',
            '{"plate": "ABC1D23"}',
        ],
        ids=["nao-json", "falha", "sem-codigo", "sem-valor", "status-desconhecido", "sem-status"],
    )
    def test_malformed_or_inconsistent_answer_is_refused(self, body: str) -> None:
        """Resposta mal formada, com status desconhecido ou boleto emitido incompleto é recusada."""

        # Arrange / Act / Assert
        with pytest.raises(ValueError):  # Pydantic's ValidationError is a ValueError.
            payloads.parse_bill(body, PLATE)


class TestEncodeBillRequest:
    """Body of ``POST /provider-a/bills``."""

    def test_request_carries_the_plate_and_the_debt_with_exact_amount(self) -> None:
        """O pedido de boleto leva a placa e a dívida, com o valor escrito exatamente."""

        # Arrange
        debt = make_bill_debt()

        # Act
        body = payloads.encode_bill_request(PLATE, debt)

        # Assert
        assert json.loads(body) == {
            "plate": PLATE,
            "debt": {"type": "IPVA", "original_amount": "1500.00", "due_date": "2024-01-10"},
        }
