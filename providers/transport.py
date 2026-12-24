"""HTTP transport shared by the provider adapters.

It sends one request and turns the outcome into a ``ProviderResponse`` or a ``FetcherError``, so
every adapter reports failures the same way. It has **no timeout and no retry of its own**: both
belong to the decorator stack of ``core.resilience`` (the client timeout is only a safety net).
"""

from collections.abc import Mapping
from typing import Final
from urllib.parse import quote

import httpx

from core.contracts.errors import (
    InvalidProviderResponseError,
    ProviderTimeoutError,
    ProviderUnavailableError,
)
from core.domain.responses import ProviderResponse

_HTTP_REQUEST_TIMEOUT: Final = 408
_HTTP_TOO_MANY_REQUESTS: Final = 429
_HTTP_SERVER_ERROR_START: Final = 500
_TRANSIENT_STATUS_CODES: Final = frozenset({_HTTP_REQUEST_TIMEOUT, _HTTP_TOO_MANY_REQUESTS})


def path_segment(value: str) -> str:
    """Escapes a value to be used as one URL path segment (no ``/`` or ``..`` escapes)."""

    return quote(value, safe="")


class ProviderTransport:
    """Sends the requests of the providers through a shared ``httpx.AsyncClient``."""

    def __init__(self, client: httpx.AsyncClient) -> None:
        """Creates the transport.

        Args:
            client: HTTP client whose base URL is the one of the providers service; the caller
                owns and closes it.
        """

        self._client = client

    async def get(self, path: str) -> ProviderResponse:
        """Sends a ``GET`` and returns the raw answer.

        Raises:
            ProviderTimeoutError: If the HTTP client timed out.
            ProviderUnavailableError: On network failure, 5xx, 408 or 429.
            InvalidProviderResponseError: On any other non-2xx answer.
        """

        return await self._send("GET", path)

    async def post(self, path: str, *, body: str, content_type: str) -> ProviderResponse:
        """Sends a ``POST`` with a text body and returns the raw answer.

        Raises:
            ProviderTimeoutError: If the HTTP client timed out.
            ProviderUnavailableError: On network failure, 5xx, 408 or 429.
            InvalidProviderResponseError: On any other non-2xx answer.
        """

        return await self._send(
            "POST", path, content=body.encode("utf-8"), headers={"Content-Type": content_type}
        )

    async def _send(
        self,
        method: str,
        path: str,
        *,
        content: bytes | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> ProviderResponse:
        """Sends the request and maps the answer; the status decides the error type."""

        try:
            response = await self._client.request(method, path, content=content, headers=headers)
        except httpx.TimeoutException as error:
            raise ProviderTimeoutError("The provider did not answer in time.") from error
        except httpx.TransportError as error:
            raise ProviderUnavailableError("The provider could not be reached.") from error
        except httpx.DecodingError as error:
            raise InvalidProviderResponseError("The provider body could not be decoded.") from error

        raw = ProviderResponse(
            status_code=response.status_code,
            content_type=response.headers.get("content-type", ""),
            body=response.text,
        )
        self._raise_for_status(raw)

        return raw

    @staticmethod
    def _raise_for_status(raw: ProviderResponse) -> None:
        """Raises the fetcher error of a failed status, keeping the raw answer for audit."""

        if 200 <= raw.status_code < 300:
            return

        message = f"The provider answered HTTP {raw.status_code}."
        is_transient = (
            raw.status_code >= _HTTP_SERVER_ERROR_START
            or raw.status_code in _TRANSIENT_STATUS_CODES
        )
        if is_transient:
            raise ProviderUnavailableError(message, raw_response=raw)

        raise InvalidProviderResponseError(message, raw_response=raw)
