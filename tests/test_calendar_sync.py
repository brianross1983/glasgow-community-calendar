import unittest
from datetime import date, timedelta

import pandas as pd

from glasgow_calendar_sync import remove_stale_events


def bin_event(event_id, collection_date, uprn, summary):
    return {
        "id": event_id,
        "summary": summary,
        "start": {"date": collection_date},
        "end": {"date": (date.fromisoformat(collection_date) + timedelta(days=1)).isoformat()},
        "extendedProperties": {
            "private": {
                "glasgowBinCollection": "true",
                "collectionDate": collection_date,
                "uprn": uprn,
            }
        },
    }


def holiday_event(event_id, start, end, title):
    return {
        "id": event_id,
        "summary": f"School holiday — {title}",
        "start": {"date": start},
        "end": {"date": end},
        "extendedProperties": {
            "private": {
                "glasgowSchoolHoliday": "true",
                "holidayStart": start,
                "holidayTitle": title,
            }
        },
    }


class FakeRequest:
    def __init__(self, response):
        self.response = response

    def execute(self):
        return self.response


class FakeCalendarList:
    def __init__(self, calendars):
        self.calendars = calendars
        self.page_tokens = []

    def list(self, pageToken=None, **kwargs):
        self.page_tokens.append(pageToken)
        start = int(pageToken or 0)
        next_start = start + 1
        response = {"items": self.calendars[start:next_start]}
        if next_start < len(self.calendars):
            response["nextPageToken"] = str(next_start)
        return FakeRequest(response)


class FakeEvents:
    def __init__(self, events):
        self.events = events
        self.deleted = []
        self.page_tokens = []

    def list(self, calendarId, privateExtendedProperty, pageToken=None, **kwargs):
        self.page_tokens.append(pageToken)
        key, value = privateExtendedProperty.split("=", 1)
        items = [
            event for event in self.events.get(calendarId, [])
            if (event.get("extendedProperties") or {}).get("private", {}).get(key) == value
        ]
        start = int(pageToken or 0)
        next_start = start + 2
        response = {"items": items[start:next_start]}
        if next_start < len(items):
            response["nextPageToken"] = str(next_start)
        return FakeRequest(response)

    def delete(self, calendarId, eventId):
        self.deleted.append((calendarId, eventId))
        self.events[calendarId] = [
            event for event in self.events.get(calendarId, [])
            if event.get("id") != eventId
        ]
        return FakeRequest({})


class FakeService:
    def __init__(self, calendars, events):
        self._calendar_list = FakeCalendarList(calendars)
        self._events = FakeEvents(events)

    def calendarList(self):
        return self._calendar_list

    def events(self):
        return self._events


class CalendarSyncTests(unittest.TestCase):
    def test_removes_only_stale_future_app_events_from_writable_calendars(self):
        calendars = [
            {"id": "primary", "accessRole": "owner"},
            {"id": "read-only", "accessRole": "reader"},
        ]
        primary_events = [
            bin_event("bin-valid", "2026-12-10", "123", "Bin collection — Organic Waste"),
            bin_event("bin-removed-date", "2026-12-17", "123", "Bin collection — General Waste"),
            bin_event("bin-changed-type", "2026-12-10", "123", "Bin collection — General Waste"),
            bin_event("bin-other-address", "2026-12-17", "456", "Bin collection — General Waste"),
            bin_event("bin-past", "2026-11-26", "123", "Bin collection — General Waste"),
            bin_event("bin-next-year", "2027-01-07", "123", "Bin collection — General Waste"),
            holiday_event("holiday-valid", "2027-01-04", "2027-01-07", "Winter break"),
            holiday_event("holiday-removed", "2027-01-11", "2027-01-14", "Winter break"),
            holiday_event("holiday-changed-end", "2027-01-04", "2027-01-08", "Winter break"),
            holiday_event("holiday-past", "2026-10-12", "2026-10-20", "Autumn break"),
        ]
        service = FakeService(
            calendars,
            {"primary": primary_events, "read-only": [
                bin_event("read-only-stale", "2026-12-17", "123", "Bin collection — General Waste"),
            ]},
        )
        calendar = pd.DataFrame([
            {"date": date(2026, 12, 10), "collections": "Organic Waste"},
        ])
        holidays = pd.DataFrame([
            {"start": date(2027, 1, 4), "end": date(2027, 1, 6), "title": "Winter break"},
        ])

        summary = remove_stale_events(
            service,
            uprn="123",
            year=2026,
            calendar=calendar,
            holidays=holidays,
            today=date(2026, 12, 3),
        )

        self.assertEqual(summary.deleted_bin_events, 2)
        self.assertEqual(summary.deleted_holiday_events, 2)
        self.assertEqual(
            set(service.events().deleted),
            {
                ("primary", "bin-removed-date"),
                ("primary", "bin-changed-type"),
                ("primary", "holiday-removed"),
                ("primary", "holiday-changed-end"),
            },
        )
        self.assertIn("bin-other-address", [event["id"] for event in service.events().events["primary"]])
        self.assertIn("bin-past", [event["id"] for event in service.events().events["primary"]])
        self.assertIn("bin-next-year", [event["id"] for event in service.events().events["primary"]])
        self.assertIn("holiday-past", [event["id"] for event in service.events().events["primary"]])
        self.assertEqual(len(service.events().events["read-only"]), 1)
        self.assertIn("1", service.calendarList().page_tokens)
        self.assertIn("2", service.events().page_tokens)

    def test_empty_source_data_does_not_delete_events(self):
        stale = bin_event("bin-stale", "2026-12-10", "123", "Bin collection — General Waste")
        service = FakeService(
            [{"id": "primary", "accessRole": "owner"}],
            {"primary": [stale]},
        )

        summary = remove_stale_events(
            service,
            uprn="123",
            year=2026,
            calendar=pd.DataFrame(columns=["date", "collections"]),
            holidays=pd.DataFrame(columns=["start", "end", "title"]),
            today=date(2026, 12, 3),
        )

        self.assertFalse(summary.checked_bin_events)
        self.assertFalse(summary.checked_holiday_events)
        self.assertEqual(service.events().deleted, [])
        self.assertEqual(len(service.events().events["primary"]), 1)


if __name__ == "__main__":
    unittest.main()
