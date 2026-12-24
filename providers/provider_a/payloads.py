"""Provider A wire format (JSON) and its mapping to the single debt format."""

import json
from datetime import date
from decimal import Decimal

from pydantic import BaseModel, ConfigDict
from vehicle_debts_common.contracts.enums import BillStatus
from vehicle_debts_common.contracts.events import BillDebt

from core.domain.debt import Debt, IssuedBill
from providers.reply import ensure_same_plate

JSON_CONTENT_TYPE = "application/json"


class _ProviderModel(BaseModel):
    """Base of the wire models: immutable and tolerant to fields added by the provider."""

    model_config = ConfigDict(frozen=True, extra="ignore")


class _DebtJson(_ProviderModel):
    """``debts[]`` item; ``amount`` is a JSON number read as an exact ``Decimal``."""

    type: str
    amount: Decimal
    due_date: date


class _DebtsJson(_ProviderModel):
    """Answer of ``GET /provider-a/debts/{plate}``."""

    vehicle: str
    debts: list[_DebtJson]


class _BillJson(_ProviderModel):
    """Answer of ``POST /provider-a/bills``; ``barcode`` is ``null`` when no bill was issued."""

    plate: str
    status: BillStatus
    barcode: str | None = None
    amount: Decimal | None = None


def parse_debts(body: str, plate: str) -> list[Debt]:
    """Maps the debts answer to the single format.

    Raises:
        ValueError: If the JSON is malformed or incomplete, answers about another plate or has an
            unknown debt type (Pydantic's ``ValidationError`` is a ``ValueError``).
    """

    answer = _DebtsJson.model_validate_json(body)
    ensure_same_plate(plate, answer.vehicle)

    return [
        Debt(type=item.type, original_amount=item.amount, due_date=item.due_date)
        for item in answer.debts
    ]


def parse_bill(body: str, plate: str) -> IssuedBill:
    """Maps the bill answer to the single format.

    Raises:
        ValueError: If the JSON is malformed, answers about another plate, has an unknown or
            ``FAILED`` status, or an ``ISSUED`` bill without barcode or amount.
    """

    answer = _BillJson.model_validate_json(body)
    ensure_same_plate(plate, answer.plate)

    return IssuedBill(status=answer.status, barcode=answer.barcode, amount=answer.amount)


def encode_bill_request(plate: str, debt: BillDebt) -> str:
    """Builds the JSON body of ``POST /provider-a/bills`` (amount as exact text)."""

    return json.dumps({"plate": plate, "debt": debt.to_data()})
