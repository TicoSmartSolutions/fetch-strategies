"""Factory with registry: resolves the family of a fetcher by the name the orchestrator sent.

Adding a provider (RNF-8) is a new folder under ``providers/`` with its ``FetcherFamily`` plus
one line in ``FAMILY_FACTORIES``. The registry, the workflow and the other providers do not change.
"""

from collections.abc import Callable, Iterable

import httpx

from core.contracts.errors import UnknownFetcherError
from core.contracts.providers import FetcherFamily
from providers.provider_a import ProviderAFamily
from providers.provider_b import ProviderBFamily
from providers.transport import ProviderTransport

type FamilyFactory = Callable[[ProviderTransport], FetcherFamily]

# The fetcher of a provider is named after its family (``provider_a``, ``provider_b``).
FAMILY_FACTORIES: tuple[FamilyFactory, ...] = (ProviderAFamily, ProviderBFamily)


class FetcherFamilyRegistry:
    """Implements ``FamilyRegistry`` over an immutable name → family map."""

    def __init__(self, families: Iterable[FetcherFamily]) -> None:
        """Creates the registry.

        Args:
            families: Families to register, keyed by ``FetcherFamily.name``.

        Raises:
            ValueError: If two families share the same name.
        """

        self._families: dict[str, FetcherFamily] = {}
        for family in families:
            if family.name in self._families:
                raise ValueError(f"Duplicated fetcher family: {family.name!r}.")

            self._families[family.name] = family

    def resolve(self, fetcher: str) -> FetcherFamily:
        """Returns the family of the fetcher.

        Raises:
            UnknownFetcherError: If the fetcher is not registered.
        """

        family = self._families.get(fetcher)
        if family is None:
            raise UnknownFetcherError(f"No family registered for fetcher {fetcher!r}.")

        return family


def build_family_registry(
    client: httpx.AsyncClient, factories: Iterable[FamilyFactory] = FAMILY_FACTORIES
) -> FetcherFamilyRegistry:
    """Builds the registry with every provider family over one shared transport.

    Args:
        client: HTTP client whose base URL is ``MOCK_PROVIDERS_URL`` (for example from
            ``vehicle_debts_common.http.build_http_client``); the caller owns and closes it.
        factories: Family constructors (override only to replace providers, for example in tests).

    Returns:
        The registry, ready to be passed to the workflows.
    """

    transport = ProviderTransport(client)

    return FetcherFamilyRegistry(factory(transport) for factory in factories)
