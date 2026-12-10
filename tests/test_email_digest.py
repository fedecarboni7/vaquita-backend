from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from uuid import uuid4

from app.config import settings
from app.models.notification import Notification
from app.services.email_digest import DigestReminder, EmailDigestContent, build_email_digest
from app.services.email_templates import digest_email

TODAY = date(2026, 12, 4)


def _notification(
    *,
    notification_type: str,
    title: str,
    due_date: date = TODAY,
    status: str = "pending",
    amount: Decimal | None = None,
    currency: str | None = None,
    read_at: datetime | None = None,
    snoozed_until: date | None = None,
) -> Notification:
    return Notification(
        id=uuid4(),
        user_id=uuid4(),
        type=notification_type,
        status=status,
        due_date=due_date,
        title=title,
        amount=amount,
        currency=currency,
        read_at=read_at,
        snoozed_until=snoozed_until,
    )


def test_digest_respects_each_preference_independently() -> None:
    notifications = [
        _notification(notification_type="card_due", title="Visa"),
        _notification(notification_type="reminder", title="Alquiler"),
    ]

    reminders_only = build_email_digest(
        notifications,
        today=TODAY,
        email_reminders_enabled=True,
        email_card_alerts_enabled=False,
    )
    assert reminders_only is not None
    assert reminders_only.cards == []
    assert reminders_only.reminders == [DigestReminder(title="Alquiler", amount=None, currency=None)]

    cards_only = build_email_digest(
        notifications,
        today=TODAY,
        email_reminders_enabled=False,
        email_card_alerts_enabled=True,
    )
    assert cards_only is not None
    assert cards_only.cards == ["Visa"]
    assert cards_only.reminders == []

    assert (
        build_email_digest(
            notifications,
            today=TODAY,
            email_reminders_enabled=False,
            email_card_alerts_enabled=False,
        )
        is None
    )


def test_digest_includes_read_pending_card_and_excludes_dismissed() -> None:
    notifications = [
        _notification(
            notification_type="card_due",
            title="Visa",
            read_at=datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc),
        ),
        _notification(notification_type="card_due", title="Mastercard", status="dismissed"),
    ]

    digest = build_email_digest(
        notifications,
        today=TODAY,
        email_reminders_enabled=False,
        email_card_alerts_enabled=True,
    )

    assert digest is not None
    assert digest.cards == ["Visa"]
    assert digest.reminders == []


def test_digest_includes_snoozed_pending_card_due_today() -> None:
    notifications = [
        _notification(notification_type="card_due", title="Visa", snoozed_until=TODAY),
    ]

    digest = build_email_digest(
        notifications,
        today=TODAY,
        email_reminders_enabled=False,
        email_card_alerts_enabled=True,
    )

    assert digest is not None
    assert digest.cards == ["Visa"]


def test_digest_includes_only_pending_items_due_today() -> None:
    notifications = [
        _notification(notification_type="reminder", title="Hoy"),
        _notification(notification_type="reminder", title="Mañana", due_date=TODAY + timedelta(days=1)),
        _notification(notification_type="reminder", title="Ayer", due_date=TODAY - timedelta(days=1)),
        _notification(notification_type="reminder", title="Registrado", status="registered"),
        _notification(notification_type="reminder", title="Descartado", status="dismissed"),
    ]

    digest = build_email_digest(
        notifications,
        today=TODAY,
        email_reminders_enabled=True,
        email_card_alerts_enabled=True,
    )

    assert digest is not None
    assert digest.reminders == [DigestReminder(title="Hoy", amount=None, currency=None)]


def test_digest_groups_several_cards_into_one_result() -> None:
    notifications = [
        _notification(notification_type="card_due", title="Visa"),
        _notification(notification_type="card_due", title="Mastercard"),
        _notification(notification_type="card_due", title="Amex"),
    ]

    digest = build_email_digest(
        notifications,
        today=TODAY,
        email_reminders_enabled=False,
        email_card_alerts_enabled=True,
    )

    assert digest is not None
    assert digest.cards == ["Visa", "Mastercard", "Amex"]
    assert digest.reminders == []


def test_digest_keeps_reminder_amount_and_currency() -> None:
    notifications = [
        _notification(
            notification_type="reminder",
            title="Internet",
            amount=Decimal("15000.00"),
            currency="ARS",
        )
    ]

    digest = build_email_digest(
        notifications,
        today=TODAY,
        email_reminders_enabled=True,
        email_card_alerts_enabled=False,
    )

    assert digest is not None
    assert digest.reminders == [DigestReminder(title="Internet", amount=Decimal("15000.00"), currency="ARS")]


def test_digest_is_empty_when_nothing_qualifies() -> None:
    notifications = [
        _notification(notification_type="card_due", title="Visa", due_date=TODAY + timedelta(days=1)),
        _notification(notification_type="reminder", title="Alquiler", due_date=TODAY - timedelta(days=1)),
    ]

    assert (
        build_email_digest(
            notifications,
            today=TODAY,
            email_reminders_enabled=True,
            email_card_alerts_enabled=True,
        )
        is None
    )
    assert (
        build_email_digest(
            [],
            today=TODAY,
            email_reminders_enabled=True,
            email_card_alerts_enabled=True,
        )
        is None
    )


def test_digest_email_subject_and_html_escape() -> None:
    digest = EmailDigestContent(
        cards=["Visa <Gold> & Co"],
        reminders=[DigestReminder(title='<b>x</b> & "y"', amount=Decimal("1750.00"), currency="USD")],
    )

    content = digest_email(digest, today=TODAY)

    assert content.subject == "Hoy tenés 2 vencimientos"
    assert "&lt;b&gt;x&lt;/b&gt; &amp; &quot;y&quot;" in content.html
    assert '<b>x</b> & "y"' not in content.html
    assert "Visa &lt;Gold&gt; &amp; Co" in content.html
    assert "US$ 1.750,00" in content.html
    assert f"{settings.FRONTEND_URL.rstrip('/')}/settings" in content.html
    assert "Abrir Vaquita" in content.html
    assert "Recibís este mail porque activaste los avisos por email." in content.html


def test_digest_email_sections_present_or_absent() -> None:
    cards_only = digest_email(EmailDigestContent(cards=["Visa"]), today=TODAY)
    assert "Tarjetas" in cards_only.html
    assert "Recordatorios" not in cards_only.html
    assert cards_only.subject == "Hoy tenés 1 vencimiento"

    reminders_only = digest_email(
        EmailDigestContent(reminders=[DigestReminder(title="Alquiler", amount=None, currency=None)]),
        today=TODAY,
    )
    assert "Recordatorios" in reminders_only.html
    assert "Tarjetas" not in reminders_only.html
    assert reminders_only.subject == "Hoy tenés 1 vencimiento"


def test_digest_email_preheader_summarizes_first_items() -> None:
    content = digest_email(
        EmailDigestContent(
            cards=["Visa Test"],
            reminders=[DigestReminder(title="Alquiler", amount=Decimal("15000.00"), currency="ARS")],
        ),
        today=TODAY,
    )

    assert "Visa Test y 1 recordatorio más" in content.html
    assert "mso-hide:all" in content.html

    reminders_only = digest_email(
        EmailDigestContent(reminders=[DigestReminder(title="Internet", amount=None, currency=None)]),
        today=TODAY,
    )
    assert ">Internet</div>" in reminders_only.html


def test_digest_email_plain_text_and_es_ar_formatting() -> None:
    content = digest_email(
        EmailDigestContent(
            cards=["Visa"],
            reminders=[
                DigestReminder(title="Alquiler", amount=Decimal("1234.56"), currency="ARS"),
                DigestReminder(title="Netflix", amount=Decimal("17.50"), currency="USD"),
            ],
        ),
        today=date(2026, 12, 4),
    )

    assert content.subject == "Hoy tenés 3 vencimientos"
    assert "Viernes 4 de diciembre" in content.html
    assert "$ 1.234,56" in content.html
    assert "US$ 17,50" in content.html

    lines = content.text.splitlines()
    assert lines[0] == "Viernes 4 de diciembre"
    assert lines[1] == "Hoy tenés 3 vencimientos"
    assert "- Visa — Vence hoy" in lines
    assert "- Alquiler — $ 1.234,56" in lines
    assert "- Netflix — US$ 17,50" in lines
    assert lines[-1] == f"Abrir Vaquita: {settings.FRONTEND_URL.rstrip('/')}"


def test_digest_email_uses_email_safe_markup() -> None:
    content = digest_email(EmailDigestContent(cards=["Visa"]), today=TODAY)
    html = content.html.lower()

    assert 'role="presentation"' in html
    assert 'name="color-scheme" content="light"' in html
    assert "#f1f1ee" in html
    assert "#ffffff" in html
    assert "#e6e6e2" in html
    assert "max-width:520px" in html
    assert "border-radius:12px" in html
    assert "background-color:#1a1a1a" in html
    assert "border-radius:8px" in html
    assert "#fdf3d9" in html
    assert "#8a5a00" in html
    assert "<img" not in html
    assert "<script" not in html
