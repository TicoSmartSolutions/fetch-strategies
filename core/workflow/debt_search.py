"""Debt search workflow: the Template Method with the query capability."""

from vehicle_debts_common.contracts.enums import FetcherCategory

from core.contracts.providers import FetcherFamily
from core.domain.debt import Debt
from core.domain.requests import FetchRequest
from core.domain.responses import ProviderReply
from core.workflow.fetch_workflow import FetchWorkflow


class DebtSearchWorkflow(FetchWorkflow[FetchRequest, list[Debt]]):
    """Finds the debts of a plate on the first fetcher that answers."""

    @property
    def category(self) -> FetcherCategory:
        """The search uses the ``debt-search`` fetchers."""

        return FetcherCategory.DEBT_SEARCH

    def _required_family(self, request: FetchRequest) -> str | None:
        """Any family can answer a search."""

        return None

    async def _execute(
        self, family: FetcherFamily, request: FetchRequest
    ) -> ProviderReply[list[Debt]]:
        """Queries the provider of the family (always a fresh query)."""

        return await family.create_debt_query().query(request.plate)
