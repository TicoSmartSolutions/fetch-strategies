"""Shared constants, fakes and builders of the tests (no network, no broker, no real clock)."""

import asyncio
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal

import httpx
from vehicle_debts_common.contracts.enums import BillStatus, DebtType
from vehicle_debts_common.contracts.events import BillDebt
from vehicle_debts_common.contracts.fetchers import (
    FetcherSelectionRequest,
    FetcherSelectionResponse,
    RetryPolicy,
)

from core.domain.debt import Debt, IssuedBill
from core.domain.responses import ProviderReply, ProviderResponse

PLATE = "ABC1D23"
PROTOCOL_ID = "protocol-1"
SEARCH_ID = "search-1"
REQUEST_ID = "request-1"
ORDER_ID = "order-1"
ITEM_ID = "item-1"
FAMILY_A = "provider_a"
FAMILY_B = "provider_b"
PROVIDERS_URL = "http://providers.test"
ORCHESTRATOR_URL = "http://orchestrator.test"
NOW = datetime(2024, 5, 10, 12, 0, tzinfo=UTC)
IPVA_AMOUNT = Decimal("1500.00")
IPVA_DUE_DATE = date(2024, 1, 10)
MULTA_AMOUNT = Decimal("300.50")
MULTA_DUE_DATE = date(2024, 2, 15)
BARCODE = "34191790010104351004791020150008291070026000"
CHANGED_AMOUNT = Decimal("1650.00")
JSON_CONTENT_TYPE = "application/json"
XML_CONTENT_TYPE = "application/xml"

DEFAULT_TIMEOUT_MS = 1000
DEFAULT_RATE_LIMIT = 120
DEFAULT_MAX_ATTEMPTS = 2
SHORT_TIMEOUT_MS = 20
LONG_SLEEP_SECONDS = 5.0
MONOTONIC_START = 1000.0


@dataclass(frozen=True, slots=True)
class Slow:
    """A provider call that takes ``seconds`` before it would answer."""

    seconds: float


type ProviderCallStep = ProviderReply | Exception | Slow
type HttpStep = httpx.Response | Exception


class FakeClock:
    """``Clock`` with a fixed instant."""

    def __init__(self, instant: datetime = NOW) -> None:
        """Creates the clock at ``instant``."""

        self._instant = instant

    def now(self) -> datetime:
        """Returns the fixed instant."""

        return self._instant

    def today(self) -> date:
        """Returns the date of the fixed instant."""

        return self._instant.date()


class FakeMonotonic:
    """Monotonic clock in seconds that only moves when the test says so."""

    def __init__(self, start: float = MONOTONIC_START) -> None:
        """Creates the clock at ``start``."""

        self.current = start

    def __call__(self) -> float:
        """Returns the current reading."""

        return self.current

    def advance(self, seconds: float) -> None:
        """Moves the clock forward."""

        self.current += seconds


class ScriptedSelector:
    """``FetcherSelector`` that replays a script and records the requests it received."""

    def __init__(self, *steps: FetcherSelectionResponse | Exception | None) -> None:
        """Creates the selector; each step is an answer, ``None`` (204) or an error to raise."""

        self._steps = deque(steps)
        self.requests: list[FetcherSelectionRequest] = []

    async def select(self, request: FetcherSelectionRequest) -> FetcherSelectionResponse | None:
        """Returns the next scripted step."""

        self.requests.append(request)
        step = self._steps.popleft()
        if isinstance(step, Exception):
            raise step

        return step


class ScriptedProvider:
    """Fake ``DebtQuery`` and ``BillIssuer`` that replay a script of replies and failures."""

    def __init__(self, *steps: ProviderCallStep, on_call: Callable[[], None] | None = None) -> None:
        """Creates the provider.

        Args:
            steps: Reply to return, error to raise or ``Slow`` to wait (until a timeout cancels).
            on_call: Hook run at the start of every call (for example to move a fake clock).
        """

        self._steps = deque(steps)
        self._on_call = on_call
        self.plates: list[str] = []
        self.debts: list[BillDebt] = []

    @property
    def calls(self) -> int:
        """Number of calls received."""

        return len(self.plates)

    async def query(self, plate: str) -> ProviderReply[list[Debt]]:
        """Plays the next step as a debt query."""

        self.plates.append(plate)

        return await self._play()

    async def issue(self, plate: str, debt: BillDebt) -> ProviderReply[IssuedBill]:
        """Plays the next step as a bill request."""

        self.plates.append(plate)
        self.debts.append(debt)

        return await self._play()

    async def _play(self) -> ProviderReply:
        """Runs the next step."""

        if self._on_call is not None:
            self._on_call()

        step = self._steps.popleft()
        if isinstance(step, Slow):
            await asyncio.sleep(step.seconds)
            raise AssertionError("The call should have been cancelled by the timeout.")

        if isinstance(step, Exception):
            raise step

        return step


class FakeFamily:
    """``FetcherFamily`` whose capabilities are the same scripted provider."""

    def __init__(self, name: str, provider: ScriptedProvider) -> None:
        """Creates the family."""

        self._name = name
        self.provider = provider

    @property
    def name(self) -> str:
        """Family identifier."""

        return self._name

    def create_debt_query(self) -> ScriptedProvider:
        """Returns the scripted provider."""

        return self.provider

    def create_bill_issuer(self) -> ScriptedProvider:
        """Returns the scripted provider."""

        return self.provider


class HttpScript:
    """Handler of ``httpx.MockTransport`` that replays responses or errors, in order.

    The last step is repeated when the script runs out.
    """

    def __init__(self, *steps: HttpStep) -> None:
        """Creates the script."""

        self._steps = deque(steps)
        self.requests: list[httpx.Request] = []

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        """Records the request and plays the next step."""

        self.requests.append(request)
        step = self._steps.popleft() if len(self._steps) > 1 else self._steps[0]
        if isinstance(step, Exception):
            raise step

        return step


def make_selection(
    fetcher: str = FAMILY_A,
    *,
    family: str | None = None,
    timeout_ms: int = DEFAULT_TIMEOUT_MS,
    rate_limit_per_minute: int = DEFAULT_RATE_LIMIT,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
) -> FetcherSelectionResponse:
    """Builds a selection of the orchestrator with a retry policy that never sleeps."""

    return FetcherSelectionResponse(
        fetcher=fetcher,
        family=family or fetcher,
        timeout_ms=timeout_ms,
        rate_limit_per_minute=rate_limit_per_minute,
        retry=RetryPolicy(
            max_attempts=max_attempts, backoff_base_ms=0, backoff_max_ms=0, jitter_ms=0
        ),
    )


def make_response(
    body: str = "{}", status_code: int = 200, content_type: str = JSON_CONTENT_TYPE
) -> ProviderResponse:
    """Builds the raw answer of a provider."""

    return ProviderResponse(status_code=status_code, content_type=content_type, body=body)


def make_debts() -> list[Debt]:
    """Builds the two debts of the acceptance scenario (IPVA and MULTA)."""

    return [
        Debt(type=DebtType.IPVA, original_amount=IPVA_AMOUNT, due_date=IPVA_DUE_DATE),
        Debt(type=DebtType.MULTA, original_amount=MULTA_AMOUNT, due_date=MULTA_DUE_DATE),
    ]


def make_debts_reply() -> ProviderReply[list[Debt]]:
    """Builds a successful debts reply."""

    return ProviderReply(payload=make_debts(), raw=make_response())


def make_bill_debt() -> BillDebt:
    """Builds the debt a bill is requested for."""

    return BillDebt(type=DebtType.IPVA, original_amount=IPVA_AMOUNT, due_date=IPVA_DUE_DATE)


def make_bill_reply(status: BillStatus = BillStatus.ISSUED) -> ProviderReply[IssuedBill]:
    """Builds a bill reply of the given status."""

    if status is BillStatus.ISSUED:
        bill = IssuedBill(status=status, barcode=BARCODE, amount=IPVA_AMOUNT)
    elif status is BillStatus.AMOUNT_CHANGED:
        bill = IssuedBill(status=status, amount=CHANGED_AMOUNT)
    else:
        bill = IssuedBill(status=status)

    return ProviderReply(payload=bill, raw=make_response())


def json_response(body: str, status_code: int = 200) -> httpx.Response:
    """Builds an HTTP answer in JSON."""

    return httpx.Response(
        status_code, content=body.encode(), headers={"content-type": JSON_CONTENT_TYPE}
    )


def xml_response(body: str, status_code: int = 200) -> httpx.Response:
    """Builds an HTTP answer in XML."""

    return httpx.Response(
        status_code, content=body.encode(), headers={"content-type": XML_CONTENT_TYPE}
    )


def provider_a_debts_body(plate: str = PLATE) -> str:
    """JSON answer of Provider A with the IPVA and the MULTA of the acceptance scenario."""

    return (
        f'{{"vehicle": "{plate}", "debts": ['
        '{"type": "IPVA", "amount": 1500.00, "due_date": "2024-01-10"}, '
        '{"type": "MULTA", "amount": 300.50, "due_date": "2024-02-15"}]}'
    )


def provider_b_debts_body(plate: str = PLATE) -> str:
    """XML answer of Provider B with the same debts as ``provider_a_debts_body``."""

    return (
        f"<response><plate>{plate}</plate><debts>"
        "<debt><category>IPVA</category><value>1500.00</value>"
        "<expiration>2024-01-10</expiration></debt>"
        "<debt><category>MULTA</category><value>300.50</value>"
        "<expiration>2024-02-15</expiration></debt>"
        "</debts></response>"
    )


def provider_a_bill_body(
    status: BillStatus = BillStatus.ISSUED,
    *,
    plate: str = PLATE,
    barcode: str | None = BARCODE,
    amount: str | None = "1500.00",
) -> str:
    """JSON bill answer of Provider A (``null`` for the missing fields)."""

    barcode_json = "null" if barcode is None else f'"{barcode}"'
    amount_json = "null" if amount is None else amount

    return (
        f'{{"plate": "{plate}", "status": "{status.value}", '
        f'"barcode": {barcode_json}, "amount": {amount_json}}}'
    )


def provider_b_bill_body(
    status: BillStatus = BillStatus.ISSUED,
    *,
    plate: str = PLATE,
    barcode: str | None = BARCODE,
    amount: str | None = "1500.00",
) -> str:
    """XML bill answer of Provider B (the element is absent for the missing fields)."""

    barcode_xml = "" if barcode is None else f"<barcode>{barcode}</barcode>"
    amount_xml = "" if amount is None else f"<value>{amount}</value>"

    return (
        f"<response><plate>{plate}</plate><status>{status.value}</status>"
        f"{barcode_xml}{amount_xml}</response>"
    )
