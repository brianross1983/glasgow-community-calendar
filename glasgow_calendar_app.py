from datetime import date, datetime, timedelta, timezone
import json
import re
from urllib.parse import urljoin

import pandas as pd
import requests
import streamlit as st
from bs4 import BeautifulSoup
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import Flow
from googleapiclient.discovery import build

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
WASTE_COLOURS = {
    "General Waste": ("Green", "#34a853"),
    "Paper, Card & Cardboard": ("Blue", "#4285f4"),
    "Plastics, Cans & Cartons": ("Grey", "#9e9e9e"),
    "Food Waste": ("Food-waste caddy", "#795548"),
    "Organic Waste": ("Brown", "#795548"),
    "Glass": ("Purple", "#673ab7"),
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
    session = requests.Session()
    session.headers.update({"User-Agent": "Mozilla/5.0 Glasgow-Bin-Calendar-App"})
    response = session.get(SEARCH_URL, timeout=20)
    response.raise_for_status()
    soup = BeautifulSoup(response.text, "lxml")

    payload = {field.get("name"): field.get("value", "") for field in soup.select("input[name]")}
    payload["ctl00$Application$Addresses$Search"] = query
    payload["ctl00$Application$Addresses$ImageButton.x"] = "10"
    payload["ctl00$Application$Addresses$ImageButton.y"] = "10"

    response = session.post(SEARCH_URL, data=payload, timeout=20)
    response.raise_for_status()
    soup = BeautifulSoup(response.text, "lxml")

    addresses = []
    for index, row in enumerate(soup.select("table tr")):
        if index == 0:
            continue
        link = row.find("a", href=lambda value: value and "Addresses$Select" in value)
        if not link:
            continue
        target_match = __import__("re").search(r"__doPostBack\('([^']+)','[^']*'\)", link.get("href", ""))
        if not target_match:
            continue
        address_cells = row.find_all("td")
        address = address_cells[-1].get_text(" ", strip=True) if address_cells else ""
        if address:
            addresses.append({"address": address, "event_target": target_match.group(1), "session": session})
    return [{k: v for k, v in item.items() if k != "session"} for item in addresses]


def select_address(query: str, event_target: str) -> str:
    session = requests.Session()
    session.headers.update({"User-Agent": "Mozilla/5.0 Glasgow-Bin-Calendar-App"})
    response = session.get(SEARCH_URL, timeout=20)
    soup = BeautifulSoup(response.text, "lxml")
    payload = {field.get("name"): field.get("value", "") for field in soup.select("input[name]")}
    payload["ctl00$Application$Addresses$Search"] = query
    payload["ctl00$Application$Addresses$ImageButton.x"] = "10"
    payload["ctl00$Application$Addresses$ImageButton.y"] = "10"
    response = session.post(SEARCH_URL, data=payload, timeout=20)
    soup = BeautifulSoup(response.text, "lxml")

    payload = {field.get("name"): field.get("value", "") for field in soup.select("input[name]")}
    payload["__EVENTTARGET"] = event_target
    payload["__EVENTARGUMENT"] = ""
    response = session.post(SEARCH_URL, data=payload, timeout=20)
    response.raise_for_status()

    if "UPRN=" not in response.url:
        raise RuntimeError("The address selection did not return a collection calendar.")
    uprn = response.url.split("UPRN=", 1)[1].split("&", 1)[0]
    return uprn


@st.cache_data(ttl=3600, show_spinner=False)
def get_calendar(uprn: str, year: int) -> pd.DataFrame:
    url = urljoin(BASE, f"PrintCalendar.aspx?UPRN={uprn}&Year={year}")
    response = requests.get(url, timeout=20)
    response.raise_for_status()
    soup = BeautifulSoup(response.text, "lxml")

    footer = soup.select_one("#printFooter")
    waste_types = {}
    if footer:
        for image in footer.select("img"):
            waste_types.update({image.get("alt", ""): waste_types.get(image.get("alt", ""), 0)})

    month_cells = soup.select("table table")
    records = []
    month_names = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"]
    for month_table in month_cells:
        text = month_table.get_text(" ", strip=True)
        month_name = next((name for name in month_names if text.startswith(name)), None)
        if not month_name:
            continue
        month_number = pd.to_datetime(month_name + f" {year}", format="%B %Y").month
        for row in month_table.find_all("tr"):
            for cell in row.select("td.calendar-day"):
                day_text = cell.find(string=lambda text: text and text.strip().isdigit())
                if not day_text:
                    continue
                day = int(day_text.strip())
                collection_types = []
                for image in cell.select("img"):
                    source = image.get("src", "")
                    waste_name = WASTE_TYPES.get(source.rsplit("/", 1)[-1])
                    if waste_name:
                        collection_types.append(waste_name)
                if collection_types:
                    records.append({"date": date(year, month_number, day), "collections": ", ".join(collection_types)})
    return pd.DataFrame(records).sort_values("date") if records else pd.DataFrame(columns=["date", "collections"])


def colour_names(collection_names: str) -> str:
    parts = [part.strip() for part in collection_names.split(",") if part.strip()]
    return ", ".join(f"{WASTE_COLOURS.get(name, ('Unknown', '#757575'))[0]} {name}" for name in parts)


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
                uprn = select_address(st.session_state.query_used, selected["event_target"])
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

                    if st.button("Add selected date to Google Calendar", type="primary", use_container_width=True):
                        if not calendar_id:
                            st.error("Choose a writable shared calendar first.")
                        else:
                            collections = selected_row["collections"]
                            next_day = selected_date + timedelta(days=1)
                            event = {
                                "summary": f"Bin collection — {collections}",
                                "description": (
                                    f"Bins due: {colour_names(collections)}\n"
                                    f"Address: {st.session_state.get('selected_address', 'Selected address')}"
                                ),
                                "start": {"date": selected_date.isoformat()},
                                "end": {"date": next_day.isoformat()},
                                "reminders": {"useDefault": False, "overrides": [{"method": "popup", "minutes": 720}]},
                                "extendedProperties": {
                                    "private": {
                                        "glasgowBinCollection": "true",
                                        "collectionDate": selected_date.isoformat(),
                                        "uprn": str(st.session_state.uprn),
                                    }
                                },
                            }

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
