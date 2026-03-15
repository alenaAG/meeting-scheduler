from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from typing import Iterable
from zoneinfo import ZoneInfo

from flask import current_app
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build

from availability import Slot, TimeRange, compute_free_slots
from models import Booking, User, db

CALENDAR_SCOPES = [
    "openid",
    "https://www.googleapis.com/auth/userinfo.email",
    "https://www.googleapis.com/auth/userinfo.profile",
    "https://www.googleapis.com/auth/calendar",
]


def build_credentials(user: User) -> Credentials:
    credentials = Credentials(
        token=user.access_token,
        refresh_token=user.refresh_token,
        token_uri="https://oauth2.googleapis.com/token",
        client_id=current_app.config["GOOGLE_CLIENT_ID"],
        client_secret=current_app.config["GOOGLE_CLIENT_SECRET"],
        scopes=CALENDAR_SCOPES,
    )
    if user.token_expiry is not None:
        credentials.expiry = user.token_expiry.astimezone(timezone.utc).replace(tzinfo=None)

    if credentials.expired and credentials.refresh_token:
        credentials.refresh(Request())
        user.access_token = credentials.token
        user.token_expiry = credentials.expiry.astimezone(timezone.utc) if credentials.expiry else None
        if credentials.refresh_token:
            user.refresh_token = credentials.refresh_token
        db.session.commit()
    return credentials


def get_user_services(user: User):
    credentials = build_credentials(user)
    calendar = build("calendar", "v3", credentials=credentials, cache_discovery=False)
    oauth2 = build("oauth2", "v2", credentials=credentials, cache_discovery=False)
    return calendar, oauth2


def fetch_profile_and_timezone(user: User) -> tuple[dict, str]:
    calendar, oauth2 = get_user_services(user)
    profile = oauth2.userinfo().get().execute()
    calendar_meta = calendar.calendars().get(calendarId="primary").execute()
    return profile, calendar_meta.get("timeZone", "UTC")


def get_busy_intervals(user: User, start_dt: datetime, end_dt: datetime) -> list[TimeRange]:
    calendar, _ = get_user_services(user)
    response = calendar.freebusy().query(
        body={
            "timeMin": start_dt.astimezone(timezone.utc).isoformat(),
            "timeMax": end_dt.astimezone(timezone.utc).isoformat(),
            "timeZone": "UTC",
            "items": [{"id": "primary"}],
        }
    ).execute()

    busy_items = response.get("calendars", {}).get("primary", {}).get("busy", [])
    ranges: list[TimeRange] = []
    for item in busy_items:
        ranges.append(
            TimeRange(
                start=datetime.fromisoformat(item["start"].replace("Z", "+00:00")),
                end=datetime.fromisoformat(item["end"].replace("Z", "+00:00")),
            )
        )
    return ranges


def get_free_slots(user_id: int, range_start: date, range_end: date) -> list[Slot]:
    user = db.session.get(User, user_id)
    if user is None or not user.availability_settings:
        return []

    zone = ZoneInfo(user.timezone)
    start_dt = datetime.combine(range_start, time.min, zone)
    end_dt = datetime.combine(range_end + timedelta(days=1), time.min, zone)
    busy_ranges = get_busy_intervals(user, start_dt, end_dt)
    settings = sorted(user.availability_settings, key=lambda item: item.day_of_week)
    now_local = datetime.now(zone)
    slots = compute_free_slots(settings, busy_ranges, user.timezone, range_start, range_end)
    return [slot for slot in slots if slot.start >= now_local]


def slot_is_available(user: User, start_dt: datetime, end_dt: datetime) -> bool:
    busy_ranges = get_busy_intervals(user, start_dt - timedelta(minutes=1), end_dt + timedelta(minutes=1))
    return not any(busy.start < end_dt and start_dt < busy.end for busy in busy_ranges)


def create_calendar_event(
    user: User,
    guest_name: str,
    guest_email: str,
    start_dt: datetime,
    end_dt: datetime,
    recurrence_type: str,
    series_position: int,
    total_events: int,
) -> dict:
    calendar, _ = get_user_services(user)
    description = (
        "Booked via Meeting Scheduler. "
        f"Series: {series_position}/{total_events}. Recurrence: {recurrence_type}."
    )
    event = {
        "summary": f"Meeting with {guest_name}",
        "description": description,
        "start": {
            "dateTime": start_dt.astimezone(ZoneInfo(user.timezone)).isoformat(),
            "timeZone": user.timezone,
        },
        "end": {
            "dateTime": end_dt.astimezone(ZoneInfo(user.timezone)).isoformat(),
            "timeZone": user.timezone,
        },
        "attendees": [{"email": guest_email, "displayName": guest_name}],
    }
    return calendar.events().insert(
        calendarId="primary",
        body=event,
        sendUpdates="all",
    ).execute()


def delete_calendar_event(user: User, event_id: str) -> None:
    calendar, _ = get_user_services(user)
    calendar.events().delete(calendarId="primary", eventId=event_id, sendUpdates="all").execute()


def create_booking_records(
    user: User,
    guest_name: str,
    guest_email: str,
    occurrences: Iterable[tuple[datetime, datetime]],
    recurrence_type: str,
) -> list[Booking]:
    created: list[Booking] = []
    occurrence_list = list(occurrences)
    created_event_ids: list[str] = []
    try:
        for index, (start_dt, end_dt) in enumerate(occurrence_list, start=1):
            event = create_calendar_event(
                user=user,
                guest_name=guest_name,
                guest_email=guest_email,
                start_dt=start_dt,
                end_dt=end_dt,
                recurrence_type=recurrence_type,
                series_position=index,
                total_events=len(occurrence_list),
            )
            created_event_ids.append(event["id"])
            booking = Booking(
                host_user_id=user.id,
                guest_name=guest_name,
                guest_email=guest_email,
                start_datetime=start_dt.astimezone(timezone.utc),
                end_datetime=end_dt.astimezone(timezone.utc),
                recurrence_type=recurrence_type,
                google_event_id=event["id"],
            )
            db.session.add(booking)
            created.append(booking)

        db.session.commit()
        return created
    except Exception:
        db.session.rollback()
        for event_id in reversed(created_event_ids):
            try:
                delete_calendar_event(user, event_id)
            except Exception:
                current_app.logger.exception("Failed to roll back calendar event %s", event_id)
        raise
