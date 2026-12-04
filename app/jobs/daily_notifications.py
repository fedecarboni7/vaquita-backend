import argparse
import asyncio
import logging
import sys
import uuid
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass
from datetime import date
from typing import Literal
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.database import async_session_factory, engine
from app.models.email_digest import EmailDigest
from app.models.notification import Notification
from app.models.user import User
from app.services.email import send_email_result
from app.services.email_digest import build_email_digest
from app.services.email_templates import digest_email
from app.services.notification_generation import generate_pending_notifications
from app.services.reminder_recurrence import get_argentina_today

logger = logging.getLogger(__name__)

DigestSender = Callable[[str, str, str, str], Awaitable[bool]]
UserOutcome = Literal["sent", "would_send", "skipped", "failed"]


@dataclass
class JobSummary:
    users_processed: int = 0
    emails_sent: int = 0
    would_send: int = 0
    skipped_unverified: int = 0
    skipped_no_preferences: int = 0
    skipped_already_sent_today: int = 0
    skipped_nothing_due: int = 0
    failed: int = 0

    @property
    def skipped(self) -> int:
        return (
            self.skipped_unverified
            + self.skipped_no_preferences
            + self.skipped_already_sent_today
            + self.skipped_nothing_due
        )


async def _process_user(
    user_id: UUID,
    *,
    digest_date: date,
    sender: DigestSender,
    dry_run: bool,
    session_factory: async_sessionmaker[AsyncSession],
) -> tuple[UserOutcome, str | None]:
    async with session_factory() as session:
        user = await session.get(User, user_id)
        if user is None or not user.email_verified:
            return "skipped", "unverified"

        if not dry_run:
            await generate_pending_notifications(session, user.id, today=digest_date)

        if not user.email_reminders_enabled and not user.email_card_alerts_enabled:
            return "skipped", "no_preferences"

        already_sent = await session.scalar(
            select(EmailDigest.id).where(
                EmailDigest.user_id == user.id,
                EmailDigest.digest_date == digest_date,
            )
        )
        if already_sent is not None:
            return "skipped", "already_sent_today"

        notifications = list(
            (
                await session.execute(
                    select(Notification).where(
                        Notification.user_id == user.id,
                        Notification.status == "pending",
                        Notification.due_date == digest_date,
                    )
                )
            )
            .scalars()
            .all()
        )
        digest = build_email_digest(
            notifications,
            today=digest_date,
            email_reminders_enabled=user.email_reminders_enabled,
            email_card_alerts_enabled=user.email_card_alerts_enabled,
        )
        if digest is None:
            return "skipped", "nothing_due"

        if dry_run:
            return "would_send", None

        content = digest_email(digest, today=digest_date)
        try:
            sent = await sender(user.email, content.subject, content.html, content.text)
        except Exception:
            logger.exception("No se pudo enviar el resumen diario")
            return "failed", None
        if not sent:
            return "failed", None

        session.add(EmailDigest(id=uuid.uuid4(), user_id=user.id, digest_date=digest_date))
        try:
            await session.commit()
        except IntegrityError:
            await session.rollback()
            return "skipped", "already_sent_today"
        return "sent", None


async def run_daily_notifications(
    *,
    today: date | None = None,
    sender: DigestSender = send_email_result,
    dry_run: bool = False,
    only_email: str | None = None,
    user_ids: Iterable[UUID] | None = None,
    session_factory: async_sessionmaker[AsyncSession] = async_session_factory,
) -> JobSummary:
    """Run the daily digest for every user (or the given subset).

    ``user_ids`` is an optional internal scope used by tests; production runs
    leave it as ``None`` and process every user.
    """
    digest_date = today or get_argentina_today()
    summary = JobSummary()

    async with session_factory() as session:
        query = select(User.id)
        if only_email is not None:
            query = query.where(func.lower(User.email) == only_email.strip().lower())
        if user_ids is not None:
            query = query.where(User.id.in_(list(user_ids)))
        user_ids_result = list((await session.execute(query)).scalars().all())

    for user_id in user_ids_result:
        summary.users_processed += 1
        try:
            outcome, skip_reason = await _process_user(
                user_id,
                digest_date=digest_date,
                sender=sender,
                dry_run=dry_run,
                session_factory=session_factory,
            )
        except Exception:
            logger.exception("Error al procesar un usuario en el resumen diario")
            summary.failed += 1
            continue

        if outcome == "sent":
            summary.emails_sent += 1
        elif outcome == "would_send":
            summary.would_send += 1
        elif outcome == "failed":
            summary.failed += 1
        elif outcome == "skipped":
            if skip_reason == "unverified":
                summary.skipped_unverified += 1
            elif skip_reason == "no_preferences":
                summary.skipped_no_preferences += 1
            elif skip_reason == "already_sent_today":
                summary.skipped_already_sent_today += 1
            else:
                summary.skipped_nothing_due += 1

    summary_line = (
        "resumen_job=notifications_diarias "
        f"modo={'dry_run' if dry_run else 'envio_real'} "
        f"usuarios_procesados={summary.users_processed} "
        f"emails_enviados={summary.emails_sent} "
        f"emails_por_enviar={summary.would_send} "
        f"omitidos_sin_verificar={summary.skipped_unverified} "
        f"omitidos_sin_preferencias={summary.skipped_no_preferences} "
        f"omitidos_ya_enviados_hoy={summary.skipped_already_sent_today} "
        f"omitidos_sin_vencimientos_hoy={summary.skipped_nothing_due} "
        f"fallidos={summary.failed}"
    )
    logger.info(summary_line)
    return summary


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Envía el resumen diario de vencimientos por email.")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Calcula cuántos mails se enviarían sin enviarlos ni escribir nada; tampoco genera notificaciones nuevas.",
    )
    parser.add_argument("--only-email", type=str, default=None, help="Restringe el envío a un solo email.")
    return parser.parse_args(argv)


async def _main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    try:
        summary = await run_daily_notifications(dry_run=args.dry_run, only_email=args.only_email)
    finally:
        await engine.dispose()
    return 1 if summary.failed > 0 else 0


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, stream=sys.stdout, format="%(message)s")
    raise SystemExit(asyncio.run(_main()))
