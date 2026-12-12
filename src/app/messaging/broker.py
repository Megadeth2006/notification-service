from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import timedelta

from aio_pika import DeliveryMode, ExchangeType, Message, connect_robust
from aio_pika.abc import AbstractChannel, AbstractExchange, AbstractQueue

from app.core.enums import Channel
from app.messaging.tasks import NotificationTask

EXCHANGE_NAME = "notifications"

DLX_NAME = "notifications.dlx"
DLQ_NAME = "notifications.dlq"

DLQ_ROUTING_KEY = "dead"

QUEUE_NAMES = {channel: f"notifications.{channel.value}" for channel in Channel}
RETRY_QUEUE_NAMES = {channel: f"notifications.{channel.value}.retry" for channel in Channel}


class Publisher:
    def __init__(self, exchange: AbstractExchange) -> None:
        self.exchange = exchange

    async def publish(self, task: NotificationTask, delay_seconds: int | None = None) -> None:
        if delay_seconds is not None and delay_seconds < 1:
            raise ValueError("delay_seconds must be positive")

        routing_key = (
            f"{task.channel.value}.retry" if delay_seconds is not None else task.channel.value
        )

        await self.exchange.publish(
            Message(
                body=task.model_dump_json().encode("utf-8"),
                content_type="application/json",
                content_encoding="utf-8",
                delivery_mode=DeliveryMode.PERSISTENT,
                message_id=str(task.notification_id),
                expiration=(
                    timedelta(seconds=delay_seconds) if delay_seconds is not None else None
                ),
            ),
            routing_key=routing_key,
            mandatory=True,
            timeout=5,
        )


@dataclass(frozen=True)
class Broker:
    publisher: Publisher
    queues: dict[Channel, AbstractQueue]
    retry_queues: dict[Channel, AbstractQueue]
    dead_letter_queue: AbstractQueue


async def declare_topology(channel: AbstractChannel) -> Broker:
    exchange = await channel.declare_exchange(EXCHANGE_NAME, ExchangeType.DIRECT, durable=True)

    dead_letter_exchange = await channel.declare_exchange(
        DLX_NAME,
        ExchangeType.DIRECT,
        durable=True,
    )

    dead_letter_queue = await channel.declare_queue(
        DLQ_NAME,
        durable=True,
    )

    await dead_letter_queue.bind(
        dead_letter_exchange,
        routing_key=DLQ_ROUTING_KEY,
    )

    queues = {}
    retry_queues = {}

    for notification_channel, name in QUEUE_NAMES.items():
        queue = await channel.declare_queue(
            name,
            durable=True,
            arguments={
                "x-dead-letter-exchange": DLX_NAME,
                "x-dead-letter-routing-key": DLQ_ROUTING_KEY,
            },
        )

        await queue.bind(exchange, routing_key=notification_channel.value)

        queues[notification_channel] = queue

        retry_queue = await channel.declare_queue(
            RETRY_QUEUE_NAMES[notification_channel],
            durable=True,
            arguments={
                "x-dead-letter-exchange": EXCHANGE_NAME,
                "x-dead-letter-routing-key": notification_channel.value,
            },
        )

        await retry_queue.bind(exchange, routing_key=f"{notification_channel.value}.retry")

        retry_queues[notification_channel] = retry_queue

    return Broker(
        publisher=Publisher(exchange),
        queues=queues,
        retry_queues=retry_queues,
        dead_letter_queue=dead_letter_queue,
    )


@asynccontextmanager
async def connect_broker(url: str) -> AsyncIterator[Broker]:
    connection = await connect_robust(url, timeout=5)

    async with connection:
        channel = await connection.channel(publisher_confirms=True, on_return_raises=True)

        async with channel:
            await channel.set_qos(prefetch_count=1)
            yield await declare_topology(channel)
