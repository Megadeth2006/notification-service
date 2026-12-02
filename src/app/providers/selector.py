from abc import ABC, abstractmethod

from app.core.enums import Channel
from app.providers.base import BaseProvider


class ProviderSelector(ABC):
    @abstractmethod
    async def select(self, channel: Channel) -> BaseProvider:
        """Выбрать провайдера на одну попытку.

        Raises:
            NoProviderConfiguredError: для канала нет провайдеров.
            NoProviderAvailableError: сейчас отправить некому.
        """
