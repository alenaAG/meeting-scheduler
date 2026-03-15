from __future__ import annotations

import json
import os
import secrets
from datetime import datetime, timedelta, timezone
from functools import wraps
from pathlib import Path
from zoneinfo import ZoneInfo

from flask import Flask, current_app, flash, redirect, render_template, request, session, url_for
from google_auth_oauthlib.flow import Flow

from calendar_service import (
    CALENDAR_SCOPES,
    create_booking_records,
    fetch_profile_and_timezone,
    get_free_slots,
    slot_is_available,
)
from models import AvailabilitySetting, Booking, User, db

BASE_DIR = Path(__file__).resolve().parent
CLIENT_SECRETS_FILE = BASE_DIR / "client_secrets.json"
DATABASE_PATH = BASE_DIR / "meeting_scheduler.db"
DAY_OPTIONS = [
    (0, "Monday"),
    (1, "Tuesday"),
    (2, "Wednesday"),
    (3, "Thursday"),
    (4, "Friday"),
    (5, "Saturday"),
    (6, "Sunday"),
]
RECURRENCE_LABELS = {
    "none": "One-time",
    "weekly": "Weekly",
    "biweekly": "Biweekly",
}


def create_app() -> Flask:
    os.environ.setdefault("OAUTHLIB_INSECURE_TRANSPORT", "1")
    app = Flask(__name__)
    secret_key = os.environ.get("FLASK_SECRET_KEY")
    if not secret_key:
        raise RuntimeError("FLASK_SECRET_KEY must be set before starting the app")
    app_host = os.environ.get("APP_HOST", "127.0.0.1")
    app_port = int(os.environ.get("APP_PORT", "5000"))
    app.config["SECRET_KEY"] = secret_key
    app.config["SQLALCHEMY_DATABASE_URI"] = f"sqlite:///{DATABASE_PATH}"
    app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
    app.config["APP_HOST"] = app_host
    app.config["APP_PORT"] = app_port
    app.config["GOOGLE_OAUTH_REDIRECT_URI"] = os.environ.get(
        "GOOGLE_OAUTH_REDIRECT_URI",
        f"http://{app_host}:{app_port}/oauth2callback",
    )

    db.init_app(app)

    with app.app_context():
        load_google_client_config(app)
        db.create_all()

    register_template_helpers(app)
    register_routes(app)
    return app


def load_google_client_config(app: Flask) -> None:
    if not CLIENT_SECRETS_FILE.exists():
        raise FileNotFoundError("client_secrets.json is required in the project root")

    with CLIENT_SECRETS_FILE.open("r", encoding="utf-8") as handle:
        payload = json.load(handle)

    web_config = payload.get("web", {})
    app.config["GOOGLE_CLIENT_ID"] = web_config.get("client_id", "")
    app.config["GOOGLE_CLIENT_SECRET"] = web_config.get("client_secret", "")


def current_user() -> User | None:
    user_id = session.get("user_id")
    if not user_id:
        return None
    return db.session.get(User, user_id)


def generate_csrf_token() -> str:
    token = session.get("csrf_token")
    if not token:
        token = secrets.token_urlsafe(32)
        session["csrf_token"] = token
    return token


def validate_csrf_token(submitted_token: str | None) -> bool:
    stored_token = session.get("csrf_token")
    if not stored_token or not submitted_token:
        return False
    return secrets.compare_digest(stored_token, submitted_token)


def login_required(view_func):
    @wraps(view_func)
    def wrapped(*args, **kwargs):
        if current_user() is None:
            flash("Please connect your Google Calendar first.", "error")
            return redirect(url_for("index"))
        return view_func(*args, **kwargs)

    return wrapped


def build_oauth_flow(state: str | None = None) -> Flow:
    flow = Flow.from_client_secrets_file(
        str(CLIENT_SECRETS_FILE),
        scopes=CALENDAR_SCOPES,
        state=state,
    )
    flow.redirect_uri = current_app.config["GOOGLE_OAUTH_REDIRECT_URI"]
    return flow


def build_occurrences(start_dt: datetime, end_dt: datetime, recurrence_type: str) -> list[tuple[datetime, datetime]]:
    if recurrence_type == "none":
        return [(start_dt.astimezone(timezone.utc), end_dt.astimezone(timezone.utc))]

    step_weeks = 1 if recurrence_type == "weekly" else 2
    limit = start_dt + timedelta(weeks=8)
    occurrences: list[tuple[datetime, datetime]] = []
    current_start = start_dt
    current_end = end_dt
    while current_start < limit:
        occurrences.append((current_start.astimezone(timezone.utc), current_end.astimezone(timezone.utc)))
        current_start += timedelta(weeks=step_weeks)
        current_end += timedelta(weeks=step_weeks)
    return occurrences


def register_template_helpers(app: Flask) -> None:
    @app.context_processor
    def inject_helpers():
        user = current_user()
        host_zone = ZoneInfo(user.timezone) if user else timezone.utc
        return {
            "day_options": DAY_OPTIONS,
            "recurrence_labels": RECURRENCE_LABELS,
            "logged_in_user": user,
            "utc": timezone.utc,
            "host_zone": host_zone,
            "csrf_token": generate_csrf_token,
        }


def register_routes(app: Flask) -> None:
    @app.route("/")
    def index():
        return render_template("index.html")

    @app.route("/connect")
    def connect_google():
        flow = build_oauth_flow()
        authorization_url, state = flow.authorization_url(
            access_type="offline",
            include_granted_scopes="true",
            prompt="consent",
        )
        session["oauth_state"] = state
        return redirect(authorization_url)

    @app.route("/oauth2callback")
    def oauth2callback():
        state = session.get("oauth_state")
        if not state:
            flash("OAuth session expired. Please try again.", "error")
            return redirect(url_for("index"))

        flow = build_oauth_flow(state=state)
        flow.fetch_token(authorization_response=request.url)
        credentials = flow.credentials

        temp_user = User(
            google_id="pending",
            email="pending@example.com",
            name="Pending User",
            booking_slug=secrets.token_urlsafe(8),
            timezone="UTC",
            access_token=credentials.token,
            refresh_token=credentials.refresh_token,
            token_expiry=credentials.expiry.astimezone(timezone.utc) if credentials.expiry else None,
        )
        profile, calendar_timezone = fetch_profile_and_timezone(temp_user)

        user = User.query.filter_by(google_id=profile["id"]).first()
        if user is None:
            user = User.query.filter_by(email=profile["email"]).first()
        if user is None:
            user = User(
                google_id=profile["id"],
                email=profile["email"],
                name=profile.get("name", profile["email"]),
                booking_slug=secrets.token_urlsafe(8),
                timezone=calendar_timezone,
            )
            db.session.add(user)

        user.google_id = profile["id"]
        user.email = profile["email"]
        user.name = profile.get("name", profile["email"])
        user.access_token = credentials.token
        user.refresh_token = credentials.refresh_token or user.refresh_token
        user.token_expiry = credentials.expiry.astimezone(timezone.utc) if credentials.expiry else None
        user.timezone = calendar_timezone
        db.session.commit()

        session["user_id"] = user.id
        flash("Google Calendar connected.", "success")
        return redirect(url_for("settings"))

    @app.route("/logout")
    def logout():
        session.clear()
        flash("You have been signed out.", "success")
        return redirect(url_for("index"))

    @app.route("/settings", methods=["GET", "POST"])
    @login_required
    def settings():
        user = current_user()
        assert user is not None

        if request.method == "POST":
            if not validate_csrf_token(request.form.get("csrf_token")):
                flash("Your session expired. Please try saving availability again.", "error")
                return redirect(url_for("settings"))
            selected_days = [int(day) for day in request.form.getlist("days")]
            start_time = request.form.get("start_time", "09:00")
            end_time = request.form.get("end_time", "17:00")
            duration = int(request.form.get("meeting_duration_minutes", 30))
            buffer_minutes = int(request.form.get("buffer_minutes", 15))

            if not selected_days:
                flash("Choose at least one day.", "error")
                return redirect(url_for("settings"))
            if start_time >= end_time:
                flash("Start time must be earlier than end time.", "error")
                return redirect(url_for("settings"))

            AvailabilitySetting.query.filter_by(user_id=user.id).delete()
            for day in selected_days:
                db.session.add(
                    AvailabilitySetting(
                        user_id=user.id,
                        day_of_week=day,
                        start_time=start_time,
                        end_time=end_time,
                        meeting_duration_minutes=duration,
                        buffer_minutes=buffer_minutes,
                    )
                )
            db.session.commit()
            flash("Availability updated.", "success")
            return redirect(url_for("settings"))

        settings_rows = sorted(user.availability_settings, key=lambda row: row.day_of_week)
        selected_days = [row.day_of_week for row in settings_rows]
        defaults = settings_rows[0] if settings_rows else None
        booking_url = url_for("book", slug=user.booking_slug, _external=True)
        return render_template(
            "settings.html",
            user=user,
            settings_rows=settings_rows,
            selected_days=selected_days,
            defaults=defaults,
            booking_url=booking_url,
        )

    @app.route("/dashboard")
    @login_required
    def dashboard():
        user = current_user()
        assert user is not None
        now_utc = datetime.now(timezone.utc)
        bookings = (
            Booking.query.filter(
                Booking.host_user_id == user.id,
                Booking.end_datetime >= now_utc,
            )
            .order_by(Booking.start_datetime.asc())
            .all()
        )
        return render_template("dashboard.html", user=user, bookings=bookings)

    @app.route("/book/<slug>", methods=["GET", "POST"])
    def book(slug: str):
        host = User.query.filter_by(booking_slug=slug).first_or_404()
        if not host.availability_settings:
            return render_template(
                "booking.html",
                host=host,
                slots=[],
                unavailable_message="This host has not published availability yet.",
                host_zone=ZoneInfo(host.timezone),
            )

        host_zone = ZoneInfo(host.timezone)
        today = datetime.now(host_zone).date()
        range_end = today + timedelta(days=27)
        slots = get_free_slots(host.id, today, range_end)

        if request.method == "POST":
            if not validate_csrf_token(request.form.get("csrf_token")):
                flash("Your session expired. Please reload the page and try booking again.", "error")
                return redirect(url_for("book", slug=slug))
            slot_value = request.form.get("slot_start")
            recurrence_type = request.form.get("recurrence_type", "none")
            guest_name = request.form.get("guest_name", "").strip()
            guest_email = request.form.get("guest_email", "").strip()

            if not slot_value or not guest_name or not guest_email:
                flash("Please choose a slot and enter your details.", "error")
                return redirect(url_for("book", slug=slug))

            start_utc = datetime.fromisoformat(slot_value)
            selected_slot = next(
                (slot for slot in slots if slot.start.astimezone(timezone.utc) == start_utc),
                None,
            )
            if selected_slot is None:
                flash("That slot is no longer available. Please choose another one.", "error")
                return redirect(url_for("book", slug=slug))

            occurrences = build_occurrences(selected_slot.start, selected_slot.end, recurrence_type)
            if not all(slot_is_available(host, start_dt, end_dt) for start_dt, end_dt in occurrences):
                flash("Sorry, one of those times was just booked. Please choose another slot.", "error")
                return redirect(url_for("book", slug=slug))

            created = create_booking_records(
                user=host,
                guest_name=guest_name,
                guest_email=guest_email,
                occurrences=occurrences,
                recurrence_type=recurrence_type,
            )
            session["last_booking_ids"] = [booking.id for booking in created]
            return redirect(url_for("confirmation"))

        return render_template(
            "booking.html",
            host=host,
            host_zone=host_zone,
            slots=slots,
            unavailable_message=None,
        )

    @app.route("/confirmation")
    def confirmation():
        booking_ids = session.get("last_booking_ids", [])
        bookings = []
        display_zone = timezone.utc
        if booking_ids:
            bookings = (
                Booking.query.filter(Booking.id.in_(booking_ids))
                .order_by(Booking.start_datetime.asc())
                .all()
            )
            if bookings:
                display_zone = ZoneInfo(bookings[0].host_user.timezone)
        return render_template("confirmation.html", bookings=bookings, display_zone=display_zone)


app = create_app()


if __name__ == "__main__":
    app.run(
        host=app.config["APP_HOST"],
        port=app.config["APP_PORT"],
        debug=True,
        use_reloader=False,
    )
