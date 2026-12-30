"""Small, dependency-free helpers for calling external services safely.

- ``CircuitBreaker``: after N consecutive failures, fail fast for a cool-down period so a
  dead dependency costs microseconds per call instead of a full timeout.
- ``retry_async``: retry an idempotent coroutine on transient errors with exponential
  backoff and jitter, bounded by attempt count.
"""
import asyncio
import random
import time
from typing import Awaitable, Callable, Optional, Tuple, Type, TypeVar

from app.core.logging import get_logger

logger = get_logger("core.resilience")

T = TypeVar("T")


class CircuitOpenError(RuntimeError):
    """Raised instead of calling a dependency whose circuit is open."""


class CircuitBreaker:
    def __init__(self, name: str, failure_threshold: int = 5, reset_after_seconds: float = 30.0,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.name = name
        self.failure_threshold = failure_threshold
        self.reset_after_seconds = reset_after_seconds
        self._clock = clock
        self._consecutive_failures = 0
        self._opened_at: Optional[float] = None

    @property
    def is_open(self) -> bool:
        if self._opened_at is None:
            return False
        if self._clock() - self._opened_at >= self.reset_after_seconds:
            # Half-open: let the next call through; one failure re-opens it.
            return False
        return True

    def before_call(self) -> None:
        if self.is_open:
            raise CircuitOpenError(f"{self.name} is temporarily unavailable (circuit open)")

    def record_success(self) -> None:
        self._consecutive_failures = 0
        self._opened_at = None

    def record_failure(self) -> None:
        self._consecutive_failures += 1
        if self._consecutive_failures >= self.failure_threshold:
            if self._opened_at is None or not self.is_open:
                logger.warning(
                    f"[CIRCUIT] {self.name} opened after {self._consecutive_failures} consecutive failures; "
                    f"failing fast for {self.reset_after_seconds:.0f}s"
                )
            self._opened_at = self._clock()

    def reset(self) -> None:
        self.record_success()


async def retry_async(
    operation: Callable[[], Awaitable[T]],
    *,
    attempts: int,
    retry_on: Tuple[Type[BaseException], ...],
    base_delay_seconds: float = 0.2,
    max_delay_seconds: float = 2.0,
    description: str = "operation",
    sleep: Optional[Callable[[float], Awaitable[None]]] = None,
) -> T:
    """Run ``operation``; on a ``retry_on`` error, wait and try again up to ``attempts`` times."""
    last_error: Optional[BaseException] = None
    for attempt in range(1, max(1, attempts) + 1):
        try:
            return await operation()
        except retry_on as exc:
            last_error = exc
            if attempt >= attempts:
                break
            delay = min(max_delay_seconds, base_delay_seconds * (2 ** (attempt - 1)))
            delay *= 0.5 + random.random() / 2
            logger.info(f"[RETRY] {description} failed ({type(exc).__name__}); retry {attempt}/{attempts - 1} in {delay:.2f}s")
            await (sleep or asyncio.sleep)(delay)
    assert last_error is not None
    raise last_error
