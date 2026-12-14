import time
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass

from app.core.enums import Channel
from app.db.models.provider import Provider
from app.providers.base import BaseProvider
from app.providers.circuit_breaker import CircuitBreaker
from app.providers.exceptions import NoProviderAvailableError, NoProviderConfiguredError
from app.providers.mock import MockProvider
from app.providers.rate_limiter import TokenBucket
from app.providers.schemas import ProviderResult
from app.providers.selector import ProviderSelector


@dataclass
class ProviderEntry:
    provider: BaseProvider
    priority: int
    is_active: bool = True
    rate_limiter: TokenBucket | None = None
    circuit_breaker: CircuitBreaker | None = None


class PriorityProviderSelector(ProviderSelector):
    def __init__(self, entries: Sequence[ProviderEntry]) -> None:
        self._entries: dict[int, ProviderEntry] = {}
        for entry in entries:
            if entry.priority < 1:
                raise ValueError("priority must be at least 1")
            provider_id = entry.provider.provider_id
            if provider_id in self._entries:
                raise ValueError(f"Duplicate provider_id: {provider_id}")
            self._entries[provider_id] = entry

    @classmethod
    def from_mock_providers(
        cls,
        providers: Sequence[MockProvider],
        failure_threshold: int = 3,
        recovery_timeout_seconds: float = 30.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> "PriorityProviderSelector":
        entries = [
            ProviderEntry(
                provider=provider,
                priority=provider.config.priority,
                is_active=True,
                rate_limiter=TokenBucket(
                    capacity=provider.config.rate_limit,
                    refill_rate=(
                        provider.config.rate_limit / provider.config.rate_limit_window_seconds
                    ),
                    clock=clock,
                ),
                circuit_breaker=CircuitBreaker(
                    failure_threshold=failure_threshold,
                    recovery_timeout_seconds=recovery_timeout_seconds,
                    clock=clock,
                ),
            )
            for provider in providers
        ]
        return cls(entries)

    def sync_with_db_providers(self, db_providers: Sequence[Provider]) -> None:
        by_id = {provider.id: provider for provider in db_providers}
        for provider_id, entry in self._entries.items():
            db_provider = by_id.get(provider_id)
            if db_provider is not None:
                entry.priority = db_provider.priority
                entry.is_active = db_provider.is_active

    async def select(
        self,
        channel: Channel,
        avoid_provider_ids: Collection[int] = (),
    ) -> BaseProvider:
        channel_entries = [
            entry for entry in self._entries.values() if entry.provider.channel == channel
        ]
        if not channel_entries:
            raise NoProviderConfiguredError(f"No providers configured for channel {channel.value}")

        active_entries = [entry for entry in channel_entries if entry.is_active]
        if not active_entries:
            raise NoProviderAvailableError(
                f"All providers for channel {channel.value} are disabled"
            )

        avoid_ids = set(avoid_provider_ids)
        ordered = sorted(
            active_entries,
            key=lambda entry: (
                entry.provider.provider_id in avoid_ids,
                entry.priority,
                entry.provider.provider_id,
            ),
        )

        for entry in ordered:
            if (
                entry.circuit_breaker is not None
                and not await entry.circuit_breaker.allow_request()
            ):
                continue

            if entry.rate_limiter is not None and not await entry.rate_limiter.acquire():
                if entry.circuit_breaker is not None:
                    await entry.circuit_breaker.release_probe()
                continue

            return entry.provider

        raise NoProviderAvailableError(
            f"All active providers for channel {channel.value} are unavailable"
        )

    async def record_result(self, provider_id: int, result: ProviderResult) -> None:
        entry = self._entries.get(provider_id)
        if entry is not None and entry.circuit_breaker is not None:
            await entry.circuit_breaker.record_result(result)

    async def record_success(self, provider_id: int) -> None:
        entry = self._entries.get(provider_id)
        if entry is not None and entry.circuit_breaker is not None:
            await entry.circuit_breaker.record_success()

    async def record_failure(self, provider_id: int) -> None:
        entry = self._entries.get(provider_id)
        if entry is not None and entry.circuit_breaker is not None:
            await entry.circuit_breaker.record_failure()

    async def release_probe(self, provider_id: int) -> None:
        entry = self._entries.get(provider_id)
        if entry is not None and entry.circuit_breaker is not None:
            await entry.circuit_breaker.release_probe()
