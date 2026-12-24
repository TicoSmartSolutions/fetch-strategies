"""Provider A family (Abstract Factory): the compatible query and bill issuer of Provider A."""

from core.contracts.providers import BillIssuer, DebtQuery
from providers.provider_a.adapters import ProviderABillIssuer, ProviderADebtQuery
from providers.transport import ProviderTransport

FAMILY_NAME = "provider_a"


class ProviderAFamily:
    """Creates the Provider A capabilities, sharing one transport."""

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
        """Creates the JSON query of Provider A."""

        return ProviderADebtQuery(self._transport)

    def create_bill_issuer(self) -> BillIssuer:
        """Creates the JSON bill issuer of Provider A."""

        return ProviderABillIssuer(self._transport)
