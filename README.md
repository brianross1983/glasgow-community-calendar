# Glasgow Community Calendar

A native Windows desktop app that looks up Glasgow refuse and recycling collection dates and Glasgow school term holiday dates, and can add them to Google Calendar.

## Windows desktop app

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe desktop_app.py
```

Google Calendar requires you to approve access in your browser. The app stores your authorization locally under `%LOCALAPPDATA%\GlasgowCommunityCalendar`.

For one-click setup for app users, the publisher can configure a shared OAuth client:

1. In the publisher's Google Cloud project, enable the Google Calendar API and configure the OAuth consent screen, including the calendar scope. Add users as test users while the app is in Testing; complete Google's verification before general public distribution if required.
2. Create an OAuth client with type **Desktop app**, download its JSON, and place it at the repository root as `client_secret.json`.
3. Build the Windows app. The build bundles the client file automatically; users then press **Connect Google Calendar** and approve access in their browser without visiting Google Cloud Console.

The client file is ignored by Git and must not be committed. Google sign-in and consent remain required.

If a publisher client is not bundled, the app offers the existing option to select your own desktop OAuth JSON on first use. That client configuration is saved locally, so you normally do not need to select it again. Google sign-in and consent are still required either way.

Build a standalone Windows executable:

```powershell
.venv\Scripts\python.exe -m PyInstaller --clean --noconfirm build_windows.spec
```

The executable is created in `dist\GlasgowCommunityCalendar.exe`.

When Google Calendar is connected, loading a schedule checks writable calendars and removes stale app-managed bin events for the selected address and year, plus stale holiday events that are still in progress or upcoming. Completed past events and events without this app's private metadata are left untouched. If a council schedule is empty, cleanup for that schedule is skipped. New or changed events are not automatically added; add those from the app.

Use **Add all upcoming collections** or **Add all upcoming holidays** to add future dates to a writable calendar. Bin event names include each collection's colour and type (for example, **Green - General Waste**); when a brown bin shares a date with another bin, the non-brown bin is listed first and determines the event colour. Existing app-managed events are renamed and recoloured when their schedule is checked. Google Calendar has no brown event colour, so brown bins use its closest available colour.

## Streamlit app

The original Streamlit implementation remains available for hosted use.

## Streamlit Google Calendar setup

These steps apply only to the hosted Streamlit version. The native Windows app uses a desktop OAuth client as described above.

1. In Google Cloud Console, enable the Google Calendar API and create an OAuth 2.0 web application credential.
2. Add `http://localhost:8501/` as an authorised redirect URI for local use.
3. Create `.streamlit/secrets.toml`:

```toml
GOOGLE_REDIRECT_URI = "http://localhost:8501/"

[google_oauth]
client_id = "YOUR_CLIENT_ID"
client_secret = "YOUR_CLIENT_SECRET"
auth_uri = "https://accounts.google.com/o/oauth2/auth"
token_uri = "https://oauth2.googleapis.com/token"
```

The app can add a selected collection date to the primary personal calendar or to a writable shared calendar. Events include bin colours and waste types, and add a reminder 12 hours before collection.

## School holidays

The app retrieves Glasgow school term and holiday dates directly from the [Glasgow City Council school term dates page](https://www.glasgow.gov.uk/article/4276/School-Term-Dates). It can display upcoming holidays and add either a selected holiday or all upcoming holidays to:

- the user's primary personal Google Calendar, or
- a writable shared/family Google Calendar.

School holiday events are all-day events, include the academic year and council source, and avoid duplicates using private calendar metadata.
