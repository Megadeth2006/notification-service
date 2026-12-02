class ProviderSelectionError(Exception):
    pass


class NoProviderConfiguredError(ProviderSelectionError):
    """Для канала нет ни одного провайдера. Постоянная ошибка."""


class NoProviderAvailableError(ProviderSelectionError):
    """Провайдеры есть, но сейчас недоступны (лимит, отключены). Временная ошибка."""
