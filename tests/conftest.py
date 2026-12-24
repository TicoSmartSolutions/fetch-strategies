"""Fixtures shared by the tests."""

from collections.abc import AsyncIterator, Awaitable, Callable

import httpx
import pytest
from vehicle_debts_common.http import build_http_client
from vehicle_debts_common.messaging.memory import InMemoryMessageBus

from tests.support import PROVIDERS_URL, FakeClock, FakeMonotonic

type Handler = Callable[[httpx.Request], httpx.Response | Awaitable[httpx.Response]]
type ClientFactory = Callable[..., httpx.AsyncClient]


@pytest.fixture
def clock() -> FakeClock:
    """Clock fixed at the reference instant."""

    return FakeClock()


@pytest.fixture
def monotonic() -> FakeMonotonic:
    """Monotonic clock controlled by the test."""

    return FakeMonotonic()


@pytest.fixture
def bus() -> InMemoryMessageBus:
    """In-memory message bus."""

    return InMemoryMessageBus()


@pytest.fixture
async def http_client_factory() -> AsyncIterator[ClientFactory]:
    """Builds HTTP clients over ``httpx.MockTransport`` and closes them at the end."""

    clients: list[httpx.AsyncClient] = []

    def factory(handler: Handler, base_url: str = PROVIDERS_URL) -> httpx.AsyncClient:
        client = build_http_client(base_url=base_url, transport=httpx.MockTransport(handler))
        clients.append(client)

        return client

    yield factory

    for client in clients:
        await client.aclose()
