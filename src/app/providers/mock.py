import asyncio
import math
import random
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from uuid import uuid4

from app.core.enums import AttemptResult, Channel, DeliveryErrorCode
from app.providers.base import BaseProvider
from app.providers.schemas import DeliveryRequest, ProviderResult


@dataclass(frozen=True)
class MockProviderConfig:
    provider_id: int
    name: str
    channel: Channel
    priority: int = 1
    delay_seconds: float = 0.05
    temporary_error_rate: float = 0.0
    permanent_error_rate: float = 0.0
    rate_limit: int = 10
    rate_limit_window_seconds: float = 1.0

    def __post_init__(self) -> None:
        if self.priority < 1:
            raise ValueError("priority must be at least 1")
        if self.delay_seconds < 0:
            raise ValueError("delay_seconds must be non-negative")
        if not (0.0 <= self.temporary_error_rate <= 1.0):
            raise ValueError("temporary_error_rate must be between 0.0 and 1.0")
        if not (0.0 <= self.permanent_error_rate <= 1.0):
            raise ValueError("permanent_error_rate must be between 0.0 and 1.0")
        if self.temporary_error_rate + self.permanent_error_rate > 1.0:
            raise ValueError("sum of error rates must not exceed 1.0")
        if self.rate_limit < 1:
            raise ValueError("rate_limit must be at least 1")
        if self.rate_limit_window_seconds <= 0:
            raise ValueError("rate_limit_window_seconds must be positive")


class MockProvider(BaseProvider):
    def __init__(
        self,
        config: MockProviderConfig,
        rng: Callable[[], float] = random.random,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        super().__init__(
            provider_id=config.provider_id,
            name=config.name,
            channel=config.channel,
        )
        self.config = config
        self._rng = rng
        self._clock = clock
        self._timestamps: deque[float] = deque()
        self._lock = asyncio.Lock()

    async def send(self, request: DeliveryRequest) -> ProviderResult:
        if request.channel != self.channel:
            return ProviderResult(
                result=AttemptResult.PERMANENT_ERROR,
                error_code=DeliveryErrorCode.INVALID_PAYLOAD,
                error_message=(
                    f"Provider {self.name} supports {self.channel.value}, "
                    f"got {request.channel.value}"
                ),
                retry_after_seconds=None,
            )

        if self.config.delay_seconds > 0:
            await asyncio.sleep(self.config.delay_seconds)

        retry_after = await self._acquire_rate_limit_slot()
        if retry_after is not None:
            return ProviderResult(
                result=AttemptResult.TEMPORARY_ERROR,
                error_code=DeliveryErrorCode.RATE_LIMITED,
                error_message=f"Rate limit exceeded for provider {self.name}",
                retry_after_seconds=retry_after,
            )

        roll = self._rng()
        if roll < self.config.permanent_error_rate:
            return ProviderResult(
                result=AttemptResult.PERMANENT_ERROR,
                error_code=DeliveryErrorCode.INVALID_RECIPIENT,
                error_message=f"Provider {self.name} rejected recipient",
                retry_after_seconds=None,
            )

        if roll < self.config.permanent_error_rate + self.config.temporary_error_rate:
            return ProviderResult(
                result=AttemptResult.TEMPORARY_ERROR,
                error_code=DeliveryErrorCode.PROVIDER_UNAVAILABLE,
                error_message=f"Temporary error from provider {self.name}",
                retry_after_seconds=None,
            )

        return ProviderResult(
            result=AttemptResult.SUCCESS,
            external_id=f"{self.channel.value}-{self.name}-{uuid4().hex[:12]}",
            retry_after_seconds=None,
        )

    async def _acquire_rate_limit_slot(self) -> int | None:
        async with self._lock:
            now = self._clock()
            window = self.config.rate_limit_window_seconds
            while self._timestamps and now - self._timestamps[0] >= window:
                self._timestamps.popleft()

            if len(self._timestamps) >= self.config.rate_limit:
                remaining = window - (now - self._timestamps[0])
                return max(1, math.ceil(remaining))

            self._timestamps.append(now)
            return None


class MockEmailProvider(MockProvider):
    def __init__(
        self,
        provider_id: int,
        name: str,
        priority: int = 1,
        delay_seconds: float = 0.05,
        temporary_error_rate: float = 0.05,
        permanent_error_rate: float = 0.01,
        rate_limit: int = 10,
        rate_limit_window_seconds: float = 1.0,
        rng: Callable[[], float] = random.random,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        super().__init__(
            config=MockProviderConfig(
                provider_id=provider_id,
                name=name,
                channel=Channel.EMAIL,
                priority=priority,
                delay_seconds=delay_seconds,
                temporary_error_rate=temporary_error_rate,
                permanent_error_rate=permanent_error_rate,
                rate_limit=rate_limit,
                rate_limit_window_seconds=rate_limit_window_seconds,
            ),
            rng=rng,
            clock=clock,
        )


class MockSmsProvider(MockProvider):
    def __init__(
        self,
        provider_id: int,
        name: str,
        priority: int = 1,
        delay_seconds: float = 0.05,
        temporary_error_rate: float = 0.1,
        permanent_error_rate: float = 0.02,
        rate_limit: int = 5,
        rate_limit_window_seconds: float = 1.0,
        rng: Callable[[], float] = random.random,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        super().__init__(
            config=MockProviderConfig(
                provider_id=provider_id,
                name=name,
                channel=Channel.SMS,
                priority=priority,
                delay_seconds=delay_seconds,
                temporary_error_rate=temporary_error_rate,
                permanent_error_rate=permanent_error_rate,
                rate_limit=rate_limit,
                rate_limit_window_seconds=rate_limit_window_seconds,
            ),
            rng=rng,
            clock=clock,
        )


class MockPushProvider(MockProvider):
    def __init__(
        self,
        provider_id: int,
        name: str,
        priority: int = 1,
        delay_seconds: float = 0.03,
        temporary_error_rate: float = 0.05,
        permanent_error_rate: float = 0.01,
        rate_limit: int = 20,
        rate_limit_window_seconds: float = 1.0,
        rng: Callable[[], float] = random.random,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        super().__init__(
            config=MockProviderConfig(
                provider_id=provider_id,
                name=name,
                channel=Channel.PUSH,
                priority=priority,
                delay_seconds=delay_seconds,
                temporary_error_rate=temporary_error_rate,
                permanent_error_rate=permanent_error_rate,
                rate_limit=rate_limit,
                rate_limit_window_seconds=rate_limit_window_seconds,
            ),
            rng=rng,
            clock=clock,
        )


def create_default_providers() -> list[MockProvider]:
    return [
        MockEmailProvider(
            provider_id=1,
            name="email-sendgrid",
            priority=1,
            delay_seconds=0.05,
            temporary_error_rate=0.05,
            permanent_error_rate=0.01,
            rate_limit=10,
        ),
        MockEmailProvider(
            provider_id=2,
            name="email-mailgun",
            priority=2,
            delay_seconds=0.08,
            temporary_error_rate=0.08,
            permanent_error_rate=0.01,
            rate_limit=5,
        ),
        MockSmsProvider(
            provider_id=3,
            name="sms-twilio",
            priority=1,
            delay_seconds=0.05,
            temporary_error_rate=0.10,
            permanent_error_rate=0.02,
            rate_limit=5,
        ),
        MockSmsProvider(
            provider_id=4,
            name="sms-smsc",
            priority=2,
            delay_seconds=0.10,
            temporary_error_rate=0.12,
            permanent_error_rate=0.02,
            rate_limit=3,
        ),
        MockPushProvider(
            provider_id=5,
            name="push-fcm",
            priority=1,
            delay_seconds=0.03,
            temporary_error_rate=0.05,
            permanent_error_rate=0.01,
            rate_limit=20,
        ),
        MockPushProvider(
            provider_id=6,
            name="push-apns",
            priority=2,
            delay_seconds=0.04,
            temporary_error_rate=0.07,
            permanent_error_rate=0.01,
            rate_limit=15,
        ),
    ]
