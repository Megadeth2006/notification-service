from abc import ABC, abstractmethod

from app.core.enums import Channel
from app.providers.schemas import DeliveryRequest, ProviderResult


class BaseProvider(ABC):
    def __init__(self, provider_id: int, name: str, channel: Channel) -> None:
        self.provider_id = provider_id
        self.name = name
        self.channel = channel

    @abstractmethod
    async def send(self, request: DeliveryRequest) -> ProviderResult:
        pass
