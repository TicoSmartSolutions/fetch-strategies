"""Tests of ``providers.registry``."""

import pytest

from core.contracts.errors import UnknownFetcherError
from providers.provider_a import ProviderAFamily
from providers.provider_b import ProviderBFamily
from providers.registry import FAMILY_FACTORIES, FetcherFamilyRegistry, build_family_registry
from providers.transport import ProviderTransport
from tests.conftest import ClientFactory
from tests.support import (
    FAMILY_A,
    FAMILY_B,
    FakeFamily,
    HttpScript,
    ScriptedProvider,
    json_response,
)

UNKNOWN_FETCHER = "provider_z"


def _family(name: str) -> FakeFamily:
    """Fake family with the given name."""

    return FakeFamily(name, ScriptedProvider())


class TestFetcherFamilyRegistry:
    """Fetcher name to family."""

    def test_family_is_found_by_the_name_of_the_fetcher(self) -> None:
        """O nome do parceiro escolhido pelo orquestrador leva à sua família."""

        # Arrange
        family_a, family_b = _family(FAMILY_A), _family(FAMILY_B)
        registry = FetcherFamilyRegistry([family_a, family_b])

        # Act
        found = registry.resolve(FAMILY_B)

        # Assert
        assert found is family_b

    def test_unknown_fetcher_is_refused(self) -> None:
        """Um parceiro que o serviço não conhece é recusado com um aviso claro."""

        # Arrange
        registry = FetcherFamilyRegistry([_family(FAMILY_A)])

        # Act / Assert
        with pytest.raises(UnknownFetcherError, match=UNKNOWN_FETCHER):
            registry.resolve(UNKNOWN_FETCHER)

    def test_two_families_with_the_same_name_are_refused(self) -> None:
        """Duas famílias com o mesmo nome não podem ser cadastradas."""

        # Arrange
        families = [_family(FAMILY_A), _family(FAMILY_A)]

        # Act / Assert
        with pytest.raises(ValueError, match="Duplicated fetcher family"):
            FetcherFamilyRegistry(families)

    def test_empty_registry_knows_no_fetcher(self) -> None:
        """Sem nenhuma família cadastrada, todo parceiro é desconhecido."""

        # Arrange
        registry = FetcherFamilyRegistry([])

        # Act / Assert
        with pytest.raises(UnknownFetcherError):
            registry.resolve(FAMILY_A)


class TestBuildFamilyRegistry:
    """Composition of the registry with the providers of the technical test."""

    def test_default_factories_are_the_two_providers(self) -> None:
        """A primeira entrega tem exatamente os dois provedores do teste técnico."""

        # Arrange / Act
        factories = FAMILY_FACTORIES

        # Assert
        assert factories == (ProviderAFamily, ProviderBFamily)

    def test_both_providers_are_registered_by_default(
        self, http_client_factory: ClientFactory
    ) -> None:
        """Por padrão o registro conhece o Provedor A e o Provedor B."""

        # Arrange
        client = http_client_factory(HttpScript(json_response("{}")))

        # Act
        registry = build_family_registry(client)

        # Assert
        assert isinstance(registry.resolve(FAMILY_A), ProviderAFamily)
        assert isinstance(registry.resolve(FAMILY_B), ProviderBFamily)

    def test_custom_factories_replace_the_providers(
        self, http_client_factory: ClientFactory
    ) -> None:
        """Quando outras fábricas são informadas, só elas ficam cadastradas, com o mesmo transporte."""

        # Arrange
        client = http_client_factory(HttpScript(json_response("{}")))
        received: list[ProviderTransport] = []

        def factory(transport: ProviderTransport) -> FakeFamily:
            received.append(transport)

            return _family("outro")

        # Act
        registry = build_family_registry(client, [factory])

        # Assert
        assert registry.resolve("outro").name == "outro"
        assert len(received) == 1
        with pytest.raises(UnknownFetcherError):
            registry.resolve(FAMILY_A)
