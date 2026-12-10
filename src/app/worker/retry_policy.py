from app.core.enums import AttemptResult
from app.delivery.retry import RetryPolicy
from app.delivery.schemas import RetryDecision
from app.providers.schemas import ProviderResult


class ExponentialBackoffRetryPolicy(RetryPolicy):
    def __init__(
        self,
        max_attempts: int = 5,
        base_delay_seconds: int = 5,
        max_delay_seconds: int = 60,
    ) -> None:
        if max_attempts < 1:
            raise ValueError("max_attempts must be at least 1")

        if base_delay_seconds < 1:
            raise ValueError("base_delay_seconds must be positive")

        if max_delay_seconds < base_delay_seconds:
            raise ValueError("max_delay_seconds must be >= base_delay_seconds")

        self.max_attempts = max_attempts
        self.base_delay_seconds = base_delay_seconds
        self.max_delay_seconds = max_delay_seconds

    def decide(
        self,
        result: ProviderResult,
        attempt_number: int,
    ) -> RetryDecision:
        if attempt_number < 1:
            raise ValueError("attempt_number must be at least 1")

        if result.result != AttemptResult.TEMPORARY_ERROR:
            return RetryDecision(should_retry=False)

        if attempt_number >= self.max_attempts:
            return RetryDecision(should_retry=False)

        delay = min(
            self.base_delay_seconds * (2 ** (attempt_number - 1)),
            self.max_delay_seconds,
        )

        if result.retry_after_seconds is not None:
            delay = max(delay, result.retry_after_seconds)

        return RetryDecision(
            should_retry=True,
            delay_seconds=delay,
        )
