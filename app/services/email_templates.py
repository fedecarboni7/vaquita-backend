from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from html import escape
from urllib.parse import quote

from app.config import settings
from app.services.email_digest import EmailDigestContent
from app.services.reminder_recurrence import get_argentina_today

_WEEKDAYS = (
    "lunes",
    "martes",
    "miércoles",
    "jueves",
    "viernes",
    "sábado",
    "domingo",
)
_MONTHS = (
    "enero",
    "febrero",
    "marzo",
    "abril",
    "mayo",
    "junio",
    "julio",
    "agosto",
    "septiembre",
    "octubre",
    "noviembre",
    "diciembre",
)
_FONT_STACK = "-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif"


@dataclass(frozen=True)
class EmailContent:
    subject: str
    html: str
    text: str


def _link(path: str, raw_token: str) -> str:
    return f"{settings.FRONTEND_URL.rstrip('/')}/{path}?token={quote(raw_token)}"


def _format_amount(amount: Decimal | None, currency: str | None) -> str | None:
    if amount is None:
        return None
    formatted = f"{amount:,.2f}".replace(",", "\0").replace(".", ",").replace("\0", ".")
    if currency == "ARS":
        return f"$ {formatted}"
    if currency == "USD":
        return f"US$ {formatted}"
    return formatted


def _format_date(value: date) -> str:
    weekday = _WEEKDAYS[value.weekday()]
    return f"{weekday.capitalize()} {value.day} de {_MONTHS[value.month - 1]}"


def _preheader(digest: EmailDigestContent) -> str:
    if not digest.cards:
        if len(digest.reminders) == 1:
            return digest.reminders[0].title
        return f"{len(digest.reminders)} recordatorios de hoy"
    if not digest.reminders:
        if len(digest.cards) == 1:
            return digest.cards[0]
        return f"{len(digest.cards)} tarjetas que vencen hoy"
    if len(digest.cards) == 1:
        count = len(digest.reminders)
        return f"{digest.cards[0]} y {count} recordatorio{'s' if count != 1 else ''} más"
    count = len(digest.cards) - 1 + len(digest.reminders)
    return f"{digest.cards[0]} y {count} vencimiento{'s' if count != 1 else ''} más"


def verification_email(raw_token: str) -> EmailContent:
    link = _link("verify-email", raw_token)
    safe_link = escape(link)
    return EmailContent(
        subject="Verificá tu mail en vaquita",
        html=f'<p>Hola,</p><p>Verificá tu mail para empezar a usar vaquita:</p><p><a href="{safe_link}">Verificar mi mail</a></p>',
        text=f"Hola,\n\nVerificá tu mail para empezar a usar vaquita:\n{link}",
    )


def password_reset_email(raw_token: str) -> EmailContent:
    link = _link("reset-password", raw_token)
    safe_link = escape(link)
    return EmailContent(
        subject="Restablecé tu contraseña de vaquita",
        html=f'<p>Hola,</p><p>Usá este link para elegir una nueva contraseña:</p><p><a href="{safe_link}">Restablecer contraseña</a></p>',
        text=f"Hola,\n\nUsá este link para elegir una nueva contraseña:\n{link}",
    )


def digest_email(digest: EmailDigestContent, *, today: date | None = None) -> EmailContent:
    digest_date = today or get_argentina_today()
    item_count = len(digest.cards) + len(digest.reminders)
    noun = "vencimiento" if item_count == 1 else "vencimientos"
    title = f"Hoy tenés {item_count} {noun}"
    date_label = _format_date(digest_date)
    app_url = settings.FRONTEND_URL.rstrip("/")
    settings_url = f"{app_url}/settings"
    safe_app_url = escape(app_url)
    safe_settings_url = escape(settings_url)

    html_parts = [
        '<!doctype html><html lang="es-AR"><head><meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width, initial-scale=1">',
        '<meta name="color-scheme" content="light">',
        '<meta name="supported-color-schemes" content="light">',
        f"<title>{escape(title)}</title></head>",
        f'<body style="margin:0; padding:0; background-color:#f1f1ee; font-family:{_FONT_STACK}; color:#1a1a1a;">',
        '<div style="display:none; font-size:1px; color:#ffffff; line-height:1px; max-height:0; max-width:0; '
        'opacity:0; overflow:hidden; mso-hide:all;">'
        f"{escape(_preheader(digest))}</div>",
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" bgcolor="#f1f1ee" '
        'style="width:100%; background-color:#f1f1ee; border-collapse:collapse;">',
        '<tr><td align="center" style="padding:24px 12px 12px 12px;">'
        '<span style="font-size:14px; font-weight:500; letter-spacing:0.02em; color:#55554f;">vaquita</span>'
        "</td></tr>",
        '<tr><td align="center" style="padding:0 12px;">',
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" '
        'style="width:100%; max-width:520px; background-color:#ffffff; border:1px solid #e6e6e2; '
        'border-radius:12px; border-collapse:separate;">',
        '<tr><td style="padding:24px 24px 8px 24px;">'
        f'<p style="margin:0; font-size:11px; text-transform:uppercase; letter-spacing:0.08em; '
        f'color:#8a8a85;">{escape(date_label)}</p>'
        f'<h1 style="margin:8px 0 0 0; font-size:22px; font-weight:500; line-height:1.3; color:#1a1a1a;">'
        f"{escape(title)}</h1></td></tr>",
    ]

    if digest.cards:
        html_parts.append(
            '<tr><td style="padding:16px 24px 0 24px;">'
            '<p style="margin:0 0 8px 0; font-size:11px; text-transform:uppercase; letter-spacing:0.08em; '
            'color:#8a8a85;">Tarjetas</p>'
            '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" '
            'style="width:100%;">'
        )
        for index, card_name in enumerate(digest.cards):
            divider = "border-top:1px solid #eeeeea; " if index > 0 else ""
            html_parts.append(
                "<tr>"
                f'<td style="padding:10px 0; {divider}font-size:14px; line-height:1.4; '
                f'color:#1a1a1a;">{escape(card_name)}</td>'
                f'<td align="right" style="padding:10px 0; {divider}white-space:nowrap;">'
                '<span style="display:inline-block; padding:3px 8px; border-radius:999px; background-color:#fdf3d9; '
                'color:#8a5a00; font-size:11px;">Vence hoy</span>'
                "</td></tr>"
            )
        html_parts.append("</table></td></tr>")

    if digest.reminders:
        html_parts.append(
            '<tr><td style="padding:16px 24px 0 24px;">'
            '<p style="margin:0 0 8px 0; font-size:11px; text-transform:uppercase; letter-spacing:0.08em; '
            'color:#8a8a85;">Recordatorios</p>'
            '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" '
            'style="width:100%;">'
        )
        for index, reminder in enumerate(digest.reminders):
            divider = "border-top:1px solid #eeeeea; " if index > 0 else ""
            amount = _format_amount(reminder.amount, reminder.currency)
            amount_cell = (
                f'<td align="right" style="padding:10px 0 10px 8px; {divider}font-size:14px; '
                f'font-weight:500; color:#1a1a1a; white-space:nowrap;">{escape(amount)}</td>'
                if amount
                else f'<td style="padding:10px 0; {divider}"></td>'
            )
            html_parts.append(
                "<tr>"
                f'<td style="padding:10px 0; {divider}font-size:14px; line-height:1.4; '
                f'color:#1a1a1a;">{escape(reminder.title)}</td>'
                f"{amount_cell}</tr>"
            )
        html_parts.append("</table></td></tr>")

    html_parts.extend(
        [
            '<tr><td align="center" style="padding:20px 24px 24px 24px;">'
            '<table role="presentation" cellspacing="0" cellpadding="0" border="0" align="center" '
            'style="margin:0 auto;">'
            '<tr><td align="center" bgcolor="#1a1a1a" style="border-radius:8px; background-color:#1a1a1a;">'
            f'<a href="{safe_app_url}" target="_blank" style="display:inline-block; padding:11px 18px; '
            f"font-family:{_FONT_STACK}; font-size:14px; font-weight:500; color:#ffffff; "
            f'text-decoration:none; border-radius:8px;">Abrir Vaquita</a>'
            "</td></tr></table></td></tr>",
            "</table></td></tr>",
            '<tr><td align="center" style="padding:16px 12px 24px 12px;">'
            '<p style="margin:0 0 4px 0; font-size:11px; color:#8a8a85;">'
            "Recibís este mail porque activaste los avisos por email.</p>"
            '<p style="margin:0; font-size:11px;">'
            f'<a href="{safe_settings_url}" style="color:#6b6b66; text-decoration:underline;">'
            "Cambiar en Configuración</a></p>"
            "</td></tr>",
            "</table></body></html>",
        ]
    )

    text_parts = [date_label, title, ""]
    if digest.cards:
        text_parts.extend(["Tarjetas"])
        text_parts.extend(f"- {card_name} — Vence hoy" for card_name in digest.cards)
        text_parts.append("")
    if digest.reminders:
        text_parts.append("Recordatorios")
        for reminder in digest.reminders:
            amount = _format_amount(reminder.amount, reminder.currency)
            text_parts.append(f"- {reminder.title} — {amount}" if amount else f"- {reminder.title}")
        text_parts.append("")
    text_parts.extend(
        [
            "Recibís este mail porque activaste los avisos por email.",
            f"Cambiar en Configuración: {settings_url}",
            f"Abrir Vaquita: {app_url}",
        ]
    )

    return EmailContent(
        subject=title,
        html="".join(html_parts),
        text="\n".join(text_parts),
    )
