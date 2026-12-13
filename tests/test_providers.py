import asyncio
from collections import Counter
from unittest.mock import AsyncMock

import pytest

from app.core.enums import AttemptResult, Channel, DeliveryErrorCode
from app.providers.base import BaseProvider
from app.providers.mock import (
    MockEmailProvider,
    MockProvider,
    MockProviderConfig,
    MockPushProvider,
    MockSmsProvider,
    create_default_providers,
)
from app.providers.schemas import DeliveryRequest


def make_request(channel: Channel) -> DeliveryRequest:
    return DeliveryRequest(
        notification_id=1,
        attempt=1,
        channel=channel,
        recipient="target",
        subject="Subject",
        body="Hello",
    )


def test_default_providers_have_two_per_channel() -> None:
    providers = create_default_providers()

    assert len(providers) == 6
    assert all(isinstance(provider, BaseProvider) for provider in providers)
    assert len({provider.provider_id for provider in providers}) == 6
    assert len({provider.name for provider in providers}) == 6
    assert Counter(provider.channel for provider in providers) == {
        Channel.EMAIL: 2,
        Channel.SMS: 2,
        Channel.PUSH: 2,
    }


@pytest.mark.parametrize(
    "kwargs",
    [
        {"priority": 0},
        {"delay_seconds": -0.1},
        {"temporary_error_rate": -0.1},
        {"temporary_error_rate": 1.1},
        {"permanent_error_rate": -0.1},
        {"permanent_error_rate": 1.1},
        {"temporary_error_rate": 0.6, "permanent_error_rate": 0.5},
        {"rate_limit": 0},
        {"rate_limit_window_seconds": 0.0},
    ],
)
def test_mock_provider_config_validates_bounds(kwargs: dict[str, int | float]) -> None:
    with pytest.raises(ValueError):
        MockProviderConfig(
            provider_id=1,
            name="bad",
            channel=Channel.EMAIL,
            **kwargs,  # type: ignore[arg-type]
        )


def test_channel_specific_providers_send_success() -> None:
    providers: list[tuple[MockProvider, Channel]] = [
        (
            MockEmailProvider(
                provider_id=1,
                name="email-1",
                delay_seconds=0.0,
                temporary_error_rate=0.0,
                permanent_error_rate=0.0,
            ),
            Channel.EMAIL,
        ),
        (
            MockSmsProvider(
                provider_id=2,
                name="sms-1",
                delay_seconds=0.0,
                temporary_error_rate=0.0,
                permanent_error_rate=0.0,
            ),
            Channel.SMS,
        ),
        (
            MockPushProvider(
                provider_id=3,
                name="push-1",
                delay_seconds=0.0,
                temporary_error_rate=0.0,
                permanent_error_rate=0.0,
            ),
            Channel.PUSH,
        ),
    ]

    for provider, channel in providers:
        result = asyncio.run(provider.send(make_request(channel)))
        assert result.result == AttemptResult.SUCCESS
        assert result.external_id is not None
        assert result.external_id.startswith(f"{channel.value}-{provider.name}-")
        assert result.error_code is None
        assert result.retry_after_seconds is None


def test_mock_provider_error_probabilities_are_deterministic_with_rng() -> None:
    rolls = iter([0.05, 0.25, 0.80])
    provider = MockSmsProvider(
        provider_id=1,
        name="sms-test",
        delay_seconds=0.0,
        temporary_error_rate=0.30,
        permanent_error_rate=0.10,
        rng=lambda: next(rolls),
    )

    permanent = asyncio.run(provider.send(make_request(Channel.SMS)))
    temporary = asyncio.run(provider.send(make_request(Channel.SMS)))
    success = asyncio.run(provider.send(make_request(Channel.SMS)))

    assert permanent.result == AttemptResult.PERMANENT_ERROR
    assert permanent.error_code == DeliveryErrorCode.INVALID_RECIPIENT
    assert temporary.result == AttemptResult.TEMPORARY_ERROR
    assert temporary.error_code == DeliveryErrorCode.PROVIDER_UNAVAILABLE
    assert success.result == AttemptResult.SUCCESS


def test_mock_provider_applies_configured_delay(monkeypatch: pytest.MonkeyPatch) -> None:
    sleep_mock = AsyncMock()
    monkeypatch.setattr("app.providers.mock.asyncio.sleep", sleep_mock)
    provider = MockEmailProvider(
        provider_id=1,
        name="email-delay",
        delay_seconds=0.25,
        temporary_error_rate=0.0,
        permanent_error_rate=0.0,
    )

    result = asyncio.run(provider.send(make_request(Channel.EMAIL)))

    assert result.result == AttemptResult.SUCCESS
    sleep_mock.assert_awaited_once_with(0.25)


def test_mock_provider_enforces_rate_limit_and_recovers() -> None:
    now = 100.0
    provider = MockPushProvider(
        provider_id=1,
        name="push-limited",
        delay_seconds=0.0,
        temporary_error_rate=0.0,
        permanent_error_rate=0.0,
        rate_limit=2,
        rate_limit_window_seconds=5.0,
        clock=lambda: now,
    )

    first = asyncio.run(provider.send(make_request(Channel.PUSH)))
    second = asyncio.run(provider.send(make_request(Channel.PUSH)))
    limited = asyncio.run(provider.send(make_request(Channel.PUSH)))

    assert first.result == AttemptResult.SUCCESS
    assert second.result == AttemptResult.SUCCESS
    assert limited.result == AttemptResult.TEMPORARY_ERROR
    assert limited.error_code == DeliveryErrorCode.RATE_LIMITED
    assert limited.retry_after_seconds == 5

    now += 5.0
    recovered = asyncio.run(provider.send(make_request(Channel.PUSH)))
    assert recovered.result == AttemptResult.SUCCESS


def test_mock_provider_rejects_mismatched_channel() -> None:
    provider = MockEmailProvider(provider_id=1, name="email-only", delay_seconds=0.0)

    result = asyncio.run(provider.send(make_request(Channel.SMS)))

    assert result.result == AttemptResult.PERMANENT_ERROR
    assert result.error_code == DeliveryErrorCode.INVALID_PAYLOAD
