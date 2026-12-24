"""The single debt format every provider adapter normalizes to (RN-2, RN-5)."""

from datetime import date
from typing import Self

from pydantic import model_validator
from vehicle_debts_common.contracts.base import ContractModel, Identifier, PositiveMoney
from vehicle_debts_common.contracts.enums import BillStatus, DebtType
from vehicle_debts_common.contracts.events import FoundDebt


class Debt(ContractModel):
    """A debt normalized from any provider format, without interest and without the fetcher.

    The adapters of ``providers/`` build it from their own format; the workflow adds the fetcher
    and the family with ``to_found_debt``.
    """

    type: DebtType
    original_amount: PositiveMoney
    due_date: date


class IssuedBill(ContractModel):
    """Business answer of a provider to a bill request.

    ``ISSUED`` carries the barcode and the amount; ``AMOUNT_CHANGED`` carries the current amount
    of the provider; ``ALREADY_PAID`` is a valid answer too. None of them is a fetcher failure.
    """

    status: BillStatus
    barcode: Identifier | None = None
    amount: PositiveMoney | None = None

    @model_validator(mode="after")
    def _check_status(self) -> Self:
        """Rejects ``FAILED`` (a failure is an error, not a reply) and incomplete issued bills."""

        if self.status is BillStatus.FAILED:
            raise ValueError("FAILED is not a provider reply; raise a FetcherError instead.")

        if self.status is BillStatus.ISSUED and (self.barcode is None or self.amount is None):
            raise ValueError("An ISSUED bill requires barcode and amount.")

        return self


def to_found_debt(debt: Debt, fetcher: str, family: str) -> FoundDebt:
    """Adds the fetcher and the family that found the debt (a bill must come from the same one)."""

    return FoundDebt(
        type=debt.type,
        original_amount=debt.original_amount,
        due_date=debt.due_date,
        fetcher=fetcher,
        family=family,
    )
