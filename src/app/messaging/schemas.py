from pydantic import BaseModel, ConfigDict, Field

from app.messaging.tasks import NotificationTask


class OutboxPayload(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task: NotificationTask
    delay_seconds: int | None = Field(default=None, ge=1)
