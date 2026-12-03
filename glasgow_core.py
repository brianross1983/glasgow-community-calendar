from datetime import date
import re
from urllib.parse import urljoin

import pandas as pd
import requests
from bs4 import BeautifulSoup

BASE = "https://onlineservices.glasgow.gov.uk/forms/refuseandrecyclingcalendar/"
SEARCH_URL = urljoin(BASE, "AddressSearch.aspx")
SCHOOL_TERM_URL = "https://www.glasgow.gov.uk/article/4276/School-Term-Dates"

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
MONTH_NUMBERS = {
    month.lower(): index
    for index, month in enumerate(
        ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"],
        start=1,
    )
}
MONTH_NAME_PATTERN = "|".join(sorted(MONTH_NUMBERS, key=len, reverse=True))
SCHOOL_WEEKDAYS_PATTERN = re.compile(
    r"\b(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday)\b,?\s*",
    re.IGNORECASE,
)
SCHOOL_DATE_RANGE_PATTERN = re.compile(
    rf"\b(?P<start_day>\d{{1,2}})(?:\s+(?P<start_month>{MONTH_NAME_PATTERN}))?"
    rf"(?:\s+(?P<start_year>20\d{{2}}))?\s*(?:-|–|\bto\b|\band\b)\s*"
    rf"(?P<end_day>\d{{1,2}})(?:\s+(?P<end_month>{MONTH_NAME_PATTERN}))?"
    rf"(?:\s+(?P<end_year>20\d{{2}}))?\b",
    re.IGNORECASE,
)


def _extract_addresses(soup: BeautifulSoup, page_targets: list[str]) -> list[dict]:
    addresses = []
    for row in soup.select("table tr"):
        link = row.find("a", href=lambda value: value and "Addresses$Select" in value)
        if not link:
            continue
        target_match = re.search(r"__doPostBack\('([^']+)','[^']*'\)", link.get("href", ""))
        if not target_match:
            continue
        address_cells = row.find_all("td")
        address = address_cells[-1].get_text(" ", strip=True) if address_cells else ""
        if address:
            addresses.append({
                "address": address,
                "event_target": target_match.group(1),
                "page_targets": page_targets.copy(),
            })
    return addresses


def _next_address_page(soup: BeautifulSoup, current_page: int) -> tuple[int, str] | None:
    page_targets = []
    for link in soup.select("a[href]"):
        match = re.search(
            r"__doPostBack\('([^']+\$Addresses\$Page(\d+))','[^']*'\)",
            link.get("href", ""),
        )
        if match and int(match.group(2)) > current_page:
            page_targets.append((int(match.group(2)), match.group(1)))
    return min(page_targets) if page_targets else None


def _form_payload(soup: BeautifulSoup) -> dict[str, str]:
    payload = {}
    for field in soup.select("input[name]"):
        name = field.get("name")
        if name:
            payload[name] = field.get("value", "")
    return payload


def lookup_addresses(query: str) -> list[dict]:
    session = requests.Session()
    session.headers.update({"User-Agent": "Mozilla/5.0 Glasgow-Bin-Calendar-App"})
    response = session.get(SEARCH_URL, timeout=20)
    response.raise_for_status()
    soup = BeautifulSoup(response.text, "lxml")

    payload = _form_payload(soup)
    payload["ctl00$Application$Addresses$Search"] = query
    payload["ctl00$Application$Addresses$ImageButton.x"] = "10"
    payload["ctl00$Application$Addresses$ImageButton.y"] = "10"

    response = session.post(SEARCH_URL, data=payload, timeout=20)
    response.raise_for_status()
    soup = BeautifulSoup(response.text, "lxml")

    addresses = []
    current_page = 1
    page_targets = []
    while True:
        addresses.extend(_extract_addresses(soup, page_targets))
        next_page = _next_address_page(soup, current_page)
        if not next_page:
            return addresses

        current_page, page_target = next_page
        page_targets.append(page_target)
        payload = _form_payload(soup)
        payload["__EVENTTARGET"] = page_target
        payload["__EVENTARGUMENT"] = ""
        response = session.post(SEARCH_URL, data=payload, timeout=20)
        response.raise_for_status()
        soup = BeautifulSoup(response.text, "lxml")


def select_address(query: str, event_target: str, page_targets: list[str] | None = None) -> str:
    session = requests.Session()
    session.headers.update({"User-Agent": "Mozilla/5.0 Glasgow-Bin-Calendar-App"})
    response = session.get(SEARCH_URL, timeout=20)
    response.raise_for_status()
    soup = BeautifulSoup(response.text, "lxml")

    payload = _form_payload(soup)
    payload["ctl00$Application$Addresses$Search"] = query
    payload["ctl00$Application$Addresses$ImageButton.x"] = "10"
    payload["ctl00$Application$Addresses$ImageButton.y"] = "10"
    response = session.post(SEARCH_URL, data=payload, timeout=20)
    response.raise_for_status()
    soup = BeautifulSoup(response.text, "lxml")

    for page_target in page_targets or []:
        payload = _form_payload(soup)
        payload["__EVENTTARGET"] = page_target
        payload["__EVENTARGUMENT"] = ""
        response = session.post(SEARCH_URL, data=payload, timeout=20)
        response.raise_for_status()
        soup = BeautifulSoup(response.text, "lxml")

    payload = _form_payload(soup)
    payload["__EVENTTARGET"] = event_target
    payload["__EVENTARGUMENT"] = ""
    response = session.post(SEARCH_URL, data=payload, timeout=20)
    response.raise_for_status()

    if "UPRN=" not in response.url:
        raise RuntimeError("The address selection did not return a collection calendar.")
    return response.url.split("UPRN=", 1)[1].split("&", 1)[0]


def get_calendar(uprn: str, year: int) -> pd.DataFrame:
    url = urljoin(BASE, f"PrintCalendar.aspx?UPRN={uprn}&Year={year}")
    response = requests.get(url, timeout=20)
    response.raise_for_status()
    soup = BeautifulSoup(response.text, "lxml")

    records = []
    month_names = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"]
    month_tables = soup.select("table[id$='_Calendar']")
    if len(month_tables) != len(month_names):
        raise RuntimeError("The council calendar did not contain all 12 months.")

    parsed_months = set()
    for month_table in month_tables:
        text = month_table.get_text(" ", strip=True)
        month_name = next((name for name in month_names if text.startswith(name)), None)
        if not month_name:
            raise RuntimeError("The council calendar contained a month with an unknown heading.")
        parsed_months.add(month_name)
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
                    image_name = source.rsplit("/", 1)[-1].lower()
                    waste_name = WASTE_TYPES.get(image_name)
                    if waste_name:
                        collection_types.append(waste_name)
                    elif image_name.startswith("cal_"):
                        raise RuntimeError(f"The council calendar used an unknown collection icon: {image_name}")
                if collection_types:
                    records.append({"date": date(year, month_number, day), "collections": ", ".join(collection_types)})
    if parsed_months != set(month_names):
        raise RuntimeError("The council calendar did not contain every month.")
    return pd.DataFrame(records).sort_values("date") if records else pd.DataFrame(columns=["date", "collections"])


def collection_type_names(
    collection_names: str,
    prioritize_non_brown: bool = False,
) -> list[str]:
    names_by_length = sorted(WASTE_COLOURS, key=len, reverse=True)
    remaining = collection_names.strip()
    parts = []
    while remaining:
        matched_name = next(
            (
                name
                for name in names_by_length
                if remaining == name or remaining.startswith(f"{name}, ")
            ),
            None,
        )
        if matched_name:
            parts.append(matched_name)
            remaining = remaining[len(matched_name):]
            if remaining.startswith(", "):
                remaining = remaining[2:]
            elif remaining:
                parts.append(remaining.strip())
                break
            continue

        part, separator, remaining = remaining.partition(", ")
        if part.strip():
            parts.append(part.strip())
        if not separator:
            break
    if prioritize_non_brown:
        parts = [name for name in parts if WASTE_COLOURS.get(name, ("Unknown", ""))[0] != "Brown"] + [
            name for name in parts if WASTE_COLOURS.get(name, ("Unknown", ""))[0] == "Brown"
        ]
    return parts


def colour_names(collection_names: str, prioritize_non_brown: bool = True) -> str:
    parts = collection_type_names(collection_names, prioritize_non_brown)
    return ", ".join(f"{WASTE_COLOURS.get(name, ('Unknown', '#757575'))[0]} - {name}" for name in parts)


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


def _parse_school_date_range(match: re.Match, fallback_year: int) -> tuple[date, date] | None:
    start_month_text = match.group("start_month") or match.group("end_month")
    end_month_text = match.group("end_month") or match.group("start_month")
    if not start_month_text or not end_month_text:
        return None

    start_month = MONTH_NUMBERS[start_month_text.lower()]
    end_month = MONTH_NUMBERS[end_month_text.lower()]
    start_day = int(match.group("start_day"))
    end_day = int(match.group("end_day"))
    start_year_text = match.group("start_year")
    end_year_text = match.group("end_year")
    start_year = int(start_year_text) if start_year_text else None
    end_year = int(end_year_text) if end_year_text else None

    if start_year is None and end_year is None:
        start_year = fallback_year
        end_year = start_year + ((end_month, end_day) < (start_month, start_day))
    elif start_year is None:
        start_year = end_year - ((start_month, start_day) > (end_month, end_day))
    elif end_year is None:
        end_year = start_year + ((end_month, end_day) < (start_month, start_day))

    try:
        return date(start_year, start_month, start_day), date(end_year, end_month, end_day)
    except ValueError:
        return None


def get_school_holidays() -> pd.DataFrame:
    response = requests.get(SCHOOL_TERM_URL, timeout=20)
    response.raise_for_status()
    soup = BeautifulSoup(response.text, "lxml")

    records = []
    heading = None
    month_heading = "School holiday"
    for element in soup.find_all(["h2", "h3", "li"]):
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
        if not any(keyword in lower for keyword in ("holiday", "week", "break", "good friday", "easter monday", "weekend")):
            continue

        year_match = re.search(r"(20\d{2})", heading)
        fallback_year = int(year_match.group(1)) if year_match else date.today().year
        label_match = re.search(r"\(([^)]+)\)", text)
        label = label_match.group(1).strip() if label_match else month_heading

        date_text = SCHOOL_WEEKDAYS_PATTERN.sub("", text).replace(",", "")
        explicit_range = SCHOOL_DATE_RANGE_PATTERN.search(date_text)
        if explicit_range:
            parsed_range = _parse_school_date_range(explicit_range, fallback_year)
            start, end = parsed_range if parsed_range else (None, None)
        else:
            dates = re.findall(rf"\b\d{{1,2}}\s+(?:{MONTH_NAME_PATTERN})(?:\s+20\d{{2}})?\b", date_text, re.IGNORECASE)
            start = parse_school_date(dates[0], fallback_year) if dates else None
            end = parse_school_date(dates[-1], fallback_year) if len(dates) > 1 else start

        if not start or not end:
            continue
        records.append({"start": start, "end": end, "title": label, "term": heading})

    holidays = pd.DataFrame(records)
    if holidays.empty:
        return pd.DataFrame(columns=["start", "end", "title", "term"])
    return holidays.sort_values(["start", "end"]).drop_duplicates(["start", "end", "title"])
