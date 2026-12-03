from datetime import date, datetime, timedelta, timezone
import json
import re
from urllib.parse import urljoin

import pandas as pd
import requests
import streamlit as st
from bs4 import BeautifulSoup
from google.auth.transport.requests import Request
from google.auth.exceptions import GoogleAuthError
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import Flow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from glasgow_core import (
    colour_names,
    get_calendar as _get_calendar,
    lookup_addresses as _lookup_addresses,
    select_address as _select_address,
)
from glasgow_calendar_sync import (
    add_bin_collection_events,
    build_bin_collection_event,
    remove_stale_events,
    schedule_fingerprint,
)

BASE = "https://onlineservices.glasgow.gov.uk/forms/refuseandrecyclingcalendar/"
SEARCH_URL = urljoin(BASE, "AddressSearch.aspx")
WASTE_TYPES = {
    "cal_green.png": "General Waste",
    "cal_blue.png": "Paper, Card & Cardboard",
    "cal_grey.png": "Plastics, Cans & Cartons",
    "cal_food.png": "Food Waste",
    "cal_brown.png": "Organic Waste",
    "cal_purple.png": "Glass",
}
SCOPES = ["https://www.googleapis.com/auth/calendar"]

SCHOOL_TERM_URL = "https://www.glasgow.gov.uk/article/4276/School-Term-Dates"
MONTH_NUMBERS = {
    month.lower(): index for index, month in enumerate(
        ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"],
        start=1,
    )
}


@st.cache_data(ttl=3600, show_spinner=False)
def lookup_addresses(query: str) -> list[dict]:
    return _lookup_addresses(query)


def select_address(query: str, event_target: str, page_targets: list[str] | None = None) -> str:
    return _select_address(query, event_target, page_targets)


@st.cache_data(ttl=3600, show_spinner=False)
def get_calendar(uprn: str, year: int) -> pd.DataFrame:
    return _get_calendar(uprn, year)


def get_google_flow() -> Flow:
    if "google_oauth" not in st.secrets:
        raise RuntimeError("Google OAuth is not configured. Add [google_oauth] credentials to Streamlit secrets.")
    redirect_uri = st.secrets.get("GOOGLE_REDIRECT_URI")
    if not redirect_uri:
        raise RuntimeError("Set GOOGLE_REDIRECT_URI in Streamlit secrets.")
    return Flow.from_client_config(
        {"web": dict(st.secrets["google_oauth"])},
        scopes=SCOPES,
        redirect_uri=redirect_uri,
    )


def get_google_credentials() -> Credentials | None:
    if "google_credentials" in st.session_state:
        credentials = Credentials.from_authorized_user_info(st.session_state.google_credentials, SCOPES)
        if credentials.expired and credentials.refresh_token:
            credentials.refresh(Request())
            st.session_state.google_credentials = json.loads(credentials.to_json())
        return credentials
    return None


def google_calendar_service(credentials: Credentials):
    return build("calendar", "v3", credentials=credentials, cache_discovery=False)


def parse_school_date(text: str, fallback_year: int | None = None) -> date | None:
    match = re.search(r"(\d{1,2})\s+([A-Za-z]+)(?:\s+(\d{4}))?", text)
    if not match:
        return None
    day = int(match.group(1))
    month = MONTH_NUMBERS.get(match.group(2).lower())
    year = int(match.group(3)) if match.group(3) else fallback_year
    if not month or not year:
        return None
    try:
        return date(year, month, day)
    except ValueError:
        return None


@st.cache_data(ttl=21600, show_spinner=False)
def get_school_holidays() -> pd.DataFrame:
    response = requests.get(SCHOOL_TERM_URL, timeout=20)
    response.raise_for_status()
    soup = BeautifulSoup(response.text, "lxml")

    records = []
    heading = None
    month_heading = "School holiday"

    for element in soup.find_all(["h2", "h3", "li"]):
        classes = element.get("class", [])
        if element.name == "h2" and element.get_text(" ", strip=True).startswith("School Term Dates"):
            heading = element.get_text(" ", strip=True)
            continue
        if heading is None:
            continue
        if element.name == "h2":
            break
        if element.name == "h3":
            month_heading = element.get_text(" ", strip=True)
            continue
        if element.name != "li":
            continue

        text = element.get_text(" ", strip=True)
        lower = text.lower()
        holiday_keywords = ("holiday", "week", "break", "good friday", "easter monday", "weekend")
        if not any(keyword in lower for keyword in holiday_keywords):
            continue

        year_match = re.search(r"(20\d{2})", heading)
        fallback_year = int(year_match.group(1)) if year_match else date.today().year

        label_match = re.search(r"\(([^)]+)\)", text)
        label = label_match.group(1).strip() if label_match else month_heading

        explicit_range = re.search(
            r"(\d{1,2}\s+[A-Za-z]+(?:\s+20\d{2})?)\s+(?:-|–|to)\s+(\d{1,2}\s+[A-Za-z]+(?:\s+20\d{2})?)",
            text,
        )
        if explicit_range:
            end = parse_school_date(explicit_range.group(2), fallback_year)
            start = parse_school_date(explicit_range.group(1), end.year if end else fallback_year)
        else:
            dates = re.findall(r"\b\d{1,2}\s+[A-Za-z]+(?:\s+20\d{2})?\b", text)
            start = parse_school_date(dates[0], fallback_year) if dates else None
            end = start

            if len(dates) > 1:
                end = parse_school_date(dates[-1], fallback_year)

            same_month_weekend = re.search(
                r"(\d{1,2})\s+(?:and|to)\s+(?:[^,]*,\s*)?(\d{1,2})\s+([A-Za-z]+)\s+(20\d{2})",
                text,
            )
            if same_month_weekend:
                day_start = int(same_month_weekend.group(1))
                day_end = int(same_month_weekend.group(2))
                month = MONTH_NUMBERS[same_month_weekend.group(3).lower()]
                year = int(same_month_weekend.group(4))
                start = date(year, month, day_start)
                end = date(year, month, day_end)

        if not start or not end:
            continue

        records.append({
            "start": start,
            "end": end,
            "title": label,
            "term": heading,
        })

    holidays = pd.DataFrame(records)
    if holidays.empty:
        return pd.DataFrame(columns=["start", "end", "title", "term"])
    return holidays.sort_values(["start", "end"]).drop_duplicates(["start", "end", "title"])


st.set_page_config(page_title="Glasgow Community Calendar", page_icon="🏙️", layout="centered")
st.markdown("""
<style>
@import url('https://fonts.googleapis.com/css2?family=DM+Sans:wght@400;600;700&family=JetBrains+Mono&display=swap');
html, body, [class*="css"] { font-family: 'DM Sans', sans-serif; }
.block-container { max-width: 980px; padding-top: 2rem; }
.collection-card { border: 1px solid #e4e4e7; border-radius: 14px; padding: 1rem; background: white; }
</style>
""", unsafe_allow_html=True)

st.title("Glasgow community calendar")
st.caption("Look up bin collections and Glasgow school holiday dates, then add them to Google Calendar.")

# Complete the Google OAuth redirect.
query_code = st.query_params.get("code")
if query_code:
    try:
        flow = get_google_flow()
        flow.fetch_token(code=query_code)
        st.session_state.google_credentials = json.loads(flow.credentials.to_json())
        st.query_params.clear()
        st.success("Google Calendar connected.")
    except Exception as exc:
        st.error(f"Could not complete Google Calendar connection: {exc}")

query = st.text_input("Street or postcode", placeholder="e.g. G1 1XW", key="query")

if st.button("Find address", type="primary", use_container_width=True):
    if not query.strip():
        st.warning("Enter a street or postcode.")
    else:
        try:
            with st.spinner("Searching Glasgow City Council…"):
                st.session_state.addresses = lookup_addresses(query.strip())
                st.session_state.query_used = query.strip()
        except requests.RequestException as exc:
            st.error(f"Could not reach Glasgow City Council: {exc}")

addresses = st.session_state.get("addresses", [])
if addresses:
    labels = [item["address"] for item in addresses]
    chosen = st.selectbox("Select address", labels)
    selected = addresses[labels.index(chosen)]

    if st.button("Show collection calendar", use_container_width=True):
        try:
            with st.spinner("Loading collection calendar…"):
                uprn = select_address(
                    st.session_state.query_used,
                    selected["event_target"],
                    selected.get("page_targets"),
                )
                st.session_state.uprn = uprn
                st.session_state.selected_address = chosen
        except (requests.RequestException, RuntimeError) as exc:
            st.error(str(exc))

if st.session_state.get("uprn"):
    year = st.selectbox("Calendar year", [date.today().year, date.today().year + 1])
    try:
        calendar = get_calendar(st.session_state.uprn, year)
        if calendar.empty:
            st.info("No dated collection entries were found for this address.")
        else:
            today = date.today()
            upcoming = calendar[calendar["date"] >= today].head(10)

            st.subheader("Upcoming collections")
            if upcoming.empty:
                st.info("No upcoming collections were found in the selected year.")
            else:
                for _, row in upcoming.iterrows():
                    st.markdown(
                        f'<div class="collection-card"><strong>{row["date"].strftime("%a %d %b %Y")}</strong><br>{colour_names(row["collections"])}</div>',
                        unsafe_allow_html=True,
                    )
                    st.write("")

            st.subheader("Full schedule")
            display = calendar.copy()
            display["date"] = display["date"].apply(lambda value: value.strftime("%a %d %b %Y"))
            display["collections"] = display["collections"].apply(colour_names)
            st.dataframe(display[["date", "collections"]], use_container_width=True, hide_index=True)

            st.divider()
            st.subheader("Add a collection to Google Calendar")

            service = None
            credentials = get_google_credentials()
            if not credentials:
                try:
                    flow = get_google_flow()
                    auth_url, _ = flow.authorization_url(access_type="offline", prompt="consent")
                    st.link_button("Connect Google Calendar", auth_url, use_container_width=True)
                except RuntimeError as exc:
                    st.warning(str(exc))
            else:
                service = google_calendar_service(credentials)
                calendar_options = service.calendarList().list(showHidden=False).execute().get("items", [])
                writable_calendars = [
                    item for item in calendar_options
                    if item.get("accessRole") in ("owner", "writer")
                ]

                destination = st.radio(
                    "Add to",
                    ["Personal calendar", "Shared calendar"],
                    horizontal=True,
                    key="calendar_destination",
                )

                if destination == "Personal calendar":
                    calendar_id = "primary"
                    calendar_label = "Primary personal calendar"
                else:
                    shared = [item for item in writable_calendars if item["id"] != "primary"]
                    if not shared:
                        st.info("No writable shared calendars were found. Ask the calendar owner to share a calendar with write permission.")
                        calendar_id = None
                    else:
                        calendar_labels = {item["summary"]: item["id"] for item in shared}
                        selected_calendar = st.selectbox("Shared calendar", list(calendar_labels))
                        calendar_id = calendar_labels[selected_calendar]
                        calendar_label = selected_calendar

                future_dates = calendar[calendar["date"] >= today]
                date_labels = {
                    collection_date.strftime("%A %d %B %Y"): collection_date
                    for collection_date in future_dates["date"]
                }
                if not date_labels:
                    st.info("No future collection dates are available.")
                else:
                    selected_date_label = st.selectbox("Collection date", list(date_labels), key="collection_date")
                    selected_date = date_labels[selected_date_label]
                    selected_row = calendar[calendar["date"] == selected_date].iloc[0]
                    st.markdown(f"**Bins due:** {colour_names(selected_row['collections'])}")

                    add_selected_column, add_all_column = st.columns(2)
                    with add_selected_column:
                        add_selected = st.button(
                            "Add selected date",
                            type="primary",
                            use_container_width=True,
                        )
                    with add_all_column:
                        add_all = st.button("Add all upcoming collections", use_container_width=True)

                    if add_selected or add_all:
                        if not calendar_id:
                            st.error("Choose a writable shared calendar first.")
                        elif add_all:
                            try:
                                result = add_bin_collection_events(
                                    service,
                                    calendar_id,
                                    future_dates,
                                    str(st.session_state.uprn),
                                    st.session_state.get("selected_address", "Selected address"),
                                )
                                st.success(
                                    f"Added {result.added} collection event(s) to {calendar_label}; "
                                    f"skipped {result.already_present} already there and updated "
                                    f"{result.recolored} event colour(s); renamed "
                                    f"{result.renamed} existing event(s)."
                                )
                            except Exception as exc:
                                st.error(
                                    "Could not finish adding all collection dates. Some events may already have "
                                    f"been added; retrying will skip existing app-managed events. {exc}"
                                )
                        else:
                            collections = selected_row["collections"]
                            event = build_bin_collection_event(
                                selected_date,
                                collections,
                                str(st.session_state.uprn),
                                st.session_state.get("selected_address", "Selected address"),
                            )

                            try:
                                existing = service.events().list(
                                    calendarId=calendar_id,
                                    privateExtendedProperty=f"collectionDate={selected_date.isoformat()},uprn={st.session_state.uprn}",
                                    maxResults=10,
                                ).execute().get("items", [])
                                if existing:
                                    st.warning("This collection is already in the selected calendar.")
                                else:
                                    created = service.events().insert(calendarId=calendar_id, body=event).execute()
                                    st.success(f"Added to {calendar_label}: {selected_date_label}")
                                    if created.get("htmlLink"):
                                        st.link_button("Open event in Google Calendar", created["htmlLink"])
                            except Exception as exc:
                                st.error(f"Could not add the calendar event: {exc}")

                if st.button("Disconnect Google Calendar"):
                    st.session_state.pop("google_credentials", None)
                    st.rerun()

            st.divider()
            st.subheader("School holidays")

            try:
                holidays = get_school_holidays()
                if service is not None:
                    fingerprint = schedule_fingerprint(
                        st.session_state.uprn,
                        year,
                        calendar,
                        holidays,
                    )
                    if st.session_state.get("_calendar_sync_fingerprint") != fingerprint:
                        try:
                            summary = remove_stale_events(
                                service,
                                str(st.session_state.uprn),
                                year,
                                calendar,
                                holidays,
                            )
                        except (GoogleAuthError, HttpError, requests.RequestException) as exc:
                            st.error(
                                "Google Calendar cleanup failed and may have partially completed: "
                                f"{exc}"
                            )
                        else:
                            st.session_state["_calendar_sync_fingerprint"] = fingerprint
                            actions = []
                            if summary.checked_bin_events:
                                actions.append(f"{summary.deleted_bin_events} stale bin event(s) removed")
                            if summary.updated_bin_event_names:
                                actions.append(
                                    f"{summary.updated_bin_event_names} bin event name(s) updated"
                                )
                            if summary.updated_bin_event_colors:
                                actions.append(
                                    f"{summary.updated_bin_event_colors} bin event colour(s) updated"
                                )
                            if summary.checked_holiday_events:
                                actions.append(
                                    f"{summary.deleted_holiday_events} stale holiday event(s) removed"
                                )
                            if actions:
                                st.info("Google Calendar sync complete: " + " and ".join(actions) + ".")
                            else:
                                st.caption(
                                    "Google Calendar cleanup skipped because no current schedules "
                                    "were available to compare."
                                )
                future_holidays = holidays[holidays["end"] >= today].copy()
                if future_holidays.empty:
                    st.info("No upcoming school holidays were found on the council website.")
                else:
                    st.caption("Source: Glasgow City Council school term dates")
                    display_holidays = future_holidays.copy()

                    def format_holiday_period(row):
                        if row["start"] == row["end"]:
                            return row["start"].strftime("%a %d %b %Y")
                        return (
                            f'{row["start"].strftime("%a %d %b %Y")} — '
                            f'{row["end"].strftime("%a %d %b %Y")}'
                        )

                    display_holidays["period"] = display_holidays.apply(format_holiday_period, axis=1)
                    st.dataframe(
                        display_holidays[["period", "title", "term"]].rename(
                            columns={"period": "Dates", "title": "Holiday"}
                        ),
                        use_container_width=True,
                        hide_index=True,
                    )

                    holiday_destination = st.radio(
                        "Add school holidays to",
                        ["Personal calendar", "Shared family calendar"],
                        horizontal=True,
                        key="holiday_destination",
                    )

                    if holiday_destination == "Personal calendar":
                        holiday_calendar_id = "primary"
                        holiday_calendar_label = "Primary personal calendar"
                    else:
                        shared = [item for item in writable_calendars if item["id"] != "primary"]
                        if not shared:
                            st.info("No writable shared calendars were found. Ask the calendar owner to share a calendar with write permission.")
                            holiday_calendar_id = None
                        else:
                            shared_holiday_labels = {item["summary"]: item["id"] for item in shared}
                            selected_holiday_calendar = st.selectbox(
                                "Shared family calendar",
                                list(shared_holiday_labels),
                                key="shared_holiday_calendar",
                            )
                            holiday_calendar_id = shared_holiday_labels[selected_holiday_calendar]
                            holiday_calendar_label = selected_holiday_calendar

                    holiday_labels = {
                        f"{row['title']} — {row['start'].strftime('%d %b %Y')}": row
                        for _, row in future_holidays.iterrows()
                    }
                    selected_holiday_label = st.selectbox(
                        "Holiday to add",
                        list(holiday_labels),
                        key="selected_holiday",
                    )

                    col_single, col_all = st.columns(2)
                    with col_single:
                        add_single = st.button("Add selected holiday", use_container_width=True)
                    with col_all:
                        add_all = st.button("Add all upcoming holidays", use_container_width=True)

                    if add_single or add_all:
                        if not holiday_calendar_id:
                            st.error("Choose a writable shared calendar first.")
                        else:
                            selected_holidays = (
                                future_holidays
                                if add_all
                                else pd.DataFrame([holiday_labels[selected_holiday_label]])
                            )
                            added = 0
                            already_added = 0

                            for _, holiday in selected_holidays.iterrows():
                                exclusive_end = holiday["end"] + timedelta(days=1)
                                event = {
                                    "summary": f"School holiday — {holiday['title']}",
                                    "description": (
                                        f"Glasgow school holiday: {holiday['title']}\n"
                                        f"Academic year: {holiday['term']}\n"
                                        f"Source: {SCHOOL_TERM_URL}"
                                    ),
                                    "start": {"date": holiday["start"].isoformat()},
                                    "end": {"date": exclusive_end.isoformat()},
                                    "reminders": {"useDefault": False, "overrides": [{"method": "popup", "minutes": 1440}]},
                                    "extendedProperties": {
                                        "private": {
                                            "glasgowSchoolHoliday": "true",
                                            "holidayStart": holiday["start"].isoformat(),
                                            "holidayTitle": holiday["title"],
                                        }
                                    },
                                }

                                try:
                                    existing = service.events().list(
                                        calendarId=holiday_calendar_id,
                                        privateExtendedProperty=(
                                            f"holidayStart={holiday['start'].isoformat()},"
                                            f"holidayTitle={holiday['title']}"
                                        ),
                                        maxResults=10,
                                    ).execute().get("items", [])
                                    if existing:
                                        already_added += 1
                                    else:
                                        service.events().insert(calendarId=holiday_calendar_id, body=event).execute()
                                        added += 1
                                except Exception as exc:
                                    st.error(f"Could not add {holiday['title']}: {exc}")

                            if added:
                                st.success(f"Added {added} school holiday event(s) to {holiday_calendar_label}.")
                            if already_added:
                                st.warning(f"{already_added} school holiday event(s) were already in the selected calendar.")

            except requests.RequestException as exc:
                st.error(f"Could not load Glasgow school holiday dates: {exc}")

            if st.button("Disconnect Google Calendar", key="disconnect_school"):
                st.session_state.pop("google_credentials", None)
                st.rerun()
    except requests.RequestException as exc:
        st.error(f"Could not load the calendar: {exc}")
