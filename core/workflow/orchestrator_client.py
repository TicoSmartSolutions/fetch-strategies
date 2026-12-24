"""HTTP adapter of the ``FetcherSelector`` port for ``fetcher-orchestrator-api``."""

import httpx
from pydantic import ValidationError
from vehicle_debts_common.contracts.fetchers import (
    FetcherSelectionRequest,
    FetcherSelectionResponse,
)
from vehicle_debts_common.resilience import (
    CallTimeoutError,
    RetryPolicy,
    with_logging,
    with_retry,
    with_timeout,
)

from core.contracts.errors import OrchestratorUnavailableError
from core.resilience.classification import is_retryable_fetch_error

SELECTION_PATH = "/internal/v1/fetchers/selection"
SELECTION_TIMEOUT_SECONDS = 2.0
SELECTION_RETRY_POLICY = RetryPolicy(
    max_attempts=2, base_delay_seconds=0.2, max_delay_seconds=1.0, jitter_seconds=0.1
)
_HTTP_OK = 200
_HTTP_NO_CONTENT = 204


class OrchestratorClient:
    """Asks the orchestrator for the next fetcher (``POST /internal/v1/fetchers/selection``).

    The call has a timeout and a short retry (the selection only reads), so an orchestrator that
    is down or slow turns into ``OrchestratorUnavailableError`` quickly instead of hanging the
    search. Worst case: ``attempts * timeout + backoff`` (about 4.5 s).
    """

    def __init__(
        self,
        client: httpx.AsyncClient,
        *,
        timeout_seconds: float = SELECTION_TIMEOUT_SECONDS,
        retry_policy: RetryPolicy = SELECTION_RETRY_POLICY,
    ) -> None:
        """Creates the client.

        Args:
            client: HTTP client with the orchestrator base URL (``build_http_client``); the
                caller owns and closes it.
            timeout_seconds: Time limit of each attempt.
            retry_policy: Retry tuning.
        """

        timed = with_timeout(timeout_seconds)(self._post_selection)
        logged = with_logging("orchestrator.select")(timed)
        self._guarded_post = with_retry(retry_policy, retry_on=is_retryable_fetch_error)(logged)
        self._client = client

    async def select(self, request: FetcherSelectionRequest) -> FetcherSelectionResponse | None:
        """Returns the next fetcher, or ``None`` when no fetcher is available (204).

        Raises:
            OrchestratorUnavailableError: On timeout, network error, unexpected status or an
                invalid body, after the retries.
        """

        try:
            response = await self._guarded_post(request)
        except (httpx.HTTPError, CallTimeoutError) as error:
            raise OrchestratorUnavailableError("The orchestrator could not be reached.") from error

        return self._parse(response)

    async def _post_selection(self, request: FetcherSelectionRequest) -> httpx.Response:
        """Sends the request; 5xx and 429 raise ``httpx.HTTPStatusError`` (retryable)."""

        response = await self._client.post(SELECTION_PATH, json=request.to_data())
        if response.status_code not in {_HTTP_OK, _HTTP_NO_CONTENT}:
            response.raise_for_status()

        return response

    @staticmethod
    def _parse(response: httpx.Response) -> FetcherSelectionResponse | None:
        """Reads the answer: 204 is ``None``; 200 must carry a valid selection."""

        if response.status_code == _HTTP_NO_CONTENT:
            return None

        try:
            return FetcherSelectionResponse.model_validate_json(response.content)
        except ValidationError as error:
            raise OrchestratorUnavailableError(
                "The orchestrator answered an invalid body."
            ) from error
