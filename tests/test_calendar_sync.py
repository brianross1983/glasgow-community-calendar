import unittest
from datetime import date, timedelta

import pandas as pd

from glasgow_calendar_sync import (
    add_bin_collection_events,
    add_school_holiday_events,
    build_bin_collection_event,
    remove_stale_events,
)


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
        self.inserted = []
        self.patched = []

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

    def insert(self, calendarId, body):
        created = {"id": f"inserted-{len(self.inserted) + 1}", **body}
        self.inserted.append((calendarId, created))
        self.events.setdefault(calendarId, []).append(created)
        return FakeRequest(created)

    def patch(self, calendarId, eventId, body):
        self.patched.append((calendarId, eventId, body))
        for event in self.events.get(calendarId, []):
            if event.get("id") == eventId:
                event.update(body)
                return FakeRequest(event)
        raise AssertionError(f"Unknown event id: {eventId}")


class FakeService:
    def __init__(self, calendars, events):
        self._calendar_list = FakeCalendarList(calendars)
        self._events = FakeEvents(events)

    def calendarList(self):
        return self._calendar_list

    def events(self):
        return self._events


class CalendarSyncTests(unittest.TestCase):
    def test_bulk_adds_future_events_skips_duplicates_and_applies_first_bin_color(self):
        existing = bin_event(
            "existing",
            "2026-12-10",
            "123",
            "Bin collection — General Waste",
        )
        service = FakeService(
            [],
            {"primary": [
                existing,
                bin_event("existing-next-year-1", "2027-01-03", "123", "Bin collection — General Waste"),
                bin_event("existing-next-year-2", "2027-01-10", "123", "Bin collection — General Waste"),
            ]},
        )
        calendar = pd.DataFrame([
            {"date": date(2026, 11, 26), "collections": "General Waste"},
            {"date": date(2026, 12, 10), "collections": "General Waste"},
            {
                "date": date(2026, 12, 17),
                "collections": "Plastics, Cans & Cartons, Paper, Card & Cardboard",
            },
            {"date": date(2026, 12, 24), "collections": "Paper, Card & Cardboard"},
        ])

        result = add_bin_collection_events(
            service,
            "primary",
            calendar,
            uprn="123",
            address="214 Example Street",
            today=date(2026, 12, 3),
        )

        self.assertEqual(result.added, 2)
        self.assertEqual(result.already_present, 1)
        self.assertEqual(result.recolored, 1)
        self.assertEqual(result.renamed, 1)
        self.assertEqual(existing["colorId"], "10")
        self.assertEqual(existing["summary"], "Bin collection — Green - General Waste")
        inserted = [event for _, event in service.events().inserted]
        self.assertEqual([event["colorId"] for event in inserted], ["8", "9"])
        self.assertEqual(
            [event["summary"] for event in inserted],
            [
                "Bin collection — Grey - Plastics, Cans & Cartons, Blue - Paper, Card & Cardboard",
                "Bin collection — Blue - Paper, Card & Cardboard",
            ],
        )
        self.assertEqual(
            [event["start"]["date"] for event in inserted],
            ["2026-12-17", "2026-12-24"],
        )
        self.assertIn("2", service.events().page_tokens)

        retry = add_bin_collection_events(
            service,
            "primary",
            calendar,
            uprn="123",
            address="214 Example Street",
            today=date(2026, 12, 3),
        )
        self.assertEqual(retry.added, 0)
        self.assertEqual(retry.already_present, 3)
        self.assertEqual(retry.recolored, 0)
        self.assertEqual(retry.renamed, 0)

    def test_builds_bin_event_color_from_first_collection(self):
        event = build_bin_collection_event(
            date(2026, 12, 17),
            "Plastics, Cans & Cartons, Paper, Card & Cardboard",
            "123",
            "214 Example Street",
        )

        self.assertEqual(event["colorId"], "8")
        self.assertEqual(
            event["summary"],
            "Bin collection — Grey - Plastics, Cans & Cartons, Blue - Paper, Card & Cardboard",
        )

    def test_non_brown_bin_takes_precedence_over_brown_bin(self):
        event = build_bin_collection_event(
            date(2026, 12, 17),
            "Organic Waste, General Waste",
            "123",
            "214 Example Street",
        )

        self.assertEqual(event["colorId"], "10")
        self.assertEqual(
            event["summary"],
            "Bin collection — Green - General Waste, Brown - Organic Waste",
        )

    def test_bulk_adds_upcoming_holidays_and_skips_existing_app_events(self):
        existing = holiday_event(
            "holiday-existing",
            "2027-01-04",
            "2027-01-08",
            "Winter break",
        )
        service = FakeService(
            [],
            {"primary": [
                existing,
                holiday_event("holiday-other-1", "2027-03-29", "2027-04-10", "Spring break"),
                holiday_event("holiday-other-2", "2027-07-01", "2027-08-15", "Summer break"),
            ]},
        )
        holidays = pd.DataFrame([
            {
                "start": date(2026, 10, 12),
                "end": date(2026, 10, 20),
                "title": "Autumn break",
                "term": "2026/27",
            },
            {
                "start": date(2027, 1, 4),
                "end": date(2027, 1, 7),
                "title": "Winter break",
                "term": "2026/27",
            },
            {
                "start": date(2027, 2, 15),
                "end": date(2027, 2, 19),
                "title": "February break",
                "term": "2026/27",
            },
        ])

        result = add_school_holiday_events(
            service,
            "primary",
            holidays,
            today=date(2026, 12, 3),
        )

        self.assertEqual(result.added, 1)
        self.assertEqual(result.already_present, 1)
        added_event = service.events().inserted[0][1]
        self.assertEqual(added_event["summary"], "School holiday — February break")
        self.assertEqual(added_event["start"]["date"], "2027-02-15")
        self.assertEqual(added_event["end"]["date"], "2027-02-20")
        self.assertIn("2", service.events().page_tokens)

        retry = add_school_holiday_events(
            service,
            "primary",
            holidays,
            today=date(2026, 12, 3),
        )
        self.assertEqual(retry.added, 0)
        self.assertEqual(retry.already_present, 2)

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
            holiday_event("holiday-invalid-ongoing", "2026-04-05", "2027-04-17", "Spring Break"),
            holiday_event("holiday-valid-ongoing", "2026-11-30", "2026-12-06", "Winter break"),
            bin_event(
                "bin-brown-priority",
                "2026-12-24",
                "123",
                "Bin collection — Brown - Organic Waste, Green - General Waste",
            ),
        ]
        service = FakeService(
            calendars,
            {"primary": primary_events, "read-only": [
                bin_event("read-only-stale", "2026-12-17", "123", "Bin collection — General Waste"),
            ]},
        )
        calendar = pd.DataFrame([
            {"date": date(2026, 12, 10), "collections": "Organic Waste"},
            {"date": date(2026, 12, 24), "collections": "Organic Waste, General Waste"},
        ])
        holidays = pd.DataFrame([
            {"start": date(2027, 1, 4), "end": date(2027, 1, 6), "title": "Winter break"},
            {"start": date(2026, 11, 30), "end": date(2026, 12, 5), "title": "Winter break"},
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
        self.assertEqual(summary.deleted_holiday_events, 3)
        self.assertEqual(summary.updated_bin_event_names, 2)
        self.assertEqual(summary.updated_bin_event_colors, 2)
        self.assertEqual(
            set(service.events().deleted),
            {
                ("primary", "bin-removed-date"),
                ("primary", "bin-changed-type"),
                ("primary", "holiday-removed"),
                ("primary", "holiday-changed-end"),
                ("primary", "holiday-invalid-ongoing"),
            },
        )
        self.assertIn("bin-other-address", [event["id"] for event in service.events().events["primary"]])
        self.assertEqual(
            next(event for event in service.events().events["primary"] if event["id"] == "bin-valid")["summary"],
            "Bin collection — Brown - Organic Waste",
        )
        brown_priority_event = next(
            event for event in service.events().events["primary"] if event["id"] == "bin-brown-priority"
        )
        self.assertEqual(
            brown_priority_event["summary"],
            "Bin collection — Green - General Waste, Brown - Organic Waste",
        )
        self.assertEqual(brown_priority_event["colorId"], "10")
        self.assertIn("bin-past", [event["id"] for event in service.events().events["primary"]])
        self.assertIn("bin-next-year", [event["id"] for event in service.events().events["primary"]])
        self.assertIn("holiday-past", [event["id"] for event in service.events().events["primary"]])
        self.assertIn("holiday-valid-ongoing", [event["id"] for event in service.events().events["primary"]])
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
        self.assertEqual(summary.updated_bin_event_names, 0)
        self.assertEqual(summary.updated_bin_event_colors, 0)
        self.assertEqual(service.events().deleted, [])
        self.assertEqual(len(service.events().events["primary"]), 1)


if __name__ == "__main__":
    unittest.main()
