"""Provider B adapters: ``DebtQuery`` and ``BillIssuer`` over HTTP + XML."""

from functools import partial

from vehicle_debts_common.contracts.events import BillDebt

from core.domain.debt import Debt, IssuedBill
from core.domain.responses import ProviderReply
from providers.provider_b import payloads
from providers.reply import normalize_reply
from providers.transport import ProviderTransport, path_segment

DEBTS_PATH_TEMPLATE = "/provider-b/debts/{plate}"
BILLS_PATH = "/provider-b/bills"


class ProviderBDebtQuery:
    """Adapter: lists the debts of a plate on Provider B and normalizes them."""

    def __init__(self, transport: ProviderTransport) -> None:
        """Creates the adapter with the shared transport (no timeout or retry here)."""

        self._transport = transport

    async def query(self, plate: str) -> ProviderReply[list[Debt]]:
        """Asks Provider B for the debts of the plate (always a fresh query).

        Raises:
            FetcherError: On timeout, unavailability or an answer not in the expected format.
        """

        raw = await self._transport.get(DEBTS_PATH_TEMPLATE.format(plate=path_segment(plate)))

        return normalize_reply(raw, partial(payloads.parse_debts, plate=plate))


class ProviderBBillIssuer:
    """Adapter: asks Provider B to issue the bill of a debt (hot query, RN-17)."""

    def __init__(self, transport: ProviderTransport) -> None:
        """Creates the adapter with the shared transport (no timeout or retry here)."""

        self._transport = transport

    async def issue(self, plate: str, debt: BillDebt) -> ProviderReply[IssuedBill]:
        """Asks Provider B for the bill; a changed or already paid debt is a valid reply.

        Raises:
            FetcherError: On timeout, unavailability or an answer not in the expected format.
        """

        raw = await self._transport.post(
            BILLS_PATH,
            body=payloads.encode_bill_request(plate, debt),
            content_type=payloads.XML_CONTENT_TYPE,
        )

        return normalize_reply(raw, partial(payloads.parse_bill, plate=plate))
