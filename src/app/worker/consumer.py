import logging

from aio_pika.exceptions import AMQPException, ChannelInvalidStateError
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.config import get_settings
from app.core.enums import Channel
from app.db.session import get_engine
from app.messaging.broker import connect_broker
from app.worker.handler import handle_message

logger = logging.getLogger(__name__)


async def run(channel: Channel) -> None:
    engine = get_engine()
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with (
            connect_broker(get_settings().rabbitmq_url) as broker,
            broker.queues[channel].iterator() as messages,
        ):
            async for message in messages:
                try:
                    await handle_message(message, channel, sessions)
                except (AMQPException, ChannelInvalidStateError, OSError, TimeoutError):
                    logger.exception("Task acknowledgement failed; waiting for redelivery")
    finally:
        await engine.dispose()
