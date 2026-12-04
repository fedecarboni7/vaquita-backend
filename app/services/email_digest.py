from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from app.models.notification import Notification


@dataclass(frozen=True)
class DigestReminder:
    title: str
    amount: Decimal | None
    currency: str | None


@dataclass(frozen=True)
class EmailDigestContent:
    cards: list[str] = field(default_factory=list)
    reminders: list[DigestReminder] = field(default_factory=list)

    @property
    def is_empty(self) -> bool:
        return not self.cards and not self.reminders


def build_email_digest(
    notifications: Iterable[Notification],
    *,
    today: date,
    email_reminders_enabled: bool,
    email_card_alerts_enabled: bool,
) -> EmailDigestContent | None:
    cards: list[str] = []
    reminders: list[DigestReminder] = []

    for notification in notifications:
        if notification.status != "pending" or notification.due_date != today:
            continue

        if notification.type == "card_due" and email_card_alerts_enabled:
            cards.append(notification.title)
        elif notification.type == "reminder" and email_reminders_enabled:
            reminders.append(
                DigestReminder(
                    title=notification.title,
                    amount=notification.amount,
                    currency=notification.currency,
                )
            )

    if not cards and not reminders:
        return None

    return EmailDigestContent(cards=cards, reminders=reminders)
