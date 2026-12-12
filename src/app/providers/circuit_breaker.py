import asyncio
import time
from collections.abc import Callable
from enum import StrEnum

from app.core.enums import AttemptResult, DeliveryErrorCode
from app.providers.schemas import ProviderResult


class CircuitState(StrEnum):
    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


class CircuitBreaker:
    def __init__(
        self,
        failure_threshold: int = 3,
        recovery_timeout_seconds: float = 30.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if failure_threshold < 1:
            raise ValueError("failure_threshold must be at least 1")
        if recovery_timeout_seconds <= 0:
            raise ValueError("recovery_timeout_seconds must be positive")

        self.failure_threshold = failure_threshold
        self.recovery_timeout_seconds = recovery_timeout_seconds
        self._clock = clock
        self._state = CircuitState.CLOSED
        self._failure_count = 0
        self._opened_at: float | None = None
        self._half_open_probe_in_flight = False
        self._lock = asyncio.Lock()

    @property
    def state(self) -> CircuitState:
        return self._state

    async def allow_request(self) -> bool:
        async with self._lock:
            if self._state == CircuitState.CLOSED:
                return True

            if self._state == CircuitState.OPEN:
                assert self._opened_at is not None
                if self._clock() - self._opened_at >= self.recovery_timeout_seconds:
                    self._state = CircuitState.HALF_OPEN
                    self._half_open_probe_in_flight = True
                    return True
                return False

            if not self._half_open_probe_in_flight:
                self._half_open_probe_in_flight = True
                return True
            return False

    async def release_probe(self) -> None:
        async with self._lock:
            if self._state == CircuitState.HALF_OPEN:
                self._half_open_probe_in_flight = False

    async def record_success(self) -> None:
        async with self._lock:
            self._state = CircuitState.CLOSED
            self._failure_count = 0
            self._opened_at = None
            self._half_open_probe_in_flight = False

    async def record_failure(self) -> None:
        async with self._lock:
            if self._state == CircuitState.HALF_OPEN:
                self._trip_locked()
                return

            self._failure_count += 1
            if self._failure_count >= self.failure_threshold:
                self._trip_locked()

    async def record_result(self, result: ProviderResult) -> None:
        if result.result == AttemptResult.SUCCESS:
            await self.record_success()
            return

        if result.result == AttemptResult.TEMPORARY_ERROR:
            if result.error_code != DeliveryErrorCode.RATE_LIMITED:
                await self.record_failure()
            else:
                await self.release_probe()
            return

        if result.error_code == DeliveryErrorCode.AUTH_FAILED:
            await self.record_failure()
        else:
            await self.release_probe()

    def _trip_locked(self) -> None:
        self._state = CircuitState.OPEN
        self._opened_at = self._clock()
        self._half_open_probe_in_flight = False
