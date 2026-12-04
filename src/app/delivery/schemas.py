from pydantic import BaseModel


class RetryDecision(BaseModel):
    should_retry: bool
    delay_seconds: int | None = None  # задан, только если should_retry=True
