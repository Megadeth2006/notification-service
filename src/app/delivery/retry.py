from abc import ABC, abstractmethod

from app.delivery.schemas import RetryDecision
from app.providers.schemas import ProviderResult


class RetryPolicy(ABC):
    @abstractmethod
    def decide(self, result: ProviderResult, attempt_number: int) -> RetryDecision:
        """Вызывается только при неудаче.

        Постоянная ошибка или исчерпанные попытки: should_retry=False.
        Временная ошибка с оставшимися попытками: should_retry=True и delay_seconds.
        """
