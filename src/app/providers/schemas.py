from pydantic import BaseModel

from app.core.enums import AttemptResult, Channel, DeliveryErrorCode


class DeliveryRequest(BaseModel):
    notification_id: int
    attempt: int
    channel: Channel
    recipient: str
    subject: str | None = None
    body: str


class ProviderResult(BaseModel):
    result: AttemptResult
    external_id: str | None = None
    error_code: DeliveryErrorCode | None = None
    error_message: str | None = None
    retry_after_seconds: int | None
