from dataclasses import dataclass

from app.core.enums import Channel


@dataclass(frozen=True, slots=True)
class NotificationData:
    id: int
    channel: Channel
    recipient: str
    subject: str | None
    content: str
