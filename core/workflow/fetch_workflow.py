"""Template Method of the fetch workflow, shared by the debt search and the bill.

Fixed steps: ask the orchestrator for a fetcher → take the pod share of the rate limit → call the
provider with timeout and retry (every attempt takes a window slot) → publish ``fetcher.results`` →
return on success, or ask for the next fetcher until the list ends or the deadline passes.

The workflow never names a concrete provider: it only knows the ports of ``core.contracts``.
Subclasses fill the variable steps (``category``, ``_required_family`` and ``_execute``).
"""

import logging
import time
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import partial

from vehicle_debts_common.clock import Clock
from vehicle_debts_common.contracts.enums import FetcherCategory, FetcherErrorType
from vehicle_debts_common.contracts.events import RawResponse
from vehicle_debts_common.contracts.fetchers import (
    FetcherSelectionRequest,
    FetcherSelectionResponse,
)
from vehicle_debts_common.logging import log_context

from core.contracts.errors import OrchestratorUnavailableError, UnknownFetcherError
from core.contracts.providers import FamilyRegistry, FetcherFamily
from core.contracts.selection import FetcherSelector
from core.domain.outcome import FailureReason, FetchOutcome
from core.domain.requests import FetchRequest
from core.domain.responses import ProviderReply
from core.resilience.attempts import AttemptRecorder
from core.resilience.classification import classify_error
from core.resilience.rate_limit import RateLimitedError, RateLimiterRegistry
from core.resilience.stack import guard_provider_call
from core.workflow.result_publisher import FetcherResultPublisher

DEFAULT_DEADLINE_SECONDS = 30.0  # Same default as the search deadline of debts-search-api.
_MILLISECONDS_PER_SECOND = 1000

_logger = logging.getLogger(__name__)


@dataclass(slots=True)
class _RunState:
    """Mutable state of one run: fetchers already tried, raw answers and the deadline."""

    deadline: float
    tried: list[str] = field(default_factory=list)
    raw_responses: list[RawResponse] = field(default_factory=list)


class FetchWorkflow[RequestT: FetchRequest, PayloadT](ABC):
    """Runs one fetch (debt search or bill) with fallback between the fetchers."""

    def __init__(
        self,
        *,
        selector: FetcherSelector,
        registry: FamilyRegistry,
        rate_limiters: RateLimiterRegistry,
        result_publisher: FetcherResultPublisher,
        clock: Clock,
        deadline_seconds: float = DEFAULT_DEADLINE_SECONDS,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        """Creates the workflow with its collaborators (all replaceable by fakes in tests).

        Args:
            selector: Orchestrator port that chooses the next fetcher.
            registry: Resolves the family of the chosen fetcher.
            rate_limiters: Sliding windows of this pod, one per fetcher.
            result_publisher: Publishes ``fetcher.results``.
            clock: Source of the ``received_at`` of the raw responses.
            deadline_seconds: Time after which no new fetcher is started.
            monotonic: Monotonic clock in seconds (replaceable in tests).

        Raises:
            ValueError: If the deadline is not greater than zero.
        """

        if deadline_seconds <= 0:
            raise ValueError("deadline_seconds must be greater than zero.")

        self._selector = selector
        self._registry = registry
        self._rate_limiters = rate_limiters
        self._result_publisher = result_publisher
        self._clock = clock
        self._deadline_seconds = deadline_seconds
        self._monotonic = monotonic

    @property
    @abstractmethod
    def category(self) -> FetcherCategory:
        """Fetcher category sent to the orchestrator and published in ``fetcher.results``."""

    async def run(self, request: RequestT) -> FetchOutcome[PayloadT]:
        """Template method: runs the fetchers in the order of the orchestrator until one works.

        It never raises for a provider or orchestrator failure: it returns a failed outcome with
        the reason and every raw answer received, so the worker can always publish ``completed``.
        """

        state = _RunState(deadline=self._monotonic() + self._deadline_seconds)
        with log_context(protocol_id=request.protocol_id):
            return await self._run_until_done(request, state)

    @abstractmethod
    def _required_family(self, request: RequestT) -> str | None:
        """Family the fetcher must belong to (the bill uses the one of the search), or ``None``."""

    @abstractmethod
    async def _execute(self, family: FetcherFamily, request: RequestT) -> ProviderReply[PayloadT]:
        """Runs the provider capability of the family (query or bill) for the request."""

    async def _run_until_done(self, request: RequestT, state: _RunState) -> FetchOutcome[PayloadT]:
        """Asks for fetchers until one succeeds, the list ends or the deadline passes."""

        while True:
            if self._monotonic() >= state.deadline:
                _logger.warning("deadline reached before a fetcher succeeded")
                return self._failed(state, FailureReason.DEADLINE_EXCEEDED)

            try:
                selection = await self._selector.select(self._selection_request(request, state))
            except OrchestratorUnavailableError:
                _logger.error("the orchestrator is unavailable; ending the run as failed")
                return self._failed(state, FailureReason.ORCHESTRATOR_UNAVAILABLE)

            # A repeated fetcher means the orchestrator ignored `tried`; stop instead of looping.
            if selection is None or selection.fetcher in state.tried:
                _logger.warning("no more fetchers available")
                return self._failed(state, FailureReason.NO_FETCHER_AVAILABLE)

            state.tried.append(selection.fetcher)
            outcome = await self._run_fetcher(request, selection, state)
            if outcome is not None:
                return outcome

    def _selection_request(self, request: RequestT, state: _RunState) -> FetcherSelectionRequest:
        """Builds the orchestrator request with the fetchers already tried."""

        return FetcherSelectionRequest(
            category=self.category,
            family=self._required_family(request),
            tried=list(state.tried),
        )

    async def _run_fetcher(
        self, request: RequestT, selection: FetcherSelectionResponse, state: _RunState
    ) -> FetchOutcome[PayloadT] | None:
        """Runs one selected fetcher. Returns the outcome on success, ``None`` to try the next."""

        with log_context(fetcher=selection.fetcher):
            family = self._resolve_family(selection)
            if family is None:
                return None

            recorder = AttemptRecorder(selection.fetcher, self._clock)
            guarded = guard_provider_call(
                partial(self._execute, family, request),
                selection=selection,
                quota=self._rate_limiters.bucket_for(
                    selection.fetcher, selection.rate_limit_per_minute
                ),
                recorder=recorder,
                operation=f"fetcher.{self.category.value}",
            )

            started = self._monotonic()
            reply: ProviderReply[PayloadT] | None = None
            error: Exception | None = None
            try:
                reply = await guarded()
            except Exception as raised:
                error = self._provider_error(raised, recorder)

            state.raw_responses.extend(recorder.raw_responses)
            if reply is None and error is None:
                _logger.info("rate limit exhausted in this pod; skipping to the next fetcher")
                return None

            duration_ms = round((self._monotonic() - started) * _MILLISECONDS_PER_SECOND)
            error_type = None if error is None else classify_error(error)
            await self._publish_result(request, selection, recorder, duration_ms, error_type)

            if reply is None:
                _logger.warning(
                    "fetcher failed; asking the orchestrator for the next one",
                    extra={"error_type": error_type, "attempts": recorder.attempts},
                )
                return None

            return self._succeeded(reply, selection, recorder, state)

    def _resolve_family(self, selection: FetcherSelectionResponse) -> FetcherFamily | None:
        """Finds the family of the fetcher; an unknown fetcher is skipped (no provider call)."""

        try:
            return self._registry.resolve(selection.fetcher)
        except UnknownFetcherError:
            _logger.error("the selected fetcher has no registered family; skipping it")
            return None

    @staticmethod
    def _provider_error(raised: Exception, recorder: AttemptRecorder) -> Exception | None:
        """Returns the real failure of the call, or ``None`` when it was skipped by the rate limit.

        If the bucket ran dry on a retry, the failure of the previous attempt is the real one.
        """

        if isinstance(raised, RateLimitedError):
            return recorder.last_error

        return raised

    async def _publish_result(
        self,
        request: RequestT,
        selection: FetcherSelectionResponse,
        recorder: AttemptRecorder,
        duration_ms: int,
        error_type: FetcherErrorType | None,
    ) -> None:
        """Publishes ``fetcher.results`` for a call that reached the provider."""

        await self._result_publisher.publish(
            fetcher=selection.fetcher,
            category=self.category,
            reference_id=request.reference_id,
            protocol_id=request.protocol_id,
            duration_ms=duration_ms,
            attempts=max(1, recorder.attempts),
            error_type=error_type,
        )

    @staticmethod
    def _succeeded(
        reply: ProviderReply[PayloadT],
        selection: FetcherSelectionResponse,
        recorder: AttemptRecorder,
        state: _RunState,
    ) -> FetchOutcome[PayloadT]:
        """Builds the successful outcome; the last raw answer of the fetcher is the success."""

        return FetchOutcome(
            success=True,
            payload=reply.payload,
            fetcher=selection.fetcher,
            family=selection.family,
            responded_at=recorder.raw_responses[-1].received_at,
            raw_responses=tuple(state.raw_responses),
        )

    @staticmethod
    def _failed(state: _RunState, reason: FailureReason) -> FetchOutcome[PayloadT]:
        """Builds the failed outcome with every raw answer collected so far."""

        return FetchOutcome(
            success=False,
            failure_reason=reason,
            raw_responses=tuple(state.raw_responses),
        )
