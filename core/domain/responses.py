"""Provider reply objects returned by the adapters."""

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ProviderResponse:
    """Raw HTTP answer of a provider, kept for audit (one per attempt).

    The timestamp is added by the workflow when the call returns, so adapters only report what
    they received.
    """

    status_code: int
    content_type: str
    body: str


@dataclass(frozen=True, slots=True)
class ProviderReply[PayloadT]:
    """Normalized payload of a call plus the raw response it came from."""

    payload: PayloadT
    raw: ProviderResponse
