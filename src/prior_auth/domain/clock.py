"""Time helpers: the simulated clock and business-day deadline math.

The kit's world starts at KIT_TODAY. Real time is compressed: one simulated day passes in
``day_seconds`` real seconds. Converting between the two lives here, in one place, so the
workflow (which must use workflow.now()) and the in-process runner share the same math.
"""

from datetime import date, datetime, timedelta

BUSINESS_DAYS_BEFORE_APPOINTMENT = 2  # the group's target: authorization on file 2 business days ahead


def parse_dt(value: str) -> datetime:
    """Parse an ISO datetime, tolerating the kit's unpadded hours (e.g. 'T9:11:00')."""
    text = value.strip()
    if "T" in text:
        day, _, rest = text.partition("T")
        hour, sep, tail = rest.partition(":")
        if sep and len(hour) == 1:
            text = f"{day}T0{hour}:{tail}"
    return datetime.fromisoformat(text)


def sim_now(real_now: datetime, real_anchor: str, sim_anchor: str, day_seconds: float) -> datetime:
    elapsed = (real_now - parse_dt(real_anchor)).total_seconds()
    return parse_dt(sim_anchor) + timedelta(days=elapsed / day_seconds)


def subtract_business_days(day: date, n: int) -> date:
    """Step back n weekdays (Mon-Fri). Holidays are out of scope for the exercise."""
    current = day
    remaining = n
    while remaining > 0:
        current -= timedelta(days=1)
        if current.weekday() < 5:
            remaining -= 1
    return current


def add_business_days(day: date, n: int) -> date:
    current = day
    remaining = n
    while remaining > 0:
        current += timedelta(days=1)
        if current.weekday() < 5:
            remaining -= 1
    return current


def auth_deadline(appointment_at: str) -> date:
    """Authorization must be on file by this date: appointment minus 2 business days."""
    return subtract_business_days(parse_dt(appointment_at).date(), BUSINESS_DAYS_BEFORE_APPOINTMENT)


def days_between(start: datetime, end_day: date) -> float:
    """Fractional days from ``start`` to the end of ``end_day`` in start's timezone."""
    end = datetime.combine(end_day, datetime.max.time()).replace(tzinfo=start.tzinfo)
    return (end - start).total_seconds() / 86400.0
