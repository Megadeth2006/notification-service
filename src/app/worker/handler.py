import asyncio
import logging
from datetime import UTC, datetime

from aio_pika.abc import AbstractIncomingMessage
from asyncpg import PostgresError
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError

from app.core.enums import AttemptResult, Channel, DeliveryErrorCode
from app.delivery.retry import RetryPolicy
from app.messaging.tasks import NotificationTask
from app.notifications.statuses import NotificationStatus
from app.providers.base import BaseProvider
from app.providers.exceptions import NoProviderAvailableError, NoProviderConfiguredError
from app.providers.priority_selector import PriorityProviderSelector
from app.providers.schemas import DeliveryRequest, ProviderResult
from app.worker.repository import DeliveryOutcome, NotificationRepository

logger = logging.getLogger(__name__)


INFRA_ERRORS = (SQLAlchemyError, PostgresError, OSError, TimeoutError)
INFRA_ERROR_PAUSE_SECONDS = 1
NO_PROVIDER_PAUSE_SECONDS = 5
SEND_TIMEOUT_SECONDS = 30


class InvalidTaskError(ValueError):
    pass


class NotificationProcessor:
    def __init__(
        self,
        channel: Channel,
        repository: NotificationRepository,
        selector: PriorityProviderSelector,
        retry_policy: RetryPolicy,
    ) -> None:
        self._channel = channel
        self._repo = repository
        self._selector = selector
        self._retry_policy = retry_policy

    async def handle(self, message: AbstractIncomingMessage) -> None:
        try:
            task = self._parse_task(message.body)
        except InvalidTaskError:
            logger.warning("Rejected invalid notification task")
            await message.reject(requeue=False)  # to DLQ
            return

        try:
            status = await self._process(
                task,
                redelivered=bool(message.redelivered),
            )

        except NoProviderAvailableError:
            logger.warning("No provider available for notification %s", task.notification_id)
            await asyncio.sleep(NO_PROVIDER_PAUSE_SECONDS)
            await message.nack(requeue=True)
            return

        except INFRA_ERRORS:
            logger.exception("Failed to process notification %s", task.notification_id)
            await asyncio.sleep(INFRA_ERROR_PAUSE_SECONDS)
            await message.nack(requeue=True)
            return

        except Exception:
            # Скорее всего баг в коде: повтор не поможет, и requeue зациклил бы сообщение.
            logger.exception(
                "Unexpected error while processing notification %s", task.notification_id
            )
            try:
                await self._repo.mark_failed(task.notification_id)
            except Exception:
                logger.exception("Could not mark notification %s as failed", task.notification_id)
            await message.reject(requeue=False)  # to DLQ
            return

        if status is None:
            logger.info("Notification %s was already processed or claimed", task.notification_id)
        else:
            logger.info("Notification %s finished with status %s", task.notification_id, status)

        await message.ack()

    def _parse_task(self, body: bytes) -> NotificationTask:
        try:
            task = NotificationTask.model_validate_json(body)
        except ValidationError as exc:
            raise InvalidTaskError from exc

        if task.channel != self._channel:
            raise InvalidTaskError("Task channel does not match queue")
        return task

    async def _process(
        self, task: NotificationTask, *, redelivered: bool
    ) -> NotificationStatus | None:
        notification = await self._repo.claim(task, redelivered=redelivered)
        if notification is None:
            return None

        used_provider_ids = await self._repo.get_used_provider_ids(notification.id)

        try:
            provider = await self._selector.select(
                channel=notification.channel,
                avoid_provider_ids=used_provider_ids,
            )
        except NoProviderConfiguredError:
            logger.error("No providers configured for channel %s", notification.channel)
            await self._repo.mark_failed(notification.id)
            return NotificationStatus.FAILED

        request = DeliveryRequest(
            notification_id=notification.id,
            attempt=task.attempt,
            channel=notification.channel,
            recipient=notification.recipient,
            subject=notification.subject,
            body=notification.content,
        )

        started_at = datetime.now(UTC)

        try:
            result = await self._send(provider, request)
            await self._selector.record_result(provider.provider_id, result)
        except asyncio.CancelledError:
            await self._selector.release_probe(provider.provider_id)
            raise

        outcome = self._decide_outcome(result, task.attempt)
        await self._repo.save_result(
            notification, task.attempt, provider, result, outcome, started_at
        )
        return outcome.status

    async def _send(self, provider: BaseProvider, request: DeliveryRequest) -> ProviderResult:
        try:
            async with asyncio.timeout(SEND_TIMEOUT_SECONDS):
                return await provider.send(request)
        except Exception as exc:  # CancelledError сюда не попадает
            logger.exception(
                "Provider %s failed on notification %s",
                provider.provider_id,
                request.notification_id,
            )
            return ProviderResult(
                result=AttemptResult.TEMPORARY_ERROR,
                error_code=DeliveryErrorCode.PROVIDER_UNAVAILABLE,
                error_message=f"{type(exc).__name__}: {exc}",
                retry_after_seconds=None,
            )

    def _decide_outcome(self, result: ProviderResult, attempt_number: int) -> DeliveryOutcome:
        if result.result == AttemptResult.SUCCESS:
            return DeliveryOutcome(NotificationStatus.DELIVERED)

        decision = self._retry_policy.decide(result, attempt_number)
        if decision.should_retry:
            return DeliveryOutcome(NotificationStatus.RETRYING, decision.delay_seconds)
        return DeliveryOutcome(NotificationStatus.FAILED)
