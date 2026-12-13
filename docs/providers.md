# Провайдеры доставки

## Контракты (`app.providers.base`, `app.providers.schemas`, `app.providers.selector`)

- `BaseProvider` — абстрактный базовый класс провайдера (`provider_id`, `name`, `channel`, метод `async send(request: DeliveryRequest) -> ProviderResult`).
- `DeliveryRequest` — входная модель для отправки (`notification_id`, `attempt`, `channel`, `recipient`, `subject`, `body`).
- `ProviderResult` — результат попытки (`AttemptResult`: `success` / `temporary_error` / `permanent_error`, `external_id`, `DeliveryErrorCode`, `error_message`, `retry_after_seconds`).
- `ProviderSelector` — абстрактный селектор провайдера по `channel` с поддержкой `avoid_provider_ids`. При невозможности выбора бросает `NoProviderConfiguredError` (постоянная ошибка) или `NoProviderAvailableError` (временная ошибка).

## Эмуляторы (`app.providers.mock`)

Для локальной разработки и тестирования реализован `MockProvider` и канальные классы `MockEmailProvider`, `MockSmsProvider`, `MockPushProvider`.

Каждый провайдер настраивается через `MockProviderConfig`:

- `priority` — приоритет при выборе;
- `delay_seconds` — эмуляция сетевой задержки (`asyncio.sleep`);
- `temporary_error_rate` и `permanent_error_rate` — вероятности временных и постоянных ошибок (в сумме `<= 1.0`);
- `rate_limit` и `rate_limit_window_seconds` — скользящий лимит запросов; при превышении возвращает `TEMPORARY_ERROR` с кодом `RATE_LIMITED` и заполненным `retry_after_seconds`.

Функция `create_default_providers()` создаёт по 2 настроенных эмулятора на каждый канал (`email-sendgrid` / `email-mailgun`, `sms-twilio` / `sms-smsc`, `push-fcm` / `push-apns`).

## Что дальше

Реализация `ProviderSelector` (выбор по приоритету, token bucket rate limiter, circuit breaker и failover на запасного провайдера) и подключение провайдеров в воркер.