"""Tests of ``providers.reply``."""

import pytest

from core.contracts.errors import InvalidProviderResponseError
from providers.reply import ensure_same_plate, normalize_reply
from tests.support import PLATE, make_response

SECRET_BODY = "conteudo-com-dado-pessoal"


class TestEnsureSamePlate:
    """An answer about another vehicle is never accepted."""

    @pytest.mark.parametrize("received", [PLATE, "abc1d23", "ABC-1D23", " abc 1d23 "])
    def test_same_plate_in_any_format_is_accepted(self, received: str) -> None:
        """A mesma placa, escrita com hífen, espaços ou minúsculas, é aceita."""

        # Arrange / Act / Assert
        ensure_same_plate(PLATE, received)

    @pytest.mark.parametrize("received", [None, "XYZ9A87"])
    def test_missing_or_different_plate_is_refused_without_exposing_it(
        self, received: str | None
    ) -> None:
        """Se o parceiro não devolveu a placa ou devolveu outra, a resposta é recusada sem citá-la."""

        # Arrange / Act / Assert
        with pytest.raises(ValueError, match="different plate") as raised:
            ensure_same_plate(PLATE, received)

        assert PLATE not in str(raised.value)


class TestNormalizeReply:
    """Raw answer turned into a normalized reply."""

    def test_parsed_body_becomes_the_payload_next_to_the_raw_answer(self) -> None:
        """Uma resposta válida vira o resultado normalizado, guardando a resposta bruta."""

        # Arrange
        raw = make_response(body="1,2,3")

        # Act
        reply = normalize_reply(raw, lambda body: body.split(","))

        # Assert
        assert reply.payload == ["1", "2", "3"]
        assert reply.raw is raw

    def test_malformed_body_becomes_an_invalid_response_with_the_raw_answer(self) -> None:
        """Uma resposta fora do formato vira erro de resposta inválida, sem repetir o conteúdo."""

        # Arrange
        raw = make_response(body=SECRET_BODY)

        def parse(body: str) -> list[str]:
            raise ValueError(f"não consegui ler {body}")

        # Act
        with pytest.raises(InvalidProviderResponseError) as raised:
            normalize_reply(raw, parse)

        # Assert
        assert raised.value.raw_response is raw
        assert SECRET_BODY not in str(raised.value)
        assert isinstance(raised.value.__cause__, ValueError)

    def test_error_that_is_not_about_the_format_is_not_hidden(self) -> None:
        """Um erro de programação durante a leitura não é escondido como resposta inválida."""

        # Arrange
        def parse(body: str) -> list[str]:
            raise KeyError("bug")

        # Act / Assert
        with pytest.raises(KeyError):
            normalize_reply(make_response(), parse)
