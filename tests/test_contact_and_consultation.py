"""The firm's phone and address on every public page, and one free consultation."""

import json
import re

import pytest

import shared
from config import _phone_display

PAGES = ["/", "/how-it-works", "/meet-the-firm", "/practice/civil-rights", "/emerging-tech", "/intake"]


@pytest.mark.parametrize("typed", ["615-606-2603", "+1 615-606-2603", "(615) 606-2603", "16156062603"])
def test_phone_is_shown_one_way(typed):
    assert _phone_display(typed) == "615-606-2603"


def test_an_unusual_phone_is_left_alone():
    assert _phone_display("615-606-2603 ext 4") == "615-606-2603 ext 4"


@pytest.mark.parametrize("path", PAGES)
def test_pages_show_phone_address_and_no_consultation_fee(client, monkeypatch, path):
    monkeypatch.setattr(shared, "FIRM_PHONE_DISPLAY", "615-606-2603")
    monkeypatch.setattr(shared, "FIRM_ADDRESS", "611 Commerce Street, Suite 2611; Nashville, TN 37203")
    html = client.get(path).get_data(as_text=True)
    assert 'href="tel:+16156062603"' in html and "611 Commerce Street, Suite\u00a02611<br>Nashville, TN 37203" in html
    assert "30-minute" in html
    assert not re.search(r"consultation (has a )?fee is|brief call at no cost|full consultation", html)
    firm = json.loads(re.search(r'ld\+json">\s*(\{.*?"LegalService".*?\n  \})', html, re.S).group(1))
    assert firm["telephone"] == "+1-615-606-2603"
    assert firm["address"]["streetAddress"] == "611 Commerce Street, Suite 2611"
    assert firm["address"]["postalCode"] == "37203"


def test_llms_txt(client):
    text = client.get("/llms.txt").get_data(as_text=True)
    assert "free 30-minute phone call" in text and "611 Commerce Street" in text
