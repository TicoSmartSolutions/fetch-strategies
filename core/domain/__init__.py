"""Domain objects of the fetchers: single debt format, provider replies and workflow outcomes."""

from core.domain.debt import Debt, IssuedBill, to_found_debt
from core.domain.outcome import FailureReason, FetchOutcome
from core.domain.requests import BillFetchRequest, FetchRequest
from core.domain.responses import ProviderReply, ProviderResponse

__all__ = [
    "BillFetchRequest",
    "Debt",
    "FailureReason",
    "FetchOutcome",
    "FetchRequest",
    "IssuedBill",
    "ProviderReply",
    "ProviderResponse",
    "to_found_debt",
]
