from abc import ABC, abstractmethod

from app.providers.schemas import DeliveryRequest, ProviderResult


class BaseProvider(ABC):
    @abstractmethod
    async def send(self, request: DeliveryRequest) -> ProviderResult:
        pass
