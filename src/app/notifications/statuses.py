from enum import StrEnum


class NotificationStatus(StrEnum):
    CREATED = "created"
    QUEUED = "queued"

    SENDING = "sending"
    RETRYING = "retrying"

    DELIVERED = "delivered"
    FAILED = "failed"
