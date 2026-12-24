"""Provider B family (Abstract Factory): the compatible query and bill issuer of Provider B."""

from core.contracts.providers import BillIssuer, DebtQuery
from providers.provider_b.adapters import ProviderBBillIssuer, ProviderBDebtQuery
from providers.transport import ProviderTransport

FAMILY_NAME = "provider_b"


class ProviderBFamily:
    """Creates the Provider B capabilities, sharing one transport."""

    def __init__(self, transport: ProviderTransport) -> None:
        """Creates the family.

        Args:
            transport: Transport to the providers service.
        """

        self._transport = transport

    @property
    def name(self) -> str:
        """Family identifier, equal to the fetcher and family the orchestrator returns."""

        return FAMILY_NAME

    def create_debt_query(self) -> DebtQuery:
        """Creates the XML query of Provider B."""

        return ProviderBDebtQuery(self._transport)

    def create_bill_issuer(self) -> BillIssuer:
        """Creates the XML bill issuer of Provider B."""

        return ProviderBBillIssuer(self._transport)
