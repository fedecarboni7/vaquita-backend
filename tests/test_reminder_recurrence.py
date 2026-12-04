from datetime import date, datetime, timezone
from uuid import uuid4

import pytest

from app.models.reminder import Reminder
from app.services.reminder_recurrence import due_dates_in_range


def _reminder(*, frequency: str, day: int, month: int | None = None, created_at: datetime | None = None) -> Reminder:
    return Reminder(
        id=uuid4(),
        user_id=uuid4(),
        title="Service",
        frequency=frequency,
        day_of_month=day,
        month=month,
        created_at=created_at or datetime(2020, 1, 1, tzinfo=timezone.utc),
    )


@pytest.mark.parametrize(
    ("year", "month", "day", "expected"),
    [
        (2026, 1, 31, date(2026, 1, 31)),
        (2026, 4, 31, date(2026, 4, 30)),
        (2026, 2, 31, date(2026, 2, 28)),
        (2024, 2, 31, date(2024, 2, 29)),
    ],
)
def test_monthly_due_dates_clamp_to_month_end(year: int, month: int, day: int, expected: date) -> None:
    reminder = _reminder(frequency="monthly", day=day)

    assert due_dates_in_range(reminder, expected, expected) == [expected]


def test_yearly_february_29_clamps_in_non_leap_year() -> None:
    reminder = _reminder(frequency="yearly", day=29, month=2)

    assert due_dates_in_range(reminder, date(2025, 1, 1), date(2025, 12, 31)) == [date(2025, 2, 28)]


def test_yearly_due_dates_return_only_configured_month() -> None:
    reminder = _reminder(frequency="yearly", day=15, month=7)

    assert due_dates_in_range(reminder, date(2025, 1, 1), date(2026, 12, 31)) == [
        date(2025, 7, 15),
        date(2026, 7, 15),
    ]


def test_due_dates_never_precede_reminder_creation_date() -> None:
    reminder = _reminder(
        frequency="monthly",
        day=1,
        created_at=datetime(2026, 1, 15, 12, tzinfo=timezone.utc),
    )

    assert due_dates_in_range(reminder, date(2026, 1, 1), date(2026, 3, 31)) == [
        date(2026, 2, 1),
        date(2026, 3, 1),
    ]
