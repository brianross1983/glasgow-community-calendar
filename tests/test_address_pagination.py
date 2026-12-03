import unittest
from unittest.mock import patch

import glasgow_core


PAGE_ONE = """
<input name="__VIEWSTATE" value="page-one">
<table>
  <tr><th>Select Address</th></tr>
  <tr><td><a href="javascript:__doPostBack('ctl00$Application$Addresses$Select0','')">Select</a></td>
      <td>210 Castlebay Street, Glasgow, G22 7NB</td></tr>
</table>
<a href="javascript:__doPostBack('ctl00$Application$Addresses$Page2','')">2</a>
"""
PAGE_TWO = """
<input name="__VIEWSTATE" value="page-two">
<table>
  <tr><th>Select Address</th></tr>
  <tr><td><a href="javascript:__doPostBack('ctl00$Application$Addresses$Select1','')">Select</a></td>
      <td>214 Castlebay Street, Glasgow, G22 7NB</td></tr>
</table>
<a href="javascript:__doPostBack('ctl00$Application$Addresses$Page3','')">3</a>
<a href="javascript:__doPostBack('ctl00$Application$Addresses$Page1','')">1</a>
"""
PAGE_THREE = """
<input name="__VIEWSTATE" value="page-three">
<table>
  <tr><th>Select Address</th></tr>
  <tr><td><a href="javascript:__doPostBack('ctl00$Application$Addresses$Select1','')">Select</a></td>
      <td>216 Castlebay Street, Glasgow, G22 7NB</td></tr>
</table>
<a href="javascript:__doPostBack('ctl00$Application$Addresses$Page1','')">1</a>
"""


class FakeResponse:
    def __init__(self, text="", url=""):
        self.text = text
        self.url = url

    def raise_for_status(self):
        pass


class FakeSession:
    def __init__(self, responses):
        self.headers = {}
        self.responses = responses
        self.posts = []

    def get(self, *args, **kwargs):
        return self.responses.pop(0)

    def post(self, url, data, **kwargs):
        self.posts.append(data.copy())
        return self.responses.pop(0)


class AddressPaginationTests(unittest.TestCase):
    def test_lookup_all_pages_and_replay_pages_before_select(self):
        lookup_session = FakeSession([
            FakeResponse(),
            FakeResponse(PAGE_ONE),
            FakeResponse(PAGE_TWO),
            FakeResponse(PAGE_THREE),
        ])
        select_session = FakeSession([
            FakeResponse(),
            FakeResponse(PAGE_ONE),
            FakeResponse(PAGE_TWO),
            FakeResponse(PAGE_THREE),
            FakeResponse(url="https://example.test/PrintCalendar.aspx?UPRN=12345"),
        ])

        with patch.object(
            glasgow_core.requests,
            "Session",
            side_effect=[lookup_session, select_session],
        ):
            addresses = glasgow_core.lookup_addresses("G22 7NB")
            selected = addresses[2]
            uprn = glasgow_core.select_address(
                "G22 7NB",
                selected["event_target"],
                selected["page_targets"],
            )

        self.assertEqual(
            [address["address"] for address in addresses],
            [
                "210 Castlebay Street, Glasgow, G22 7NB",
                "214 Castlebay Street, Glasgow, G22 7NB",
                "216 Castlebay Street, Glasgow, G22 7NB",
            ],
        )
        self.assertEqual(
            selected["page_targets"],
            [
                "ctl00$Application$Addresses$Page2",
                "ctl00$Application$Addresses$Page3",
            ],
        )
        self.assertEqual(uprn, "12345")
        self.assertEqual(
            [post["__EVENTTARGET"] for post in select_session.posts[1:]],
            [
                "ctl00$Application$Addresses$Page2",
                "ctl00$Application$Addresses$Page3",
                "ctl00$Application$Addresses$Select1",
            ],
        )


if __name__ == "__main__":
    unittest.main()
