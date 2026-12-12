# Очереди и воркер

Как запустить процессы, описано в [README](../README.md).

## Топология RabbitMQ

Объявляется автоматически при старте (`declare_topology`):

- основной durable direct exchange `notifications`;
- три основные durable очереди: `notifications.email`, `notifications.sms`, `notifications.push` (routing key = имя канала);
- три retry durable очереди: `notifications.email.retry`, `notifications.sms.retry`, `notifications.push.retry` (routing key = `<channel>.retry`);
- dead-letter exchange `notifications.dlx` (durable direct) и очередь `notifications.dlq` (routing key = `dead`).

Механизм отложенных повторов и DLQ:

- retry-очереди настроены с `x-dead-letter-exchange: notifications` и `x-dead-letter-routing-key: <channel>`. При публикации в retry-очередь задаётся per-message `expiration` (`delay_seconds`), после истечения которого RabbitMQ возвращает сообщение в основную очередь;
- основные очереди настроены с `x-dead-letter-exchange: notifications.dlx` и `x-dead-letter-routing-key: dead`. Отклонённые без возврата сообщения (`reject(requeue=False)`) попадают в `notifications.dlq`.

Формат задания:

```json
{"notification_id": 123, "channel": "sms", "attempt": 1}
```

## Relay (публикация outbox)

1. Выбирает неопубликованное событие через `FOR UPDATE SKIP LOCKED`.
2. Переводит уведомление из `created` в `queued`.
3. Отправляет persistent-сообщение с `mandatory=True` и publisher confirms.
4. После подтверждения коммитит статус и `published_at`.

При ошибке публикации транзакция откатывается, следующая попытка выполняется через секунду. Пустой outbox тоже проверяется раз в секунду.

Можно запускать несколько relay одновременно: заблокированные события пропускаются.

## Политика повторов (ExponentialBackoffRetryPolicy)
### Вызывается при неудачной попытке доставки (RetryPolicy.decide(result, attempt_number)):
- при PERMANENT_ERROR или достижении max_attempts (по умолчанию 5) возвращает should_retry=False (задача уходит в DLQ);
- при TEMPORARY_ERROR и наличии оставшихся попыток считает экспоненциальную задержку min(base_delay * 2^(attempt - 1), max_delay) (по умолчанию base=5 сек, max=60 сек);
- если провайдер вернул retry_after_seconds, итоговая задержка выбирается как max(delay, retry_after_seconds).
## Воркер

Получает по одному сообщению, без автоматического ack.

1. Переход из `created` или `queued` в `sending` выполняется условным `UPDATE`.
2. Транзакция коммитится.
3. Только после коммита отправляется ack.

Переход из `created` допустим на случай, когда публикация дошла до RabbitMQ, а коммит relay не подтвердился. Повторная публикация outbox не откатывает `sending` обратно в `queued`.

### Обработка нештатных случаев

| Ситуация | Поведение |
| --- | --- |
| задача для уведомления в `sending`, `delivered`, `failed` | ack без повторной обработки |
| уведомление отсутствует или канал в БД не совпадает | ack без изменения данных |
| невалидный JSON или неправильный канал в задании | отклоняется без возврата в очередь |
| БД недоступна | пауза секунда, затем nack: задача возвращается в очередь |

## Соединение с брокером

Транспорт использует `aio-pika.connect_robust` для восстановления соединений.
При первоначальном запуске PostgreSQL и RabbitMQ должны быть доступны.

## Гарантии и ограничения

- Потеря подтверждения или сбой до коммита допускают дубли сообщений. Защита от них находится в БД. Гарантии exactly-once для внешней доставки нет.
- Топология retry/DLQ, ExponentialBackoffRetryPolicy, контракты и эмуляторы провайдеров уже реализованы.