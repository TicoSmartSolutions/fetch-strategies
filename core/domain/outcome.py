"""Final result of a workflow run, handed to the worker to build the ``completed`` event."""

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum

from vehicle_debts_common.contracts.events import RawResponse


class FailureReason(StrEnum):
    """Why a workflow ended without a successful fetcher (for logs and the worker)."""

    ORCHESTRATOR_UNAVAILABLE = "ORCHESTRATOR_UNAVAILABLE"
    NO_FETCHER_AVAILABLE = "NO_FETCHER_AVAILABLE"
    DEADLINE_EXCEEDED = "DEADLINE_EXCEEDED"


@dataclass(frozen=True, slots=True)
class FetchOutcome[PayloadT]:
    """Outcome of a workflow run.

    Attributes:
        success: Whether a fetcher answered with a valid reply.
        payload: Normalized result of the successful fetcher (``None`` on failure).
        fetcher: Fetcher that answered (``None`` on failure).
        family: Family of that fetcher (``None`` on failure).
        responded_at: Instant the successful provider answered (``None`` on failure).
        failure_reason: Set only when ``success`` is false.
        raw_responses: Every raw answer received in every attempt of every fetcher, including the
            failed ones.
    """

    success: bool
    payload: PayloadT | None = None
    fetcher: str | None = None
    family: str | None = None
    responded_at: datetime | None = None
    failure_reason: FailureReason | None = None
    raw_responses: tuple[RawResponse, ...] = field(default_factory=tuple)
