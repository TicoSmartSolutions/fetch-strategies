"""Bill workflow: the Template Method with the bill capability and the same family (RN-17)."""

from vehicle_debts_common.contracts.enums import FetcherCategory

from core.contracts.providers import FetcherFamily
from core.domain.debt import IssuedBill
from core.domain.requests import BillFetchRequest
from core.domain.responses import ProviderReply
from core.workflow.fetch_workflow import FetchWorkflow


class BillWorkflow(FetchWorkflow[BillFetchRequest, IssuedBill]):
    """Issues the bill of a debt, doing a hot query on the provider (no cache)."""

    @property
    def category(self) -> FetcherCategory:
        """The bill uses the ``bills`` fetchers."""

        return FetcherCategory.BILLS

    def _required_family(self, request: BillFetchRequest) -> str | None:
        """The bill must come from the family that found the debt."""

        return request.family

    async def _execute(
        self, family: FetcherFamily, request: BillFetchRequest
    ) -> ProviderReply[IssuedBill]:
        """Asks the provider of the family to issue the bill."""

        return await family.create_bill_issuer().issue(request.plate, request.debt)
