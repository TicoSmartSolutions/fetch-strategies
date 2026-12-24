"""Turns a raw provider answer into a normalized reply, or into ``INVALID_RESPONSE``."""

from collections.abc import Callable

from vehicle_debts_common.plate import normalize_plate

from core.contracts.errors import InvalidProviderResponseError
from core.domain.responses import ProviderReply, ProviderResponse


def ensure_same_plate(requested: str, received: str | None) -> None:
    """Rejects an answer about another vehicle (its debts must never be attributed to this one).

    Raises:
        ValueError: If the provider echoed no plate or a different one. The plate is not in
            the message (personal data).
    """

    if received is None or normalize_plate(received) != normalize_plate(requested):
        raise ValueError("The provider answered about a different plate.")


def normalize_reply[PayloadT](
    raw: ProviderResponse, parse: Callable[[str], PayloadT]
) -> ProviderReply[PayloadT]:
    """Parses the body of a successful HTTP answer into the single format.

    Args:
        raw: The answer received (kept in the reply and in the error, for audit).
        parse: Provider-specific parser. It must raise ``ValueError`` (Pydantic's
            ``ValidationError`` and ``MalformedXmlError`` are ones) when the body is malformed,
            incomplete or carries a value the platform does not know (for example a new debt
            type): an unknown value is never dropped silently.

    Returns:
        The normalized payload with its raw answer.

    Raises:
        InvalidProviderResponseError: If the parser rejects the body. The message has no body
            data (the raw answer travels in ``raw_response``).
    """

    try:
        payload = parse(raw.body)
    except ValueError as error:
        raise InvalidProviderResponseError(
            "The provider answer is not in the expected format.", raw_response=raw
        ) from error

    return ProviderReply(payload=payload, raw=raw)
