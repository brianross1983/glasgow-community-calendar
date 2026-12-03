from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

import pandas as pd


@dataclass(frozen=True)
class SyncSummary:
    deleted_bin_events: int
    deleted_holiday_events: int
    checked_bin_events: bool
    checked_holiday_events: bool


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
                expected_summary = f"Bin collection — {collections}" if collections else None
                if (
                    collections is None
                    or event_start != expected_start
                    or event_end != expected_end
                    or event.get("summary") != expected_summary
                ):
                    if event.get("id"):
                        deletions.append((calendar_id, event["id"], "bin"))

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
                    holiday_start = date.fromisoformat(holiday_start_text)
                except ValueError:
                    continue
                if holiday_start < today:
                    continue

                event_start = (event.get("start") or {}).get("date")
                event_end = (event.get("end") or {}).get("date")
                holiday_key = (holiday_start_text, event_end, holiday_title)
                if (
                    holiday_key not in valid_holidays
                    or event_start != holiday_start_text
                ):
                    if event.get("id"):
                        deletions.append((calendar_id, event["id"], "holiday"))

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
        checked_bin_events=checked_bin_events,
        checked_holiday_events=checked_holiday_events,
    )
