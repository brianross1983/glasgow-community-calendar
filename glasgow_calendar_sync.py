from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

import pandas as pd

from glasgow_core import SCHOOL_TERM_URL, collection_type_names, colour_names


GOOGLE_EVENT_COLOR_IDS = {
    "General Waste": "10",
    "Paper, Card & Cardboard": "9",
    "Plastics, Cans & Cartons": "8",
    "Food Waste": "6",
    "Organic Waste": "6",
    "Glass": "3",
}


@dataclass(frozen=True)
class SyncSummary:
    deleted_bin_events: int
    deleted_holiday_events: int
    updated_bin_event_names: int
    updated_bin_event_colors: int
    checked_bin_events: bool
    checked_holiday_events: bool


@dataclass(frozen=True)
class BinEventAddSummary:
    added: int
    already_present: int
    recolored: int
    renamed: int


@dataclass(frozen=True)
class HolidayEventAddSummary:
    added: int
    already_present: int


def _as_date(value: Any) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value))


def schedule_fingerprint(
    uprn: str,
    year: int,
    calendar: pd.DataFrame,
    holidays: pd.DataFrame,
) -> tuple[str, int, tuple[tuple[str, str], ...], tuple[tuple[str, str, str], ...]]:
    bin_schedule = tuple(
        (_as_date(row.date).isoformat(), str(row.collections))
        for row in calendar.itertuples(index=False)
    )
    holiday_schedule = tuple(
        (
            _as_date(row.start).isoformat(),
            _as_date(row.end).isoformat(),
            str(row.title),
        )
        for row in holidays.itertuples(index=False)
    )
    return str(uprn), year, bin_schedule, holiday_schedule


def _list_items(resource: Any, **params: Any) -> list[dict[str, Any]]:
    items = []
    page_token = None
    while True:
        page_params = params.copy()
        if page_token:
            page_params["pageToken"] = page_token
        response = resource.list(**page_params).execute()
        items.extend(response.get("items", []))
        page_token = response.get("nextPageToken")
        if not page_token:
            return items


def bin_event_color_id(collections: str) -> str | None:
    collection_types = collection_type_names(collections, prioritize_non_brown=True)
    if not collection_types:
        return None
    return GOOGLE_EVENT_COLOR_IDS.get(collection_types[0])


def bin_event_summary(collections: str) -> str:
    return f"Bin collection — {colour_names(collections)}"


def _legacy_bin_event_summaries(collections: str) -> tuple[str, ...]:
    expected_summary = bin_event_summary(collections)
    return tuple(
        summary
        for summary in (
            f"Bin collection — {collections}",
            f"Bin collection — {colour_names(collections, prioritize_non_brown=False)}",
        )
        if summary != expected_summary
    )


def build_bin_collection_event(
    collection_date: date,
    collections: str,
    uprn: str,
    address: str,
) -> dict[str, Any]:
    event = {
        "summary": bin_event_summary(collections),
        "description": f"Bins due: {colour_names(collections)}\nAddress: {address}",
        "start": {"date": collection_date.isoformat()},
        "end": {"date": (collection_date + timedelta(days=1)).isoformat()},
        "reminders": {"useDefault": False, "overrides": [{"method": "popup", "minutes": 720}]},
        "extendedProperties": {"private": {
            "glasgowBinCollection": "true",
            "collectionDate": collection_date.isoformat(),
            "uprn": str(uprn),
        }},
    }
    color_id = bin_event_color_id(collections)
    if color_id:
        event["colorId"] = color_id
    return event


def add_bin_collection_events(
    service: Any,
    calendar_id: str,
    calendar: Any,
    uprn: str,
    address: str,
    today: date | None = None,
) -> BinEventAddSummary:
    today = today or date.today()
    existing_events = _list_items(
        service.events(),
        calendarId=calendar_id,
        privateExtendedProperty=f"uprn={uprn}",
        maxResults=2500,
    )
    existing_by_date = {}
    for event in existing_events:
        private = (event.get("extendedProperties") or {}).get("private") or {}
        collection_date = private.get("collectionDate")
        if (
            private.get("glasgowBinCollection") == "true"
            and private.get("uprn") == str(uprn)
            and collection_date
        ):
            existing_by_date.setdefault(collection_date, []).append(event)

    added = 0
    already_present = 0
    recolored = 0
    renamed = 0
    for row in calendar.itertuples(index=False):
        collection_date = _as_date(row.date)
        if collection_date < today:
            continue
        collection_date_text = collection_date.isoformat()
        existing_for_date = existing_by_date.get(collection_date_text, [])
        if existing_for_date:
            already_present += 1
            collections = str(row.collections)
            color_id = bin_event_color_id(collections)
            expected_summary = bin_event_summary(collections)
            for event in existing_for_date:
                if not event.get("id"):
                    continue
                patch_body = {}
                should_recolor = color_id is not None and event.get("colorId") != color_id
                should_rename = event.get("summary") in _legacy_bin_event_summaries(collections)
                if should_recolor:
                    patch_body["colorId"] = color_id
                if should_rename:
                    patch_body["summary"] = expected_summary
                if patch_body:
                    service.events().patch(
                        calendarId=calendar_id,
                        eventId=event["id"],
                        body=patch_body,
                    ).execute()
                    if should_recolor:
                        recolored += 1
                    if should_rename:
                        renamed += 1
            continue

        created = service.events().insert(
            calendarId=calendar_id,
            body=build_bin_collection_event(
                collection_date,
                str(row.collections),
                str(uprn),
                address,
            ),
        ).execute()
        existing_by_date[collection_date_text] = [created]
        added += 1

    return BinEventAddSummary(
        added=added,
        already_present=already_present,
        recolored=recolored,
        renamed=renamed,
    )


def build_school_holiday_event(
    start: date,
    end: date,
    title: str,
    term: str,
) -> dict[str, Any]:
    return {
        "summary": f"School holiday — {title}",
        "description": (
            f"Glasgow school holiday: {title}\n"
            f"Academic year: {term}\n"
            f"Source: {SCHOOL_TERM_URL}"
        ),
        "start": {"date": start.isoformat()},
        "end": {"date": (end + timedelta(days=1)).isoformat()},
        "reminders": {"useDefault": False, "overrides": [{"method": "popup", "minutes": 1440}]},
        "extendedProperties": {"private": {
            "glasgowSchoolHoliday": "true",
            "holidayStart": start.isoformat(),
            "holidayTitle": title,
        }},
    }


def add_school_holiday_events(
    service: Any,
    calendar_id: str,
    holidays: Any,
    today: date | None = None,
) -> HolidayEventAddSummary:
    today = today or date.today()
    existing_events = _list_items(
        service.events(),
        calendarId=calendar_id,
        privateExtendedProperty="glasgowSchoolHoliday=true",
        maxResults=2500,
    )
    existing_holidays = set()
    for event in existing_events:
        private = (event.get("extendedProperties") or {}).get("private") or {}
        if private.get("glasgowSchoolHoliday") == "true":
            start_text = private.get("holidayStart")
            title = private.get("holidayTitle")
            if start_text and title:
                existing_holidays.add((start_text, title))

    added = 0
    already_present = 0
    for row in holidays.itertuples(index=False):
        start = _as_date(row.start)
        end = _as_date(row.end)
        if end < today:
            continue
        title = str(row.title)
        holiday_key = (start.isoformat(), title)
        if holiday_key in existing_holidays:
            already_present += 1
            continue

        service.events().insert(
            calendarId=calendar_id,
            body=build_school_holiday_event(start, end, title, str(row.term)),
        ).execute()
        existing_holidays.add(holiday_key)
        added += 1

    return HolidayEventAddSummary(added=added, already_present=already_present)


def remove_stale_events(
    service: Any,
    uprn: str,
    year: int,
    calendar: pd.DataFrame,
    holidays: pd.DataFrame,
    today: date | None = None,
) -> SyncSummary:
    today = today or date.today()

    valid_collections = {}
    for row in calendar.itertuples(index=False):
        collection_date = _as_date(row.date)
        if collection_date.year == year:
            valid_collections[collection_date.isoformat()] = str(row.collections)
    checked_bin_events = bool(valid_collections)

    valid_holidays = set()
    for row in holidays.itertuples(index=False):
        start = _as_date(row.start)
        end = _as_date(row.end)
        if end >= today:
            valid_holidays.add((
                start.isoformat(),
                (end + timedelta(days=1)).isoformat(),
                str(row.title),
            ))
    checked_holiday_events = bool(valid_holidays)

    calendars = _list_items(
        service.calendarList(),
        showHidden=False,
        maxResults=250,
    )
    writable_calendar_ids = [
        item["id"]
        for item in calendars
        if item.get("id") and item.get("accessRole") in ("owner", "writer")
    ]

    deletions = []
    updates = []
    for calendar_id in writable_calendar_ids:
        if checked_bin_events:
            bin_events = _list_items(
                service.events(),
                calendarId=calendar_id,
                privateExtendedProperty="glasgowBinCollection=true",
                maxResults=2500,
            )
            for event in bin_events:
                private = (event.get("extendedProperties") or {}).get("private") or {}
                collection_date_text = private.get("collectionDate")
                if private.get("uprn") != str(uprn) or not collection_date_text:
                    continue
                try:
                    collection_date = date.fromisoformat(collection_date_text)
                except ValueError:
                    continue
                if collection_date.year != year or collection_date < today:
                    continue

                collections = valid_collections.get(collection_date_text)
                expected_start = collection_date_text
                expected_end = (collection_date + timedelta(days=1)).isoformat()
                event_start = (event.get("start") or {}).get("date")
                event_end = (event.get("end") or {}).get("date")
                expected_summary = bin_event_summary(collections) if collections else None
                if (
                    collections is None
                    or event_start != expected_start
                    or event_end != expected_end
                ):
                    if event.get("id"):
                        deletions.append((calendar_id, event["id"], "bin"))
                    continue

                current_summary = event.get("summary")
                legacy_summaries = _legacy_bin_event_summaries(collections)
                if current_summary != expected_summary and current_summary not in legacy_summaries:
                    if event.get("id"):
                        deletions.append((calendar_id, event["id"], "bin"))
                    continue

                update_body = {}
                if current_summary != expected_summary:
                    update_body["summary"] = expected_summary
                color_id = bin_event_color_id(collections)
                if color_id and event.get("colorId") != color_id:
                    update_body["colorId"] = color_id
                if update_body and event.get("id"):
                    updates.append((calendar_id, event["id"], update_body))

        if checked_holiday_events:
            holiday_events = _list_items(
                service.events(),
                calendarId=calendar_id,
                privateExtendedProperty="glasgowSchoolHoliday=true",
                maxResults=2500,
            )
            for event in holiday_events:
                private = (event.get("extendedProperties") or {}).get("private") or {}
                holiday_start_text = private.get("holidayStart")
                holiday_title = private.get("holidayTitle")
                if not holiday_start_text or not holiday_title:
                    continue
                try:
                    date.fromisoformat(holiday_start_text)
                except ValueError:
                    continue

                event_start = (event.get("start") or {}).get("date")
                event_end = (event.get("end") or {}).get("date")
                if not event_end:
                    continue
                try:
                    event_end_date = date.fromisoformat(event_end)
                except ValueError:
                    continue
                if event_end_date <= today:
                    continue

                holiday_key = (holiday_start_text, event_end, holiday_title)
                if (
                    holiday_key not in valid_holidays
                    or event_start != holiday_start_text
                ):
                    if event.get("id"):
                        deletions.append((calendar_id, event["id"], "holiday"))

    updated_bin_event_names = 0
    updated_bin_event_colors = 0
    for calendar_id, event_id, update_body in updates:
        service.events().patch(
            calendarId=calendar_id,
            eventId=event_id,
            body=update_body,
        ).execute()
        if "summary" in update_body:
            updated_bin_event_names += 1
        if "colorId" in update_body:
            updated_bin_event_colors += 1

    deleted_bin_events = 0
    deleted_holiday_events = 0
    for calendar_id, event_id, event_type in deletions:
        service.events().delete(calendarId=calendar_id, eventId=event_id).execute()
        if event_type == "bin":
            deleted_bin_events += 1
        else:
            deleted_holiday_events += 1

    return SyncSummary(
        deleted_bin_events=deleted_bin_events,
        deleted_holiday_events=deleted_holiday_events,
        updated_bin_event_names=updated_bin_event_names,
        updated_bin_event_colors=updated_bin_event_colors,
        checked_bin_events=checked_bin_events,
        checked_holiday_events=checked_holiday_events,
    )
