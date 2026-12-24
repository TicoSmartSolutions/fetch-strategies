"""Tests of ``core.resilience.attempts``."""

import pytest

from core.contracts.errors import ProviderUnavailableError
from core.domain.responses import ProviderReply
from core.resilience.attempts import AttemptRecorder, with_attempt_recording
from tests.support import FAMILY_A, NOW, FakeClock, make_debts_reply, make_response

HTTP_UNAVAILABLE = 503


@pytest.fixture
def recorder(clock: FakeClock) -> AttemptRecorder:
    """Empty recorder of the fetcher A."""

    return AttemptRecorder(FAMILY_A, clock)


class TestAttemptRecorder:
    """What really happened in the attempts of one fetcher."""

    def test_new_recorder_has_no_attempt(self, recorder: AttemptRecorder) -> None:
        """Antes de qualquer chamada ao parceiro, não há tentativa, erro nem resposta."""

        # Arrange / Act
        state = (recorder.attempts, recorder.last_error, recorder.raw_responses)

        # Assert
        assert state == (0, None, [])

    def test_attempts_are_numbered_from_one(self, recorder: AttemptRecorder) -> None:
        """Cada chamada ao parceiro conta uma tentativa, começando da primeira."""

        # Arrange / Act
        numbers = [recorder.start_attempt(), recorder.start_attempt()]

        # Assert
        assert numbers == [1, 2]
        assert recorder.attempts == 2

    def test_new_attempt_forgets_the_error_of_the_previous_one(
        self, recorder: AttemptRecorder
    ) -> None:
        """Quando uma nova tentativa começa, o erro da anterior deixa de ser o último erro."""

        # Arrange
        first = recorder.start_attempt()
        recorder.record_failure(first, RuntimeError("x"))

        # Act
        recorder.start_attempt()

        # Assert
        assert recorder.last_error is None

    def test_reply_is_stored_with_the_instant_it_was_received(
        self, recorder: AttemptRecorder
    ) -> None:
        """A resposta do parceiro é guardada com o instante em que chegou."""

        # Arrange
        raw = make_response(body="corpo", status_code=200)
        attempt = recorder.start_attempt()

        # Act
        recorder.record_reply(attempt, raw)

        # Assert
        (stored,) = recorder.raw_responses
        assert (stored.fetcher, stored.attempt, stored.status_code, stored.body) == (
            FAMILY_A,
            1,
            200,
            "corpo",
        )
        assert (stored.content_type, stored.received_at) == (raw.content_type, NOW)

    def test_failure_with_an_answer_stores_the_error_and_the_answer(
        self, recorder: AttemptRecorder
    ) -> None:
        """Quando o parceiro respondeu com erro, ficam guardados o erro e a resposta recebida."""

        # Arrange
        error = ProviderUnavailableError(
            "x", raw_response=make_response(status_code=HTTP_UNAVAILABLE)
        )
        attempt = recorder.start_attempt()

        # Act
        recorder.record_failure(attempt, error)

        # Assert
        assert recorder.last_error is error
        assert [item.status_code for item in recorder.raw_responses] == [HTTP_UNAVAILABLE]

    def test_failure_without_an_answer_stores_only_the_error(
        self, recorder: AttemptRecorder
    ) -> None:
        """Quando o parceiro nem respondeu, só o erro fica guardado."""

        # Arrange
        error = RuntimeError("fora")
        attempt = recorder.start_attempt()

        # Act
        recorder.record_failure(attempt, error)

        # Assert
        assert recorder.last_error is error
        assert recorder.raw_responses == []

    def test_listed_answers_are_a_copy(self, recorder: AttemptRecorder) -> None:
        """Mexer na lista de respostas devolvida não altera o que o registro guardou."""

        # Arrange
        recorder.record_reply(recorder.start_attempt(), make_response())

        # Act
        recorder.raw_responses.clear()

        # Assert
        assert len(recorder.raw_responses) == 1


class TestWithAttemptRecording:
    """Decorator that reports each call to the recorder."""

    async def test_successful_call_records_the_attempt_and_the_answer(
        self, recorder: AttemptRecorder
    ) -> None:
        """Uma chamada que deu certo conta uma tentativa e guarda a resposta do parceiro."""

        # Arrange
        reply = make_debts_reply()

        @with_attempt_recording(recorder)
        async def call() -> ProviderReply:
            return reply

        # Act
        result = await call()

        # Assert
        assert result is reply
        assert recorder.attempts == 1
        assert len(recorder.raw_responses) == 1
        assert recorder.last_error is None

    async def test_failed_call_records_the_error_and_raises_it_again(
        self, recorder: AttemptRecorder
    ) -> None:
        """Uma chamada que falhou conta a tentativa, guarda o erro e o repassa para quem chamou."""

        # Arrange
        error = ProviderUnavailableError("x", raw_response=make_response(status_code=503))

        @with_attempt_recording(recorder)
        async def call() -> ProviderReply:
            raise error

        # Act
        with pytest.raises(ProviderUnavailableError) as raised:
            await call()

        # Assert
        assert raised.value is error
        assert recorder.attempts == 1
        assert recorder.last_error is error
        assert len(recorder.raw_responses) == 1
