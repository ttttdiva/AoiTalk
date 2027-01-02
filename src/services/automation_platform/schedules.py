"""Timezone-aware recurrence calculation; nonexistent local times are skipped."""
from calendar import monthrange
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from croniter import CroniterBadDateError, croniter
from .schemas import ScheduleTrigger

UTC = timezone.utc
SEARCH_DAYS = 366 * 6


def _local_instants(local, zone):
    # Round-trip rejects spring gaps and preserves both fall-back occurrences.
    found = set()
    for fold in (0, 1):
        utc = local.replace(tzinfo=zone, fold=fold).astimezone(UTC)
        if utc.astimezone(zone).replace(tzinfo=None) == local:
            found.add(utc)
    return sorted(found)


def _in_window(value, trigger, zone):
    return _clock_in_window(value.astimezone(zone).strftime('%H:%M'), trigger)


def _clock_in_window(current, trigger):
    if not trigger.window_start:
        return True
    start, end = trigger.window_start, trigger.window_end
    return start <= current < end if start < end else current >= start or current < end


def _calendar_day_matches(trigger, day):
    if trigger.mode == 'daily':
        return True
    if trigger.mode == 'weekly':
        return day.weekday() in trigger.weekdays
    month_day = monthrange(day.year, day.month)[1] if trigger.month_day == -1 else trigger.month_day
    return day.day == month_day


def _interval(trigger, boundary, zone, direction):
    anchor = trigger.at.astimezone(UTC) if trigger.at else datetime(1970, 1, 1, tzinfo=UTC)
    delta = timedelta(minutes=trigger.interval_minutes)
    count = (boundary - anchor) // delta
    if direction > 0:
        count = max(0, count + 1)
    for _ in range(SEARCH_DAYS * 1440 // trigger.interval_minutes + 1):
        if count < 0:
            return None
        try:
            candidate = anchor + count * delta
        except OverflowError:
            return None
        if _in_window(candidate, trigger, zone):
            return candidate
        count += direction
    return None


def _cron(trigger, boundary, zone, direction):
    wall_boundary = boundary.astimezone(zone).replace(tzinfo=None)
    start = wall_boundary - timedelta(days=direction)
    end = start + timedelta(days=SEARCH_DAYS * direction)
    iterator = croniter(trigger.cron, start, max_years_between_matches=6)
    if trigger.window_start:
        minutes, hours = iterator.expanded[:2]
        minutes = range(60) if minutes == ['*'] else minutes
        hours = range(24) if hours == ['*'] else hours
        if not any(_clock_in_window(f'{hour:02}:{minute:02}', trigger)
                   for hour in hours for minute in minutes):
            return None
    step = iterator.get_next if direction > 0 else iterator.get_prev
    best = None
    try:
        while True:
            local = step(datetime)
            if (local - end).total_seconds() * direction > 0:
                return best
            if best is not None and (local - best.astimezone(zone).replace(tzinfo=None)).total_seconds() * direction > 10800:
                return best
            for value in _local_instants(local, zone):
                valid = value > boundary if direction > 0 else value <= boundary
                if valid and _in_window(value, trigger, zone):
                    best = value if best is None else (min(best, value) if direction > 0 else max(best, value))
    except (CroniterBadDateError, OverflowError):
        return best


def _calendar(trigger, boundary, zone, direction):
    if not _clock_in_window(trigger.time, trigger):
        return None
    clock = time.fromisoformat(trigger.time)
    day = boundary.astimezone(zone).date() - timedelta(days=direction)
    for _ in range(SEARCH_DAYS):
        if _calendar_day_matches(trigger, day):
            values = _local_instants(datetime.combine(day, clock), zone)
            if direction < 0:
                values.reverse()
            for value in values:
                valid = value > boundary if direction > 0 else value <= boundary
                if valid and _in_window(value, trigger, zone):
                    return value
        day += timedelta(days=direction)
    return None


def _seek(trigger, boundary, direction):
    trigger = trigger if isinstance(trigger, ScheduleTrigger) else ScheduleTrigger.model_validate(trigger)
    if boundary.tzinfo is None or boundary.utcoffset() is None:
        raise ValueError('boundary must include a timezone')
    boundary = boundary.astimezone(UTC)
    zone = ZoneInfo(trigger.timezone)
    if trigger.mode == 'once':
        instant = trigger.at.astimezone(UTC)
        valid = instant > boundary if direction > 0 else instant <= boundary
        return instant if valid and _in_window(instant, trigger, zone) else None
    if trigger.mode == 'interval':
        return _interval(trigger, boundary, zone, direction)
    if trigger.mode == 'cron':
        return _cron(trigger, boundary, zone, direction)
    return _calendar(trigger, boundary, zone, direction)


def next_schedule(trigger, after):
    """Return the next UTC instant strictly after an aware datetime, or None."""
    return _seek(trigger, after, 1)


def latest_schedule(trigger, through):
    """Return the latest UTC scheduled instant up to and including through."""
    return _seek(trigger, through, -1)
