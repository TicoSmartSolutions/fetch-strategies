"""Tests of the provider families (Abstract Factory) through the ``FetcherFamily`` abstraction."""

import pytest
from vehicle_debts_common.contracts.enums import BillStatus

from core.contracts.providers import BillIssuer, DebtQuery, FetcherFamily
from providers.provider_a import FAMILY_NAME as FAMILY_A_NAME
from providers.provider_a import ProviderAFamily
from providers.provider_b import FAMILY_NAME as FAMILY_B_NAME
from providers.provider_b import ProviderBFamily
from providers.transport import ProviderTransport
from tests.conftest import ClientFactory
from tests.support import (
    FAMILY_A,
    FAMILY_B,
    PLATE,
    HttpScript,
    json_response,
    make_bill_debt,
    make_debts,
    provider_a_bill_body,
    provider_a_debts_body,
    provider_b_bill_body,
    provider_b_debts_body,
    xml_response,
)

FAMILIES = [
    pytest.param(ProviderAFamily, FAMILY_A, id="provedor-a"),
    pytest.param(ProviderBFamily, FAMILY_B, id="provedor-b"),
]


def _family(
    family_class: type[ProviderAFamily] | type[ProviderBFamily],
    factory: ClientFactory,
    script: HttpScript,
) -> FetcherFamily:
    """Builds the family over the scripted HTTP answers."""

    return family_class(ProviderTransport(factory(script)))


class TestFamilyIdentity:
    """Name that the orchestrator uses to refer to the family."""

    def test_names_are_the_ones_the_orchestrator_returns(self) -> None:
        """Os nomes das famílias são os mesmos que o orquestrador devolve ao escolher o parceiro."""

        # Arrange / Act / Assert
        assert (FAMILY_A_NAME, FAMILY_B_NAME) == (FAMILY_A, FAMILY_B)

    @pytest.mark.parametrize(("family_class", "name"), FAMILIES)
    def test_family_reports_its_own_name(
        self,
        http_client_factory: ClientFactory,
        family_class: type[ProviderAFamily] | type[ProviderBFamily],
        name: str,
    ) -> None:
        """Cada família se identifica pelo nome do seu parceiro."""

        # Arrange
        family = _family(family_class, http_client_factory, HttpScript(json_response("")))

        # Act
        reported = family.name

        # Assert
        assert reported == name


class TestFamilyCapabilities:
    """The two capabilities of each family."""

    @pytest.mark.parametrize(("family_class", "name"), FAMILIES)
    def test_family_creates_a_debt_query_and_a_bill_issuer(
        self,
        http_client_factory: ClientFactory,
        family_class: type[ProviderAFamily] | type[ProviderBFamily],
        name: str,
    ) -> None:
        """Cada família sabe criar tanto a consulta de dívidas quanto a emissão de boleto."""

        # Arrange
        family = _family(family_class, http_client_factory, HttpScript(json_response("")))

        # Act
        query = family.create_debt_query()
        issuer = family.create_bill_issuer()

        # Assert
        assert isinstance(query, DebtQuery)
        assert isinstance(issuer, BillIssuer)

    async def test_both_providers_give_the_same_debts_in_the_single_format(
        self, http_client_factory: ClientFactory
    ) -> None:
        """Os dois parceiros, um em JSON e outro em XML, entregam as mesmas dívidas no mesmo formato."""

        # Arrange
        family_a = _family(
            ProviderAFamily, http_client_factory, HttpScript(json_response(provider_a_debts_body()))
        )
        family_b = _family(
            ProviderBFamily, http_client_factory, HttpScript(xml_response(provider_b_debts_body()))
        )

        # Act
        reply_a = await family_a.create_debt_query().query(PLATE)
        reply_b = await family_b.create_debt_query().query(PLATE)

        # Assert
        assert reply_a.payload == reply_b.payload == make_debts()

    async def test_both_providers_give_the_same_bill_in_the_single_format(
        self, http_client_factory: ClientFactory
    ) -> None:
        """Os dois parceiros entregam o mesmo boleto emitido, com o mesmo valor e código de barras."""

        # Arrange
        family_a = _family(
            ProviderAFamily, http_client_factory, HttpScript(json_response(provider_a_bill_body()))
        )
        family_b = _family(
            ProviderBFamily, http_client_factory, HttpScript(xml_response(provider_b_bill_body()))
        )

        # Act
        reply_a = await family_a.create_bill_issuer().issue(PLATE, make_bill_debt())
        reply_b = await family_b.create_bill_issuer().issue(PLATE, make_bill_debt())

        # Assert
        assert reply_a.payload == reply_b.payload
        assert reply_a.payload.status is BillStatus.ISSUED
