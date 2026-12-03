import unittest
from datetime import date
from unittest.mock import patch

import glasgow_core


PRINT_CALENDAR = """
<table id="January_Calendar" class="Calendar">
  <tr><td colspan="7"><table class="Calendar"><tr><td><b>January</b></td></tr></table></td></tr>
  <tr>
    <td class="calendar-day"><table>
      <tr><td>4</td></tr>
      <tr><td><img src="../Images/Bins/cal_Brown.png"></td></tr>
    </table></td>
    <td class="calendar-day"><table>
      <tr><td>11</td></tr>
      <tr>
        <td><img src="../Images/Bins/cal_Green.png"></td>
        <td><img src="../Images/Bins/cal_Grey.png"></td>
      </tr>
    </table></td>
  </tr>
</table>
"""
for month in (
    "February", "March", "April", "May", "June", "July",
    "August", "September", "October", "November", "December",
):
    collection_day = (
        '<td class="calendar-day"><table><tr><td>15</td></tr>'
        '<tr><td><img src="../Images/Bins/cal_Blue.png"></td></tr></table></td>'
        if month == "December"
        else ""
    )
    PRINT_CALENDAR += (
        f'<table id="{month}_Calendar" class="Calendar">'
        f'<tr><td><table class="Calendar"><tr><td>{month}</td></tr></table></td></tr>'
        f"<tr>{collection_day}</tr>"
        "</table>"
    )


class FakeResponse:
    text = PRINT_CALENDAR

    def raise_for_status(self):
        pass


class CalendarParsingTests(unittest.TestCase):
    @patch("glasgow_core.requests.get", return_value=FakeResponse())
    def test_reads_calendar_tables_and_case_insensitive_bin_images(self, _get):
        calendar = glasgow_core.get_calendar("906700020977", 2026)

        self.assertEqual(
            calendar.to_dict("records"),
            [
                {"date": date(2026, 1, 4), "collections": "Organic Waste"},
                {
                    "date": date(2026, 1, 11),
                    "collections": "General Waste, Plastics, Cans & Cartons",
                },
                {
                    "date": date(2026, 12, 15),
                    "collections": "Paper, Card & Cardboard",
                },
            ],
        )

    def test_colour_names_handles_bin_names_containing_commas(self):
        self.assertEqual(
            glasgow_core.colour_names(
                "General Waste, Paper, Card & Cardboard, Plastics, Cans & Cartons"
            ),
            "Green General Waste, Blue Paper, Card & Cardboard, "
            "Grey Plastics, Cans & Cartons",
        )


if __name__ == "__main__":
    unittest.main()
