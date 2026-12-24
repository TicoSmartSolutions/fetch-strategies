"""Provider-facing ports: query and bill capabilities, and the family (Abstract Factory)."""

from typing import Protocol, runtime_checkable

from vehicle_debts_common.contracts.events import BillDebt

from core.domain.debt import Debt, IssuedBill
from core.domain.responses import ProviderReply


@runtime_checkable
class DebtQuery(Protocol):
    """Capability: lists the debts of a plate on one provider.

    Raises ``FetcherError`` subclasses on failure. The call must be a fresh query (no cache).
    """

    async def query(self, plate: str) -> ProviderReply[list[Debt]]:
        """Returns the debts of the plate in the single format, with the raw answer."""
        ...


@runtime_checkable
class BillIssuer(Protocol):
    """Capability: issues the bill of one debt on one provider.

    A debt that changed or was already paid is a valid reply (``IssuedBill.status``), not an
    error. Raises ``FetcherError`` subclasses on failure.
    """

    async def issue(self, plate: str, debt: BillDebt) -> ProviderReply[IssuedBill]:
        """Returns the bill status (and the barcode when issued), with the raw answer."""
        ...


class FetcherFamily(Protocol):
    """Abstract Factory: creates the compatible query and bill issuer of one provider family.

    The two capabilities are separate ports, so a family that only queries (a future source)
    raises ``NotImplementedError`` for ``create_bill_issuer`` and is never selected for bills.
    """

    @property
    def name(self) -> str:
        """Family identifier, equal to the ``family`` returned by the orchestrator."""
        ...

    def create_debt_query(self) -> DebtQuery:
        """Creates the query capability."""
        ...

    def create_bill_issuer(self) -> BillIssuer:
        """Creates the bill capability."""
        ...


class FamilyRegistry(Protocol):
    """Factory with registry: resolves the family of a fetcher by the name the orchestrator sent."""

    def resolve(self, fetcher: str) -> FetcherFamily:
        """Returns the family of the fetcher.

        Raises:
            UnknownFetcherError: If the fetcher is not registered.
        """
        ...
