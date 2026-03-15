# Meeting Scheduler

A simple recurring meeting scheduler built with Flask that connects to Google Calendar. Hosts can sign in with Google, set weekly availability, share a booking link, and let guests book one-time, weekly, or biweekly meetings that are created directly in Google Calendar.

## Tech Stack

- Flask for the web app and routing
- SQLite with Flask-SQLAlchemy for local data storage
- Google Calendar API and Google OAuth for calendar access and event creation

## Local Setup

1. Create and activate a virtual environment if you want one.
2. Install dependencies:

```bash
pip install -r requirements.txt
```

3. Add your Google OAuth credentials file as `client_secrets.json` in the project root.
   - Create OAuth client credentials in Google Cloud.
   - Use a web application client.
   - Make sure the redirect URI matches your local callback URL, typically `http://127.0.0.1:5000/oauth2callback`.
4. Run the app:

```bash
python app.py
```

5. Open `http://127.0.0.1:5000` in your browser.

## Main Routes / Pages

- `/` - Landing page to start Google Calendar connection
- `/connect` - Starts the Google OAuth flow
- `/oauth2callback` - Handles the Google OAuth callback
- `/settings` - Lets the host configure recurring availability and copy their booking link
- `/dashboard` - Shows upcoming bookings for the signed-in host
- `/book/<slug>` - Public booking page for a host shared booking link
- `/confirmation` - Shows booking confirmation details after scheduling
- `/logout` - Signs the current user out

## Notes

- The app creates a local SQLite database file automatically on first run.
- `client_secrets.json` is required before the app can start.
