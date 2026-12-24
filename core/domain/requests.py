"""Inputs of the workflows, already validated by the worker."""

from dataclasses import dataclass

from vehicle_debts_common.contracts.events import BillDebt


@dataclass(frozen=True, slots=True, kw_only=True)
class FetchRequest:
    """What every workflow needs.

    Attributes:
        reference_id: ``search_id`` (debt search) or ``request_id`` (bill); goes to the
            ``fetcher.results`` event.
        protocol_id: Protocol of the search; routing key of the events and log field.
        plate: Normalized plate (personal data: never log it unmasked).
    """

    reference_id: str
    protocol_id: str
    plate: str


@dataclass(frozen=True, slots=True, kw_only=True)
class BillFetchRequest(FetchRequest):
    """Bill request: the family of the debt search is mandatory (RN-17)."""

    family: str
    debt: BillDebt
