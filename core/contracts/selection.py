"""Port to ask ``fetcher-orchestrator-api`` which fetcher to run."""

from typing import Protocol

from vehicle_debts_common.contracts.fetchers import (
    FetcherSelectionRequest,
    FetcherSelectionResponse,
)


class FetcherSelector(Protocol):
    """Chooses the next fetcher for a reference."""

    async def select(self, request: FetcherSelectionRequest) -> FetcherSelectionResponse | None:
        """Returns the next fetcher with its timeout, rate limit and retry policy.

        Returns:
            The selection, or ``None`` when no fetcher is available (HTTP 204).

        Raises:
            OrchestratorUnavailableError: If the orchestrator cannot answer.
        """
        ...
