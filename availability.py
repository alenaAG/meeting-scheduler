from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from models import AvailabilitySetting


@dataclass(frozen=True)
class Slot:
    start: datetime
    end: datetime


@dataclass(frozen=True)
class TimeRange:
    start: datetime
    end: datetime


def parse_clock(value: str) -> time:
    hour, minute = [int(part) for part in value.split(":", 1)]
    return time(hour=hour, minute=minute)


def overlaps(left_start: datetime, left_end: datetime, right_start: datetime, right_end: datetime) -> bool:
    return left_start < right_end and right_start < left_end


def compute_daily_slots(
    day: date,
    setting: AvailabilitySetting,
    timezone_name: str,
    busy_ranges: list[TimeRange],
) -> list[Slot]:
    zone = ZoneInfo(timezone_name)
    start_local = datetime.combine(day, parse_clock(setting.start_time), zone)
    end_local = datetime.combine(day, parse_clock(setting.end_time), zone)
    duration = timedelta(minutes=setting.meeting_duration_minutes)
    buffer_gap = timedelta(minutes=setting.buffer_minutes)

    slots: list[Slot] = []
    cursor = start_local
    while cursor + duration <= end_local:
        candidate_end = cursor + duration
        blocked = any(overlaps(cursor, candidate_end, busy.start, busy.end) for busy in busy_ranges)
        if not blocked:
            slots.append(Slot(start=cursor, end=candidate_end))
        cursor += duration + buffer_gap
    return slots


def compute_free_slots(
    settings: list[AvailabilitySetting],
    busy_ranges: list[TimeRange],
    timezone_name: str,
    range_start: date,
    range_end: date,
) -> list[Slot]:
    zone = ZoneInfo(timezone_name)
    settings_by_day = {setting.day_of_week: setting for setting in settings}
    slots: list[Slot] = []

    current_day = range_start
    while current_day <= range_end:
        setting = settings_by_day.get(current_day.weekday())
        if setting is not None:
            local_busy = [
                TimeRange(
                    start=busy.start.astimezone(zone),
                    end=busy.end.astimezone(zone),
                )
                for busy in busy_ranges
                if busy.end.astimezone(zone).date() >= current_day
                and busy.start.astimezone(zone).date() <= current_day
            ]
            slots.extend(compute_daily_slots(current_day, setting, timezone_name, local_busy))
        current_day += timedelta(days=1)

    return slots
