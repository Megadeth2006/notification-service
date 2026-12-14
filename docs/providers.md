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

## Выбор провайдера

`PriorityProviderSelector` реализует выбор провайдера с учётом доступности, приоритета и ранее использованных провайдеров.

При выборе учитываются:

- канал доставки;
- приоритет провайдера;
- ограничения частоты запросов (Token Bucket);
- состояние Circuit Breaker;
- список исключённых провайдеров `avoid_provider_ids`.

Если выбранный провайдер временно недоступен, селектор позволяет переключиться на другого доступного провайдера того же канала (failover).

### Circuit Breaker

Circuit Breaker защищает провайдеров, которые регулярно завершают запросы ошибками, от дальнейшей нагрузки.

Используются три состояния:

- `CLOSED` — запросы разрешены, ошибки учитываются.
- `OPEN` — провайдер временно исключён из выбора.
- `HALF_OPEN` — допускается пробный запрос для проверки восстановления провайдера.

Для пробного запроса используется механизм probe. Если выполнение прерывается до завершения, probe освобождается, чтобы следующий запрос мог повторно проверить провайдера.

## Интеграция с Worker

Worker использует `PriorityProviderSelector` для выбора провайдера перед отправкой уведомления.

При повторной попытке доставки ранее использованные провайдеры могут исключаться из выбора через `avoid_provider_ids`. Это позволяет при наличии альтернативы переключиться на другого провайдера, а не повторять запрос через тот же сервис.