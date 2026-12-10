from typing import Self

from pydantic import BaseModel, model_validator


class RetryDecision(BaseModel):
    should_retry: bool
    delay_seconds: int | None = None  # задан, только если should_retry=True

    @model_validator(mode="after")
    def validate_delay(self) -> Self:
        if self.should_retry and self.delay_seconds is None:
            raise ValueError("delay_seconds is required when should_retry=True")

        if not self.should_retry and self.delay_seconds is not None:
            raise ValueError("delay_seconds must be None when should_retry=False")

        if self.delay_seconds is not None and self.delay_seconds <= 0:
            raise ValueError("delay_seconds must be positive")

        return self
