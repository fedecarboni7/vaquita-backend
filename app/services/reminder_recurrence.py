from calendar import monthrange
from datetime import date, datetime
from zoneinfo import ZoneInfo

from app.models.reminder import Reminder

ARGENTINA_TZ = ZoneInfo("America/Argentina/Buenos_Aires")


def get_argentina_today() -> date:
    return datetime.now(ARGENTINA_TZ).date()


def get_argentina_date(value: datetime) -> date:
    if value.tzinfo is None:
        return value.date()
    return value.astimezone(ARGENTINA_TZ).date()


def _created_date(reminder: Reminder) -> date:
    created_at = reminder.created_at
    if created_at.tzinfo is None:
        return created_at.date()
    return created_at.astimezone(ARGENTINA_TZ).date()


def due_dates_in_range(reminder: Reminder, start_date: date, end_date: date) -> list[date]:
    if start_date > end_date:
        return []

    first_date = max(start_date, _created_date(reminder))
    if first_date > end_date:
        return []

    due_dates: list[date] = []
    if reminder.frequency == "monthly":
        year, month = first_date.year, first_date.month
        while (year, month) <= (end_date.year, end_date.month):
            day = min(reminder.day_of_month, monthrange(year, month)[1])
            due_date = date(year, month, day)
            if first_date <= due_date <= end_date:
                due_dates.append(due_date)
            if month == 12:
                year += 1
                month = 1
            else:
                month += 1
        return due_dates

    if reminder.frequency != "yearly" or reminder.month is None:
        return []

    for year in range(first_date.year, end_date.year + 1):
        day = min(reminder.day_of_month, monthrange(year, reminder.month)[1])
        due_date = date(year, reminder.month, day)
        if first_date <= due_date <= end_date:
            due_dates.append(due_date)
    return due_dates
