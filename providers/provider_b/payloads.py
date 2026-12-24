"""Provider B wire format (XML) and its mapping to the single debt format.

Field names differ from Provider A: ``category`` is the type, ``value`` the amount and
``expiration`` the due date. The ``barcode`` element is absent when no bill was issued.
"""

from xml.etree import ElementTree  # Only to build our own request, never to parse the provider.

from vehicle_debts_common.contracts.events import BillDebt

from core.domain.debt import Debt, IssuedBill
from providers.reply import ensure_same_plate
from providers.safe_xml import MalformedXmlError, child_text, parse_xml

XML_CONTENT_TYPE = "application/xml"


def parse_debts(body: str, plate: str) -> list[Debt]:
    """Maps the ``<response>`` of the debts answer to the single format.

    Raises:
        ValueError: If the XML is malformed or forbidden, answers about another plate, lacks a
            field of a debt or has an unknown debt type (Pydantic's ``ValidationError`` is a
            ``ValueError``).
    """

    root = parse_xml(body, expected_root="response")
    ensure_same_plate(plate, child_text(root, "plate"))
    if root.find("debts") is None:
        raise MalformedXmlError("The <debts> element is missing.")

    return [
        Debt.model_validate(
            {
                "type": child_text(element, "category"),
                "original_amount": child_text(element, "value"),
                "due_date": child_text(element, "expiration"),
            }
        )
        for element in root.findall("debts/debt")
    ]


def parse_bill(body: str, plate: str) -> IssuedBill:
    """Maps the ``<response>`` of the bill answer to the single format.

    Raises:
        ValueError: If the XML is malformed or forbidden, answers about another plate, has an
            unknown or ``FAILED`` status, or an ``ISSUED`` bill without barcode or value.
    """

    root = parse_xml(body, expected_root="response")
    ensure_same_plate(plate, child_text(root, "plate"))

    return IssuedBill.model_validate(
        {
            "status": child_text(root, "status"),
            "barcode": child_text(root, "barcode"),
            "amount": child_text(root, "value"),
        }
    )


def encode_bill_request(plate: str, debt: BillDebt) -> str:
    """Builds the XML body of ``POST /provider-b/bills``; ``ElementTree`` escapes the values."""

    root = ElementTree.Element("request")
    ElementTree.SubElement(root, "plate").text = plate
    debt_element = ElementTree.SubElement(root, "debt")
    ElementTree.SubElement(debt_element, "category").text = debt.type.value
    ElementTree.SubElement(debt_element, "value").text = format(debt.original_amount, "f")
    ElementTree.SubElement(debt_element, "expiration").text = debt.due_date.isoformat()

    return ElementTree.tostring(root, encoding="unicode")
