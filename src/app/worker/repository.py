from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models.delivery_attempt import DeliveryAttempt
from app.db.models.notification import Notification
from app.db.models.outbox_event import OutboxEvent
from app.db.models.provider import Provider
from app.messaging.schemas import OutboxPayload
from app.messaging.tasks import NotificationTask
from app.notifications.statuses import NotificationStatus
from app.providers.base import BaseProvider
from app.providers.schemas import ProviderResult
from app.worker.schemas import NotificationData

CLAIMABLE_STATUSES = (
    NotificationStatus.CREATED,
    NotificationStatus.QUEUED,
    NotificationStatus.RETRYING,
)


@dataclass(frozen=True, slots=True)
class DeliveryOutcome:
    status: NotificationStatus
    retry_delay: int | None = None

    def __post_init__(self) -> None:
        if (self.status == NotificationStatus.RETRYING) != (self.retry_delay is not None):
            raise ValueError("retry_delay must be set if and only if status is RETRYING")

        if self.retry_delay is not None and self.retry_delay < 1:
            raise ValueError("retry_delay must be at least 1 second")


class ProviderRepository:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def list_all(self) -> list[Provider]:
        async with self._sessions() as session:
            return list((await session.scalars(select(Provider))).all())


class NotificationRepository:
    def __init__(self, sessions: async_sessionmaker[AsyncSession]) -> None:
        self._sessions = sessions

    async def claim(
        self, task: NotificationTask, *, redelivered: bool = False
    ) -> NotificationData | None:
        """Атомарно переводит уведомление в SENDING.

        None — если оно уже обработано, занято или попытка с таким номером уже сохранена.
        """
        claimable = list(CLAIMABLE_STATUSES)
        if redelivered:
            # Сообщение вернулось: прошлый воркер мог упасть после claim
            claimable.append(NotificationStatus.SENDING)

        attempt_exists = (
            select(DeliveryAttempt.id)
            .where(
                DeliveryAttempt.notification_id == task.notification_id,
                DeliveryAttempt.attempt_number == task.attempt,
            )
            .exists()
        )

        stmt = (
            update(Notification)
            .where(
                Notification.id == task.notification_id,
                Notification.channel == task.channel,
                Notification.status.in_(claimable),
                ~attempt_exists,
            )
            .values(status=NotificationStatus.SENDING)
            .returning(
                Notification.id,
                Notification.channel,
                Notification.recipient,
                Notification.subject,
                Notification.content,
            )
        )

        async with self._sessions.begin() as session:
            row = (await session.execute(stmt)).one_or_none()

        return NotificationData(*row) if row else None

    async def get_used_provider_ids(self, notification_id: int) -> set[int]:
        async with self._sessions() as session:
            result = await session.scalars(
                select(DeliveryAttempt.provider_id).where(
                    DeliveryAttempt.notification_id == notification_id
                )
            )
            return set(result.all())

    async def save_result(
        self,
        notification: NotificationData,
        attempt_number: int,
        provider: BaseProvider,
        result: ProviderResult,
        outcome: DeliveryOutcome,
        started_at: datetime,
    ) -> None:
        async with self._sessions.begin() as session:
            session.add(
                DeliveryAttempt(
                    notification_id=notification.id,
                    channel=notification.channel,
                    provider_id=provider.provider_id,
                    attempt_number=attempt_number,
                    result=result.result,
                    external_id=result.external_id,
                    error_code=result.error_code,
                    error_message=result.error_message,
                    started_at=started_at,
                    finished_at=datetime.now(UTC),
                )
            )

            updated_notification_id = await session.scalar(
                update(Notification)
                .where(
                    Notification.id == notification.id,
                    Notification.status == NotificationStatus.SENDING,
                )
                .values(status=outcome.status)
                .returning(Notification.id)
            )

            if updated_notification_id is None:
                raise RuntimeError(f"Notification {notification.id} is not in SENDING status")

            if outcome.retry_delay is not None:
                payload = OutboxPayload(
                    task=NotificationTask(
                        notification_id=notification.id,
                        channel=notification.channel,
                        attempt=attempt_number + 1,
                    ),
                    delay_seconds=outcome.retry_delay,
                )

                session.add(
                    OutboxEvent(
                        notification_id=notification.id,
                        payload=payload.model_dump(mode="json"),
                    )
                )

    async def mark_failed(self, notification_id: int) -> None:
        async with self._sessions.begin() as session:
            await session.execute(
                update(Notification)
                .where(
                    Notification.id == notification_id,
                    Notification.status == NotificationStatus.SENDING,
                )
                .values(status=NotificationStatus.FAILED)
            )
