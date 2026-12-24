"""Decorators of every provider call: timeout, retry with backoff and rate limit.

Timeout, retry and logging come from ``vehicle_debts_common.resilience``; this package adds the
provider rate limit, the conversion of the orchestrator policy and the stack assembly.
"""

from core.resilience.attempts import AttemptRecorder, with_attempt_recording
from core.resilience.classification import classify_error, is_retryable_fetch_error
from core.resilience.policy import to_retry_policy, to_timeout_seconds
from core.resilience.rate_limit import (
    FetcherQuota,
    RateLimitedError,
    RateLimiterRegistry,
    SlidingWindow,
    parse_replicas,
    with_rate_limit,
)
from core.resilience.stack import guard_provider_call

__all__ = [
    "AttemptRecorder",
    "FetcherQuota",
    "RateLimitedError",
    "RateLimiterRegistry",
    "SlidingWindow",
    "classify_error",
    "guard_provider_call",
    "is_retryable_fetch_error",
    "parse_replicas",
    "to_retry_policy",
    "to_timeout_seconds",
    "with_attempt_recording",
    "with_rate_limit",
]
