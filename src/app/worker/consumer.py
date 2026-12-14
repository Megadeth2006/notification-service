import asyncio
import contextlib
import logging

from aio_pika.exceptions import AMQPException, ChannelInvalidStateError
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.config import get_settings
from app.core.enums import Channel
from app.db.session import get_engine
from app.messaging.broker import connect_broker
from app.providers.mock import create_default_providers
from app.providers.priority_selector import PriorityProviderSelector
from app.worker.handler import NotificationProcessor
from app.worker.repository import NotificationRepository, ProviderRepository
from app.worker.retry_policy import ExponentialBackoffRetryPolicy

logger = logging.getLogger(__name__)

PROVIDER_SYNC_INTERVAL_SECONDS = 15


async def _sync_providers_forever(
    selector: PriorityProviderSelector, providers: ProviderRepository
) -> None:
    while True:
        await asyncio.sleep(PROVIDER_SYNC_INTERVAL_SECONDS)
        try:
            selector.sync_with_db_providers(await providers.list_all())
        except Exception:
            logger.exception("Provider sync failed; keeping previous state")


async def run(channel: Channel) -> None:
    engine = get_engine()
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    selector = PriorityProviderSelector.from_mock_providers(create_default_providers())
    provider_repo = ProviderRepository(sessions)

    processor = NotificationProcessor(
        channel=channel,
        repository=NotificationRepository(sessions),
        selector=selector,
        retry_policy=ExponentialBackoffRetryPolicy(),
    )

    sync_task: asyncio.Task[None] | None = None
    try:
        selector.sync_with_db_providers(await provider_repo.list_all())
        sync_task = asyncio.create_task(_sync_providers_forever(selector, provider_repo))
        async with (
            connect_broker(get_settings().rabbitmq_url) as broker,
            broker.queues[channel].iterator() as messages,
        ):
            async for message in messages:
                try:
                    await processor.handle(message)
                except (AMQPException, ChannelInvalidStateError, OSError, TimeoutError):
                    logger.exception("Task acknowledgement failed; waiting for redelivery")

    finally:
        if sync_task is not None:
            sync_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await sync_task
        await engine.dispose()
