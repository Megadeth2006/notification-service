import asyncio
from datetime import UTC, datetime
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from aio_pika.abc import AbstractIncomingMessage
from asyncpg import PostgresError
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.enums import AttemptResult, Channel
from app.db.models.delivery_attempt import DeliveryAttempt
from app.db.models.notification import Notification
from app.db.models.outbox_event import OutboxEvent
from app.db.models.provider import Provider
from app.messaging.tasks import NotificationTask
from app.notifications.statuses import NotificationStatus
from app.providers.schemas import ProviderResult
from app.worker.handler import NotificationProcessor
from app.worker.repository import DeliveryOutcome, NotificationRepository
from app.worker.schemas import NotificationData


@pytest.mark.parametrize(
    "body",
    [
        b"not json",
        b'{"notification_id":0,"channel":"sms","attempt":1}',
        b'{"notification_id":true,"channel":"sms","attempt":1}',
        b'{"notification_id":"1","channel":"sms","attempt":1}',
        b'{"notification_id":1,"channel":"fax","attempt":1}',
        b'{"notification_id":1,"channel":"email","attempt":1}',
        b'{"notification_id":1,"channel":"sms","attempt":1,"extra":true}',
        b'{"notification_id":1,"channel":"sms"}',
        b'{"notification_id":1,"channel":"sms","attempt":0}',
        b'{"notification_id":1,"channel":"sms","attempt":true}',
        b'{"notification_id":1,"channel":"sms","attempt":"1"}',
    ],
)
def test_invalid_task_is_rejected(body: bytes) -> None:
    message = AsyncMock(spec=AbstractIncomingMessage)
    message.body = body
    message.redelivered = False

    processor = NotificationProcessor(
        channel=Channel.SMS,
        repository=AsyncMock(),
        selector=AsyncMock(),
        retry_policy=AsyncMock(),
    )
    asyncio.run(processor.handle(message))

    message.reject.assert_awaited_once_with(requeue=False)
    message.ack.assert_not_awaited()
    message.nack.assert_not_awaited()


@pytest.mark.parametrize(
    "error", [SQLAlchemyError(), PostgresError(), ConnectionRefusedError(), TimeoutError()]
)
def test_database_error_requeues_without_ack(
    monkeypatch: pytest.MonkeyPatch,
    error: Exception,
) -> None:
    message = AsyncMock(spec=AbstractIncomingMessage)
    message.body = b'{"notification_id":1,"channel":"sms","attempt":1}'
    message.redelivered = False

    repository = AsyncMock()
    repository.claim.side_effect = error

    processor = NotificationProcessor(
        channel=Channel.SMS,
        repository=repository,
        selector=AsyncMock(),
        retry_policy=AsyncMock(),
    )

    monkeypatch.setattr(
        "app.worker.handler.asyncio.sleep",
        AsyncMock(),
    )

    asyncio.run(processor.handle(message))

    repository.claim.assert_awaited_once()
    message.nack.assert_awaited_once_with(requeue=True)
    message.ack.assert_not_awaited()
    message.reject.assert_not_awaited()


def test_concurrent_claims_change_status_once(
    client: TestClient,
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    response = client.post(
        "/notifications",
        json={
            "channel": "sms",
            "recipient": "+79990000000",
            "body": "Order",
        },
        headers={
            "X-API-Key": "shop-one",
            "Idempotency-Key": "claim-test-123",
        },
    )
    assert response.status_code == 202

    notification_id = response.json()["id"]

    task = NotificationTask(
        notification_id=notification_id,
        channel=Channel.SMS,
        attempt=1,
    )

    repository = NotificationRepository(sessions)

    async def check() -> None:
        results = await asyncio.gather(*(repository.claim(task) for _ in range(6)))

        claimed = [result for result in results if result is not None]

        assert len(claimed) == 1
        assert claimed[0].id == notification_id
        assert claimed[0].channel == Channel.SMS

        async with sessions() as session:
            status = await session.scalar(
                select(Notification.status).where(Notification.id == notification_id)
            )

        assert status == NotificationStatus.SENDING

        # Обычная повторная доставка без redelivered не должна
        # повторно захватывать уже занятое уведомление.
        assert await repository.claim(task) is None

    asyncio.run(check())


def test_save_success_result(
    client: TestClient,
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    response = client.post(
        "/notifications",
        json={
            "channel": "sms",
            "recipient": "+79990000000",
            "body": "Order",
        },
        headers={
            "X-API-Key": "shop-one",
            "Idempotency-Key": "save-success-test",
        },
    )
    assert response.status_code == 202

    notification_id = response.json()["id"]

    async def check() -> None:
        async with sessions.begin() as session:
            provider = Provider(
                name="test-sms-provider",
                channel=Channel.SMS,
                priority=1,
                is_active=True,
            )
            session.add(provider)
            await session.flush()
            provider_id = provider.id

        repository = NotificationRepository(sessions)

        notification = await repository.claim(
            NotificationTask(
                notification_id=notification_id,
                channel=Channel.SMS,
                attempt=1,
            )
        )
        assert notification is not None

        result = ProviderResult(
            result=AttemptResult.SUCCESS,
            external_id="external-123",
            error_code=None,
            error_message=None,
            retry_after_seconds=None,
        )

        started_at = datetime.now(UTC)

        await repository.save_result(
            notification=notification,
            attempt_number=1,
            provider=type(
                "TestProvider",
                (),
                {"provider_id": provider_id},
            )(),
            result=result,
            outcome=DeliveryOutcome(
                status=NotificationStatus.DELIVERED,
            ),
            started_at=started_at,
        )

        async with sessions() as session:
            status = await session.scalar(
                select(Notification.status).where(Notification.id == notification_id)
            )

            attempts = list(
                (
                    await session.scalars(
                        select(DeliveryAttempt).where(
                            DeliveryAttempt.notification_id == notification_id
                        )
                    )
                ).all()
            )

        assert status == NotificationStatus.DELIVERED
        assert len(attempts) == 1
        assert attempts[0].provider_id == provider_id
        assert attempts[0].attempt_number == 1
        assert attempts[0].result == AttemptResult.SUCCESS
        assert attempts[0].external_id == "external-123"
        assert attempts[0].finished_at is not None

    asyncio.run(check())


def test_save_retry_result(
    client: TestClient,
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    response = client.post(
        "/notifications",
        json={
            "channel": "sms",
            "recipient": "+79990000000",
            "body": "Order",
        },
        headers={
            "X-API-Key": "shop-one",
            "Idempotency-Key": "save-retry-test",
        },
    )
    assert response.status_code == 202

    notification_id = response.json()["id"]

    async def check() -> None:
        async with sessions.begin() as session:
            provider = Provider(
                name="test-retry-provider",
                channel=Channel.SMS,
                priority=1,
                is_active=True,
            )
            session.add(provider)
            await session.flush()
            provider_id = provider.id

        repository = NotificationRepository(sessions)

        notification = await repository.claim(
            NotificationTask(
                notification_id=notification_id,
                channel=Channel.SMS,
                attempt=1,
            )
        )
        assert notification is not None

        result = ProviderResult(
            result=AttemptResult.TEMPORARY_ERROR,
            external_id=None,
            error_code=None,
            error_message="Temporary provider error",
            retry_after_seconds=None,
        )

        await repository.save_result(
            notification=notification,
            attempt_number=1,
            provider=type(
                "TestProvider",
                (),
                {"provider_id": provider_id},
            )(),
            result=result,
            outcome=DeliveryOutcome(
                status=NotificationStatus.RETRYING,
                retry_delay=10,
            ),
            started_at=datetime.now(UTC),
        )

        async with sessions() as session:
            status = await session.scalar(
                select(Notification.status).where(Notification.id == notification_id)
            )
            attempts = list(
                (
                    await session.scalars(
                        select(DeliveryAttempt).where(
                            DeliveryAttempt.notification_id == notification_id
                        )
                    )
                ).all()
            )
            events = list(
                (
                    await session.scalars(
                        select(OutboxEvent).where(OutboxEvent.notification_id == notification_id)
                    )
                ).all()
            )

        assert status == NotificationStatus.RETRYING

        assert len(attempts) == 1
        assert attempts[0].attempt_number == 1
        assert attempts[0].result == AttemptResult.TEMPORARY_ERROR

        assert len(events) == 2

        retry_events = [event for event in events if event.payload["task"]["attempt"] == 2]

        assert len(retry_events) == 1
        assert retry_events[0].payload["delay_seconds"] == 10

    asyncio.run(check())


def test_save_retry_result_rolls_back_on_outbox_failure(
    client: TestClient,
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    response = client.post(
        "/notifications",
        json={
            "channel": "sms",
            "recipient": "+79990000000",
            "body": "Order",
        },
        headers={
            "X-API-Key": "shop-one",
            "Idempotency-Key": "save-retry-rollback-test",
        },
    )
    assert response.status_code == 202

    notification_id = response.json()["id"]

    async def check() -> None:
        async with sessions.begin() as session:
            provider = Provider(
                name="test-rollback-provider",
                channel=Channel.SMS,
                priority=1,
                is_active=True,
            )
            session.add(provider)
            await session.flush()
            provider_id = provider.id

        repository = NotificationRepository(sessions)

        notification = await repository.claim(
            NotificationTask(
                notification_id=notification_id,
                channel=Channel.SMS,
                attempt=1,
            )
        )
        assert notification is not None

        result = ProviderResult(
            result=AttemptResult.TEMPORARY_ERROR,
            external_id=None,
            error_code=None,
            error_message="Temporary provider error",
            retry_after_seconds=None,
        )

        def fail_outbox_add(
            session: Any,
            instance: Any,
            *args: Any,
            **kwargs: Any,
        ) -> None:
            if isinstance(instance, OutboxEvent):
                raise SQLAlchemyError("Simulated Outbox failure")

        with patch(
            "app.worker.repository.AsyncSession.add",
            autospec=True,
        ) as mocked_add:

            def add_side_effect(
                session: Any,
                instance: Any,
                *args: Any,
                **kwargs: Any,
            ) -> None:
                if isinstance(instance, OutboxEvent):
                    raise SQLAlchemyError("Simulated Outbox failure")
                return None

            mocked_add.side_effect = add_side_effect

            with pytest.raises(SQLAlchemyError):
                await repository.save_result(
                    notification=notification,
                    attempt_number=1,
                    provider=type(
                        "TestProvider",
                        (),
                        {"provider_id": provider_id},
                    )(),
                    result=result,
                    outcome=DeliveryOutcome(
                        status=NotificationStatus.RETRYING,
                        retry_delay=10,
                    ),
                    started_at=datetime.now(UTC),
                )

        async with sessions() as session:
            status = await session.scalar(
                select(Notification.status).where(Notification.id == notification_id)
            )
            attempts = list(
                (
                    await session.scalars(
                        select(DeliveryAttempt).where(
                            DeliveryAttempt.notification_id == notification_id
                        )
                    )
                ).all()
            )

        assert status == NotificationStatus.SENDING
        assert attempts == []

    asyncio.run(check())


def test_processor_successfully_delivers_notification() -> None:
    message = AsyncMock(spec=AbstractIncomingMessage)
    message.body = b'{"notification_id":1,"channel":"sms","attempt":1}'
    message.redelivered = False

    notification = NotificationData(
        id=1,
        channel=Channel.SMS,
        recipient="+79990000000",
        subject=None,
        content="Order",
    )

    result = ProviderResult(
        result=AttemptResult.SUCCESS,
        external_id="external-123",
        error_code=None,
        error_message=None,
        retry_after_seconds=None,
    )

    provider = AsyncMock()
    provider.provider_id = 7
    provider.send.return_value = result

    repository = AsyncMock()
    repository.claim.return_value = notification
    repository.get_used_provider_ids.return_value = set()

    selector = AsyncMock()
    selector.select.return_value = provider

    processor = NotificationProcessor(
        channel=Channel.SMS,
        repository=repository,
        selector=selector,
        retry_policy=AsyncMock(),
    )

    asyncio.run(processor.handle(message))

    repository.claim.assert_awaited_once()
    repository.get_used_provider_ids.assert_awaited_once_with(1)

    selector.select.assert_awaited_once_with(
        channel=Channel.SMS,
        avoid_provider_ids=set(),
    )

    provider.send.assert_awaited_once()
    selector.record_result.assert_awaited_once_with(7, result)

    repository.save_result.assert_awaited_once()

    outcome = repository.save_result.await_args.args[4]
    assert outcome.status == NotificationStatus.DELIVERED

    message.ack.assert_awaited_once()
    message.reject.assert_not_awaited()
    message.nack.assert_not_awaited()
