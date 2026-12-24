"""Tests of ``providers.provider_b.payloads``: XML to the single debt format (TC-28, TC-29)."""

from datetime import date
from decimal import Decimal
from xml.etree import ElementTree

import pytest
from vehicle_debts_common.contracts.enums import BillStatus, DebtType

from providers.provider_b import payloads
from providers.safe_xml import MalformedXmlError
from tests.support import (
    BARCODE,
    IPVA_AMOUNT,
    PLATE,
    make_bill_debt,
    make_debts,
    provider_b_bill_body,
    provider_b_debts_body,
)

OTHER_PLATE = "XYZ9A87"
XXE_BODY = (
    '<?xml version="1.0"?>'
    '<!DOCTYPE response [<!ENTITY secret SYSTEM "file:///etc/passwd">]>'
    "<response><plate>&secret;</plate><debts/></response>"
)


class TestParseDebts:
    """Answer of ``GET /provider-b/debts/{plate}``."""

    def test_debts_become_the_single_debt_format(self) -> None:
        """A resposta em XML do Provedor B vira a lista de dívidas no formato único."""

        # Arrange
        body = provider_b_debts_body()

        # Act
        debts = payloads.parse_debts(body, PLATE)

        # Assert
        assert debts == make_debts()

    def test_fields_are_read_from_the_names_of_provider_b(self) -> None:
        """Categoria, valor e expiração do Provedor B viram tipo, valor original e vencimento."""

        # Arrange
        body = (
            f"<response><plate>{PLATE}</plate><debts><debt><category> MULTA </category>"
            "<value> 300.50 </value><expiration>2024-02-15</expiration></debt></debts></response>"
        )

        # Act
        (debt,) = payloads.parse_debts(body, PLATE)

        # Assert
        assert (debt.type, debt.original_amount, debt.due_date) == (
            DebtType.MULTA,
            Decimal("300.50"),
            date(2024, 2, 15),
        )

    def test_vehicle_without_debts_gives_an_empty_list(self) -> None:
        """Um veículo sem dívidas, com a lista presente e vazia, resulta numa lista vazia."""

        # Arrange
        body = f"<response><plate>{PLATE}</plate><debts/></response>"

        # Act
        debts = payloads.parse_debts(body, PLATE)

        # Assert
        assert debts == []

    def test_answer_without_the_debts_element_is_refused(self) -> None:
        """Uma resposta sem a lista de dívidas é recusada, para não confundir com um veículo sem dívidas."""

        # Arrange
        body = f"<response><plate>{PLATE}</plate></response>"

        # Act / Assert
        with pytest.raises(MalformedXmlError, match="debts"):
            payloads.parse_debts(body, PLATE)

    def test_answer_about_another_vehicle_is_refused(self) -> None:
        """Se o parceiro respondeu sobre outro veículo, as dívidas dele não são atribuídas a este."""

        # Arrange
        body = provider_b_debts_body(plate=OTHER_PLATE)

        # Act / Assert
        with pytest.raises(ValueError, match="different plate"):
            payloads.parse_debts(body, PLATE)

    def test_answer_without_the_plate_is_refused(self) -> None:
        """Se o parceiro não informou a placa, a resposta é recusada."""

        # Arrange
        body = "<response><debts/></response>"

        # Act / Assert
        with pytest.raises(ValueError, match="different plate"):
            payloads.parse_debts(body, PLATE)

    @pytest.mark.parametrize(
        "body",
        [
            XXE_BODY,
            "<response><plate>",
            "<outra/>",
            f"<response><plate>{PLATE}</plate><debts><debt><category>IPVA</category>"
            "<value>1</value></debt></debts></response>",
            f"<response><plate>{PLATE}</plate><debts><debt><category>TAXA</category>"
            "<value>1</value><expiration>2024-01-10</expiration></debt></debts></response>",
            f"<response><plate>{PLATE}</plate><debts><debt><category>IPVA</category>"
            "<value>abc</value><expiration>2024-01-10</expiration></debt></debts></response>",
        ],
        ids=[
            "xml-malicioso",
            "mal-formado",
            "raiz-errada",
            "sem-vencimento",
            "tipo-desconhecido",
            "valor-texto",
        ],
    )
    def test_malicious_malformed_or_incomplete_answer_is_refused(self, body: str) -> None:
        """XML malicioso, mal formado ou incompleto, ou tipo de dívida desconhecido, é recusado."""

        # Arrange / Act / Assert
        with pytest.raises(ValueError):  # Pydantic's ValidationError is a ValueError.
            payloads.parse_debts(body, PLATE)


class TestParseBill:
    """Answer of ``POST /provider-b/bills``."""

    def test_issued_bill_has_barcode_and_amount(self) -> None:
        """Um boleto emitido traz o código de barras e o valor."""

        # Arrange
        body = provider_b_bill_body(BillStatus.ISSUED)

        # Act
        bill = payloads.parse_bill(body, PLATE)

        # Assert
        assert (bill.status, bill.barcode, bill.amount) == (BillStatus.ISSUED, BARCODE, IPVA_AMOUNT)

    def test_changed_amount_has_the_new_amount_and_no_barcode(self) -> None:
        """Quando o valor mudou, a resposta traz o novo valor e nenhum código de barras."""

        # Arrange
        body = provider_b_bill_body(BillStatus.AMOUNT_CHANGED, barcode=None, amount="1650.00")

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
        body = provider_b_bill_body(BillStatus.ALREADY_PAID, barcode=None, amount=None)

        # Act
        bill = payloads.parse_bill(body, PLATE)

        # Assert
        assert (bill.status, bill.barcode, bill.amount) == (BillStatus.ALREADY_PAID, None, None)

    def test_answer_about_another_vehicle_is_refused(self) -> None:
        """Se o boleto respondido é de outro veículo, a resposta é recusada."""

        # Arrange
        body = provider_b_bill_body(plate=OTHER_PLATE)

        # Act / Assert
        with pytest.raises(ValueError, match="different plate"):
            payloads.parse_bill(body, PLATE)

    @pytest.mark.parametrize(
        "body",
        [
            XXE_BODY,
            "<response>",
            provider_b_bill_body(BillStatus.FAILED, barcode=None, amount=None),
            provider_b_bill_body(BillStatus.ISSUED, barcode=None),
            provider_b_bill_body(BillStatus.ISSUED, amount=None),
            f"<response><plate>{PLATE}</plate><status>OUTRO</status></response>",
            f"<response><plate>{PLATE}</plate></response>",
        ],
        ids=[
            "xml-malicioso",
            "mal-formado",
            "falha",
            "sem-codigo",
            "sem-valor",
            "status-desconhecido",
            "sem-status",
        ],
    )
    def test_malicious_malformed_or_inconsistent_answer_is_refused(self, body: str) -> None:
        """XML malicioso, mal formado, com status desconhecido ou boleto incompleto é recusado."""

        # Arrange / Act / Assert
        with pytest.raises(ValueError):  # Pydantic's ValidationError is a ValueError.
            payloads.parse_bill(body, PLATE)


class TestEncodeBillRequest:
    """Body of ``POST /provider-b/bills``."""

    def test_request_carries_the_plate_and_the_debt_with_exact_amount(self) -> None:
        """O pedido de boleto leva a placa e a dívida, com o valor escrito exatamente."""

        # Arrange
        debt = make_bill_debt()

        # Act
        body = payloads.encode_bill_request(PLATE, debt)

        # Assert
        root = ElementTree.fromstring(body)  # Our own XML, built by the code under test.
        assert root.tag == "request"
        assert root.findtext("plate") == PLATE
        assert root.findtext("debt/category") == "IPVA"
        assert root.findtext("debt/value") == "1500.00"
        assert root.findtext("debt/expiration") == "2024-01-10"

    def test_special_characters_of_the_plate_are_escaped(self) -> None:
        """Caracteres especiais na placa não conseguem quebrar nem injetar elementos no XML."""

        # Arrange
        malicious_plate = "</plate><injected/>"

        # Act
        body = payloads.encode_bill_request(malicious_plate, make_bill_debt())

        # Assert
        root = ElementTree.fromstring(body)  # Our own XML, built by the code under test.
        assert root.findtext("plate") == malicious_plate
        assert root.find("injected") is None
