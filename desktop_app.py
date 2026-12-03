import json
import os
import sys
import webbrowser
from datetime import date, timedelta

import requests
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from PySide6.QtCore import QThread, Signal
from PySide6.QtGui import QFont
from PySide6.QtWidgets import (
    QApplication, QComboBox, QFileDialog, QGridLayout, QHBoxLayout,
    QLabel, QLineEdit, QMainWindow, QMessageBox, QPushButton, QTabWidget,
    QTableWidget, QTableWidgetItem, QTextEdit, QVBoxLayout, QWidget,
)

from glasgow_core import (
    SCHOOL_TERM_URL, colour_names, get_calendar, get_school_holidays,
    lookup_addresses, select_address,
)
from glasgow_calendar_sync import (
    add_bin_collection_events,
    add_school_holiday_events,
    build_bin_collection_event,
    remove_stale_events,
    schedule_fingerprint,
)

SCOPES = ["https://www.googleapis.com/auth/calendar"]
APP_NAME = "Glasgow Community Calendar"


def app_data_dir() -> str:
    base = os.getenv("LOCALAPPDATA") or os.path.expanduser("~")
    path = os.path.join(base, "GlasgowCommunityCalendar")
    os.makedirs(path, exist_ok=True)
    return path


def token_path() -> str:
    return os.path.join(app_data_dir(), "google-token.json")


def client_config_path() -> str:
    return os.path.join(app_data_dir(), "client_secret.json")


def publisher_client_config_path() -> str | None:
    if getattr(sys, "frozen", False):
        roots = [getattr(sys, "_MEIPASS", ""), os.path.dirname(sys.executable)]
    else:
        roots = [os.path.dirname(os.path.abspath(__file__))]

    for root in roots:
        if not root:
            continue
        path = os.path.join(root, "client_secret.json")
        if os.path.isfile(path):
            return path
    return None


class Worker(QThread):
    result = Signal(object)
    failed = Signal(str)

    def __init__(self, function, *args):
        super().__init__()
        self.function = function
        self.args = args

    def run(self):
        try:
            self.result.emit(self.function(*self.args))
        except Exception as exc:
            self.failed.emit(str(exc))


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(APP_NAME)
        self.resize(980, 720)
        self.addresses = []
        self.selected_address = None
        self.uprn = None
        self.calendar = None
        self.calendar_year = None
        self.all_holidays = None
        self.credentials = None
        self.service = None
        self.worker = None
        self.calendar_sync_running = False
        self.pending_sync_fingerprint = None
        self.last_sync_fingerprint = None

        root = QWidget()
        layout = QVBoxLayout(root)

        title = QLabel("Glasgow Community Calendar")
        title.setFont(QFont("Segoe UI", 20, QFont.Bold))
        layout.addWidget(title)
        layout.addWidget(QLabel("Find bin collections and Glasgow school holiday dates."))

        search_row = QHBoxLayout()
        self.query = QLineEdit()
        self.query.setPlaceholderText("Street or postcode, e.g. G1 1XW")
        self.find_button = QPushButton("Find address")
        self.find_button.clicked.connect(self.find_addresses)
        search_row.addWidget(self.query)
        search_row.addWidget(self.find_button)
        layout.addLayout(search_row)

        address_row = QHBoxLayout()
        address_row.addWidget(QLabel("Address"))
        self.address_combo = QComboBox()
        self.address_combo.currentIndexChanged.connect(self.address_selected)
        self.show_calendar_button = QPushButton("Show collection calendar")
        self.show_calendar_button.clicked.connect(self.load_calendar)
        address_row.addWidget(self.address_combo, 1)
        address_row.addWidget(self.show_calendar_button)
        layout.addLayout(address_row)

        controls = QGridLayout()
        controls.addWidget(QLabel("Calendar year"), 0, 0)
        self.year_combo = QComboBox()
        self.year_combo.addItems([str(date.today().year), str(date.today().year + 1)])
        controls.addWidget(self.year_combo, 0, 1)
        controls.addWidget(QLabel("Google Calendar"), 1, 0)
        self.connect_button = QPushButton("Connect Google Calendar")
        self.connect_button.clicked.connect(self.connect_google)
        controls.addWidget(self.connect_button, 1, 1)
        layout.addLayout(controls)

        self.tabs = QTabWidget()
        self.collection_table = QTableWidget(0, 2)
        self.collection_table.setHorizontalHeaderLabels(["Date", "Collections"])
        self.collection_table.horizontalHeader().setStretchLastSection(True)
        self.holiday_table = QTableWidget(0, 3)
        self.holiday_table.setHorizontalHeaderLabels(["Dates", "Holiday", "Academic year"])
        self.holiday_table.horizontalHeader().setStretchLastSection(True)
        self.tabs.addTab(self.collection_table, "Bin collections")
        self.tabs.addTab(self.holiday_table, "School holidays")
        layout.addWidget(self.tabs, 1)

        actions = QHBoxLayout()
        self.add_collection_button = QPushButton("Add selected collection")
        self.add_collection_button.clicked.connect(self.add_collection)
        self.add_all_collections_button = QPushButton("Add all upcoming collections")
        self.add_all_collections_button.clicked.connect(self.add_all_collections)
        self.add_holiday_button = QPushButton("Add selected holiday")
        self.add_holiday_button.clicked.connect(self.add_holiday)
        self.add_all_holidays_button = QPushButton("Add all upcoming holidays")
        self.add_all_holidays_button.clicked.connect(self.add_all_holidays)
        actions.addWidget(self.add_collection_button)
        actions.addWidget(self.add_all_collections_button)
        actions.addWidget(self.add_holiday_button)
        actions.addWidget(self.add_all_holidays_button)
        layout.addLayout(actions)

        self.status = QTextEdit()
        self.status.setReadOnly(True)
        self.status.setMaximumHeight(90)
        layout.addWidget(self.status)

        self.setCentralWidget(root)

        if os.path.exists(token_path()):
            self.status_message("Saved Google Calendar credentials found.")

    def status_message(self, message: str):
        self.status.append(message)

    def run_worker(self, function, *args, on_success, on_error):
        worker = Worker(function, *args)
        worker.result.connect(on_success)
        worker.failed.connect(on_error)
        worker.finished.connect(worker.deleteLater)
        self.worker = worker
        worker.start()

    def find_addresses(self):
        query = self.query.text().strip()
        if not query:
            QMessageBox.warning(self, APP_NAME, "Enter a street or postcode.")
            return
        self.status_message("Searching Glasgow City Council…")
        self.run_worker(
            lookup_addresses, query,
            on_success=lambda addresses: self.addresses_ready(query, addresses),
            on_error=self.request_failed,
        )

    def addresses_ready(self, query, addresses):
        self.addresses = addresses
        self.address_combo.blockSignals(True)
        self.address_combo.clear()
        self.address_combo.addItems([item["address"] for item in addresses])
        self.address_combo.blockSignals(False)
        self.query_used = query
        self.status_message(f"Found {len(addresses)} address(es).")

    def address_selected(self, index):
        if 0 <= index < len(self.addresses):
            self.selected_address = self.addresses[index]

    def load_calendar(self):
        if not self.selected_address:
            QMessageBox.warning(self, APP_NAME, "Select an address first.")
            return
        self.status_message("Loading collection calendar…")
        self.run_worker(
            select_address, self.query_used, self.selected_address["event_target"],
            self.selected_address.get("page_targets"),
            on_success=self.address_selected_ready,
            on_error=self.request_failed,
        )

    def address_selected_ready(self, uprn):
        self.uprn = uprn
        year = int(self.year_combo.currentText())
        self.calendar_year = year
        self.status_message("Loading school holidays and collection schedule…")
        self.run_worker(
            lambda: (get_calendar(uprn, year), get_school_holidays()),
            on_success=self.schedules_ready,
            on_error=self.request_failed,
        )

    def schedules_ready(self, schedules):
        calendar, holidays = schedules
        self.calendar = calendar
        self.all_holidays = holidays
        today = date.today()
        upcoming = calendar[calendar["date"] >= today].copy()

        self.collection_table.setRowCount(len(upcoming))
        for row, record in enumerate(upcoming.itertuples(index=False)):
            self.collection_table.setItem(row, 0, QTableWidgetItem(record.date.strftime("%a %d %b %Y")))
            self.collection_table.setItem(row, 1, QTableWidgetItem(colour_names(record.collections)))

        future_holidays = holidays[holidays["end"] >= today].copy()
        self.holidays = future_holidays
        self.holiday_table.setRowCount(len(future_holidays))
        for row, record in enumerate(future_holidays.itertuples(index=False)):
            period = record.start.strftime("%a %d %b %Y") if record.start == record.end else f"{record.start.strftime('%a %d %b %Y')} — {record.end.strftime('%a %d %b %Y')}"
            self.holiday_table.setItem(row, 0, QTableWidgetItem(period))
            self.holiday_table.setItem(row, 1, QTableWidgetItem(record.title))
            self.holiday_table.setItem(row, 2, QTableWidgetItem(record.term))
        self.status_message(f"Loaded {len(upcoming)} collection(s) and {len(future_holidays)} holiday(s).")
        self.sync_calendar_if_ready()

    def request_failed(self, message):
        QMessageBox.critical(self, APP_NAME, message)
        self.status_message(f"Error: {message}")

    def calendar_sync_failed(self, message):
        self.calendar_sync_running = False
        self.pending_sync_fingerprint = None
        self.request_failed(f"Google Calendar cleanup failed and may have partially completed: {message}")

    def sync_calendar_if_ready(self):
        if (
            not self.service
            or self.calendar is None
            or self.all_holidays is None
            or self.uprn is None
            or self.calendar_year is None
            or self.calendar_sync_running
        ):
            return

        fingerprint = schedule_fingerprint(
            self.uprn,
            self.calendar_year,
            self.calendar,
            self.all_holidays,
        )
        if fingerprint == self.last_sync_fingerprint:
            return

        self.calendar_sync_running = True
        self.pending_sync_fingerprint = fingerprint
        self.status_message("Checking Google Calendar for stale app-managed events…")
        self.run_worker(
            remove_stale_events,
            self.service,
            str(self.uprn),
            self.calendar_year,
            self.calendar,
            self.all_holidays,
            on_success=self.calendar_sync_finished,
            on_error=self.calendar_sync_failed,
        )

    def calendar_sync_finished(self, summary):
        self.calendar_sync_running = False
        self.last_sync_fingerprint = self.pending_sync_fingerprint
        self.pending_sync_fingerprint = None

        actions = []
        if summary.checked_bin_events:
            actions.append(f"{summary.deleted_bin_events} stale bin event(s) removed")
        if summary.updated_bin_event_names:
            actions.append(f"{summary.updated_bin_event_names} bin event name(s) updated")
        if summary.updated_bin_event_colors:
            actions.append(f"{summary.updated_bin_event_colors} bin event colour(s) updated")
        if summary.checked_holiday_events:
            actions.append(f"{summary.deleted_holiday_events} stale holiday event(s) removed")
        if actions:
            self.status_message("Google Calendar sync complete: " + " and ".join(actions) + ".")
        else:
            self.status_message("Google Calendar cleanup skipped because no current schedules were available to compare.")
        self.sync_calendar_if_ready()

    def connect_google(self):
        if os.path.exists(token_path()):
            try:
                credentials = Credentials.from_authorized_user_file(token_path(), SCOPES)
                if credentials.expired and credentials.refresh_token:
                    credentials.refresh(Request())
                    with open(token_path(), "w", encoding="utf-8") as file:
                        file.write(credentials.to_json())
                self.credentials = credentials
                self.service = build("calendar", "v3", credentials=credentials, cache_discovery=False)
                self.connect_button.setText("Google Calendar connected")
                self.status_message("Google Calendar connected.")
                self.sync_calendar_if_ready()
                return
            except Exception:
                pass

        config_path = client_config_path()
        if not os.path.isfile(config_path):
            config_path = publisher_client_config_path()
            if not config_path:
                QMessageBox.information(
                    self,
                    "Google OAuth setup",
                    "This app has no publisher OAuth client configured yet. "
                    "If you have your own Google OAuth desktop client JSON, select it next.",
                )
                selected_path, _ = QFileDialog.getOpenFileName(
                    self, "Choose OAuth client JSON", "", "JSON files (*.json)"
                )
                if not selected_path:
                    return
                with open(selected_path, "rb") as source:
                    payload = source.read()
                config_path = client_config_path()
                with open(config_path, "wb") as target:
                    target.write(payload)

        try:
            self.status_message("Opening your browser to connect to Google Calendar…")
            flow = InstalledAppFlow.from_client_secrets_file(config_path, SCOPES)
            credentials = flow.run_local_server(host="localhost", port=0, open_browser=True)
            with open(token_path(), "w", encoding="utf-8") as file:
                file.write(credentials.to_json())
            self.credentials = credentials
            self.service = build("calendar", "v3", credentials=credentials, cache_discovery=False)
            self.connect_button.setText("Google Calendar connected")
            self.status_message("Google Calendar connected.")
            self.sync_calendar_if_ready()
        except Exception as exc:
            QMessageBox.critical(self, APP_NAME, f"Could not connect Google Calendar: {exc}")

    def writable_calendar(self):
        if not self.service:
            QMessageBox.warning(self, APP_NAME, "Connect Google Calendar first.")
            return None
        items = self.service.calendarList().list(showHidden=False).execute().get("items", [])
        writable = [item for item in items if item.get("accessRole") in ("owner", "writer")]
        if not writable:
            return None
        labels = [f"{item['summary']} ({item['id']})" for item in writable]
        choice, ok = self.choose_item("Choose a calendar", "Destination", labels)
        if not ok:
            return None
        return writable[labels.index(choice)]["id"]

    def choose_item(self, title, label, items):
        from PySide6.QtWidgets import QInputDialog
        return QInputDialog.getItem(self, title, label, items, 0, False)

    def add_collection(self):
        if self.calendar is None:
            QMessageBox.warning(self, APP_NAME, "Load a collection calendar first.")
            return
        row = self.collection_table.currentRow()
        if row < 0:
            QMessageBox.warning(self, APP_NAME, "Select a collection row first.")
            return
        today = date.today()
        future = self.calendar[self.calendar["date"] >= today].sort_values("date")
        if row >= len(future):
            return
        record = future.iloc[row]
        calendar_id = self.writable_calendar()
        if not calendar_id:
            QMessageBox.warning(self, APP_NAME, "No writable Google calendar is available.")
            return

        selected_date = record["date"]
        collections = record["collections"]
        event = build_bin_collection_event(
            selected_date,
            collections,
            str(self.uprn),
            self.address_combo.currentText(),
        )
        try:
            existing = self.service.events().list(
                calendarId=calendar_id,
                privateExtendedProperty=f"collectionDate={selected_date.isoformat()},uprn={self.uprn}",
                maxResults=10,
            ).execute().get("items", [])
            if existing:
                QMessageBox.information(self, APP_NAME, "This collection is already in the selected calendar.")
                return
            created = self.service.events().insert(calendarId=calendar_id, body=event).execute()
            self.status_message(f"Added bin collection for {selected_date.strftime('%d %b %Y')}.")
            if created.get("htmlLink"):
                webbrowser.open(created["htmlLink"])
        except Exception as exc:
            QMessageBox.critical(self, APP_NAME, f"Could not add the calendar event: {exc}")

    def add_all_collections(self):
        if self.calendar is None:
            QMessageBox.warning(self, APP_NAME, "Load a collection calendar first.")
            return
        upcoming = self.calendar[self.calendar["date"] >= date.today()].sort_values("date")
        if upcoming.empty:
            QMessageBox.information(self, APP_NAME, "No upcoming collection dates are available.")
            return
        calendar_id = self.writable_calendar()
        if not calendar_id:
            QMessageBox.warning(self, APP_NAME, "No writable Google calendar is available.")
            return
        confirmation = QMessageBox.question(
            self,
            APP_NAME,
            f"Add all {len(upcoming)} upcoming collection dates to the selected Google Calendar?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if confirmation != QMessageBox.StandardButton.Yes:
            return

        try:
            result = add_bin_collection_events(
                self.service,
                calendar_id,
                upcoming,
                str(self.uprn),
                self.address_combo.currentText(),
            )
            message = (
                f"Added {result.added} collection event(s); "
                f"skipped {result.already_present} already in the calendar; "
                f"renamed {result.renamed} existing event(s); "
                f"updated colours on {result.recolored} existing event(s)."
            )
            self.status_message(message)
            QMessageBox.information(self, APP_NAME, message)
        except Exception as exc:
            QMessageBox.critical(
                self,
                APP_NAME,
                "Could not finish adding all collection dates. Some events may already have been added; "
                f"retrying will skip existing app-managed events.\n\n{exc}",
            )

    def add_holiday(self):
        if not hasattr(self, "holidays"):
            QMessageBox.warning(self, APP_NAME, "Load the school holidays first.")
            return
        row = self.holiday_table.currentRow()
        if row < 0:
            QMessageBox.warning(self, APP_NAME, "Select a holiday row first.")
            return
        holiday = self.holidays.iloc[row]
        calendar_id = self.writable_calendar()
        if not calendar_id:
            QMessageBox.warning(self, APP_NAME, "No writable Google calendar is available.")
            return

        event = {
            "summary": f"School holiday — {holiday['title']}",
            "description": f"Glasgow school holiday: {holiday['title']}\nAcademic year: {holiday['term']}\nSource: {SCHOOL_TERM_URL}",
            "start": {"date": holiday["start"].isoformat()},
            "end": {"date": (holiday["end"] + timedelta(days=1)).isoformat()},
            "reminders": {"useDefault": False, "overrides": [{"method": "popup", "minutes": 1440}]},
            "extendedProperties": {"private": {
                "glasgowSchoolHoliday": "true",
                "holidayStart": holiday["start"].isoformat(),
                "holidayTitle": holiday["title"],
            }},
        }
        try:
            existing = self.service.events().list(
                calendarId=calendar_id,
                privateExtendedProperty=f"holidayStart={holiday['start'].isoformat()},holidayTitle={holiday['title']}",
                maxResults=10,
            ).execute().get("items", [])
            if existing:
                QMessageBox.information(self, APP_NAME, "This holiday is already in the selected calendar.")
                return
            created = self.service.events().insert(calendarId=calendar_id, body=event).execute()
            self.status_message(f"Added school holiday: {holiday['title']}.")
            if created.get("htmlLink"):
                webbrowser.open(created["htmlLink"])
        except Exception as exc:
            QMessageBox.critical(self, APP_NAME, f"Could not add the calendar event: {exc}")

    def add_all_holidays(self):
        if not hasattr(self, "holidays"):
            QMessageBox.warning(self, APP_NAME, "Load the school holidays first.")
            return
        upcoming = self.holidays[self.holidays["end"] >= date.today()]
        if upcoming.empty:
            QMessageBox.information(self, APP_NAME, "No upcoming school holidays are available.")
            return
        calendar_id = self.writable_calendar()
        if not calendar_id:
            QMessageBox.warning(self, APP_NAME, "No writable Google calendar is available.")
            return
        confirmation = QMessageBox.question(
            self,
            APP_NAME,
            f"Add all {len(upcoming)} upcoming school holidays to the selected Google Calendar?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if confirmation != QMessageBox.StandardButton.Yes:
            return

        try:
            result = add_school_holiday_events(self.service, calendar_id, upcoming)
            message = (
                f"Added {result.added} school holiday event(s); "
                f"skipped {result.already_present} already in the calendar."
            )
            self.status_message(message)
            QMessageBox.information(self, APP_NAME, message)
        except Exception as exc:
            QMessageBox.critical(
                self,
                APP_NAME,
                "Could not finish adding all school holidays. Some events may already have been added; "
                f"retrying will skip existing app-managed events.\n\n{exc}",
            )


def main():
    app = QApplication(sys.argv)
    window = MainWindow()
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
