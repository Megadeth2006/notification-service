from abc import ABC, abstractmethod
from collections.abc import Collection

from app.core.enums import Channel
from app.providers.base import BaseProvider


class ProviderSelector(ABC):
    @abstractmethod
    async def select(
        self,
        channel: Channel,
        avoid_provider_ids: Collection[int] = (),
    ) -> BaseProvider:
        """Выбрать провайдера на одну попытку.
        Кандитаты рассматриваются по is_active = true и priority.

        Провайдеры из avoid_provider_ids выбираются в последнюю очередь.

        Raises:
            NoProviderConfiguredError: для канала нет провайдеров.
            NoProviderAvailableError: сейчас отправить некому.
        """
