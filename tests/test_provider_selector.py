import asyncio

import pytest

from app.core.enums import AttemptResult, Channel, DeliveryErrorCode
from app.db.models.provider import Provider
from app.providers.circuit_breaker import CircuitBreaker, CircuitState
from app.providers.exceptions import NoProviderAvailableError, NoProviderConfiguredError
from app.providers.mock import MockEmailProvider, MockSmsProvider, create_default_providers
from app.providers.priority_selector import PriorityProviderSelector, ProviderEntry
from app.providers.rate_limiter import TokenBucket
from app.providers.schemas import ProviderResult


def state_of(cb: CircuitBreaker) -> CircuitState:
    return cb.state


def test_token_bucket_limits_and_refills() -> None:
    now = 10.0
    bucket = TokenBucket(capacity=2, refill_rate=1.0, clock=lambda: now)

    assert asyncio.run(bucket.acquire()) is True
    assert asyncio.run(bucket.acquire()) is True
    assert asyncio.run(bucket.acquire()) is False

    now += 1.0
    assert asyncio.run(bucket.acquire()) is True
    assert asyncio.run(bucket.acquire()) is False

    now += 10.0
    assert asyncio.run(bucket.acquire()) is True
    assert asyncio.run(bucket.acquire()) is True
    assert asyncio.run(bucket.acquire()) is False


def test_circuit_breaker_opens_probes_and_recovers() -> None:
    now = 50.0
    cb = CircuitBreaker(failure_threshold=2, recovery_timeout_seconds=10.0, clock=lambda: now)

    assert state_of(cb) == CircuitState.CLOSED
    assert asyncio.run(cb.allow_request()) is True

    asyncio.run(cb.record_failure())
    assert state_of(cb) == CircuitState.CLOSED
    asyncio.run(cb.record_success())
    asyncio.run(cb.record_failure())
    assert state_of(cb) == CircuitState.CLOSED

    asyncio.run(cb.record_failure())
    assert state_of(cb) == CircuitState.OPEN
    assert asyncio.run(cb.allow_request()) is False

    now += 10.0
    assert asyncio.run(cb.allow_request()) is True
    assert state_of(cb) == CircuitState.HALF_OPEN
    assert asyncio.run(cb.allow_request()) is False  # второй пробный запрос блокируется

    asyncio.run(cb.record_failure())
    assert state_of(cb) == CircuitState.OPEN

    now += 10.0
    assert asyncio.run(cb.allow_request()) is True
    asyncio.run(cb.record_success())
    assert state_of(cb) == CircuitState.CLOSED


def test_circuit_breaker_ignores_client_permanent_and_rate_limit_errors() -> None:
    cb = CircuitBreaker(failure_threshold=1)

    asyncio.run(
        cb.record_result(
            ProviderResult(
                result=AttemptResult.PERMANENT_ERROR,
                error_code=DeliveryErrorCode.INVALID_RECIPIENT,
                retry_after_seconds=None,
            )
        )
    )
    asyncio.run(
        cb.record_result(
            ProviderResult(
                result=AttemptResult.TEMPORARY_ERROR,
                error_code=DeliveryErrorCode.RATE_LIMITED,
                retry_after_seconds=5,
            )
        )
    )
    assert cb.state == CircuitState.CLOSED

    asyncio.run(
        cb.record_result(
            ProviderResult(
                result=AttemptResult.TEMPORARY_ERROR,
                error_code=DeliveryErrorCode.PROVIDER_UNAVAILABLE,
                retry_after_seconds=None,
            )
        )
    )
    assert state_of(cb) == CircuitState.OPEN


def test_selector_raises_when_no_providers_configured() -> None:
    selector = PriorityProviderSelector([])

    with pytest.raises(NoProviderConfiguredError):
        asyncio.run(selector.select(Channel.EMAIL))


def test_selector_raises_when_all_providers_disabled() -> None:
    provider = MockEmailProvider(provider_id=1, name="email-1")
    selector = PriorityProviderSelector(
        [ProviderEntry(provider=provider, priority=1, is_active=False)]
    )

    with pytest.raises(NoProviderAvailableError):
        asyncio.run(selector.select(Channel.EMAIL))


def test_selector_failover_on_rate_limit_and_recovery() -> None:
    now = 0.0
    primary = MockSmsProvider(provider_id=1, name="sms-primary", priority=1, rate_limit=1)
    backup = MockSmsProvider(provider_id=2, name="sms-backup", priority=2, rate_limit=1)
    selector = PriorityProviderSelector.from_mock_providers([backup, primary], clock=lambda: now)

    assert asyncio.run(selector.select(Channel.SMS)).provider_id == 1
    assert asyncio.run(selector.select(Channel.SMS)).provider_id == 2

    with pytest.raises(NoProviderAvailableError):
        asyncio.run(selector.select(Channel.SMS))

    now += 1.0
    assert asyncio.run(selector.select(Channel.SMS)).provider_id == 1


def test_selector_failover_on_circuit_breaker_and_avoids_failed_ids() -> None:
    now = 0.0
    primary = MockEmailProvider(provider_id=1, name="email-1", priority=1, rate_limit=10)
    backup = MockEmailProvider(provider_id=2, name="email-2", priority=2, rate_limit=10)
    selector = PriorityProviderSelector.from_mock_providers(
        [primary, backup],
        failure_threshold=2,
        recovery_timeout_seconds=15.0,
        clock=lambda: now,
    )

    selected = asyncio.run(selector.select(Channel.EMAIL, avoid_provider_ids={1}))
    assert selected.provider_id == 2

    failure = ProviderResult(
        result=AttemptResult.TEMPORARY_ERROR,
        error_code=DeliveryErrorCode.TIMEOUT,
        retry_after_seconds=None,
    )
    asyncio.run(selector.record_result(1, failure))
    asyncio.run(selector.record_result(1, failure))

    assert asyncio.run(selector.select(Channel.EMAIL)).provider_id == 2

    now += 15.0
    assert asyncio.run(selector.select(Channel.EMAIL)).provider_id == 1
    asyncio.run(selector.record_success(1))
    assert asyncio.run(selector.select(Channel.EMAIL)).provider_id == 1


def test_selector_syncs_with_db_providers_and_works_with_defaults() -> None:
    selector = PriorityProviderSelector.from_mock_providers(create_default_providers())

    assert asyncio.run(selector.select(Channel.EMAIL)).name == "email-sendgrid"
    assert asyncio.run(selector.select(Channel.SMS)).name == "sms-twilio"
    assert asyncio.run(selector.select(Channel.PUSH)).name == "push-fcm"

    selector.sync_with_db_providers(
        [
            Provider(
                id=1, name="email-sendgrid", channel=Channel.EMAIL, priority=1, is_active=False
            ),
            Provider(id=2, name="email-mailgun", channel=Channel.EMAIL, priority=2, is_active=True),
        ]
    )
    assert asyncio.run(selector.select(Channel.EMAIL)).name == "email-mailgun"
