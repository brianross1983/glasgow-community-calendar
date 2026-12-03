from datetime import date
from urllib.parse import urljoin

import pandas as pd
import requests
import streamlit as st
from bs4 import BeautifulSoup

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


st.set_page_config(page_title="Glasgow Bin Collections", page_icon="♻", layout="centered")
st.markdown("""
<style>
@import url('https://fonts.googleapis.com/css2?family=DM+Sans:wght@400;600;700&family=JetBrains+Mono&display=swap');
html, body, [class*="css"] { font-family: 'DM Sans', sans-serif; }
.block-container { max-width: 980px; padding-top: 2rem; }
.collection-card { border: 1px solid #e4e4e7; border-radius: 14px; padding: 1rem; background: white; }
</style>
""", unsafe_allow_html=True)

st.title("Glasgow bin collections")
st.caption("Lookup a Glasgow address and find its refuse and recycling dates.")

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
            calendar["days"] = (calendar["date"] - today).dt.days
            upcoming = calendar[calendar["date"] >= today].head(10)
            st.subheader("Upcoming collections")
            if upcoming.empty:
                st.info("No upcoming collections were found in the selected year.")
            else:
                for _, row in upcoming.iterrows():
                    st.markdown(
                        f'<div class="collection-card"><strong>{row["date"].strftime("%a %d %b %Y")}</strong><br>{row["collections"]}</div>',
                        unsafe_allow_html=True,
                    )
                    st.write("")

            st.subheader("Full schedule")
            display = calendar.copy()
            display["date"] = display["date"].apply(lambda value: value.strftime("%a %d %b %Y"))
            st.dataframe(display[["date", "collections"]], use_container_width=True, hide_index=True)
    except requests.RequestException as exc:
        st.error(f"Could not load the calendar: {exc}")
