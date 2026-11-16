"""The firm's new-intake alert: full details while the portal is off, a bare notice once it is live."""

import pytest

import shared
from blueprints import email_service

FIELDS = {"full_name": "Dana <b>Cole</b>", "email": "dana@example.com", "phone": "(615) 555-0101",
          "case_type": "Criminal Defense", "matter_description": "Arrested Friday.\nDUI <script>x</script>",
          "court_date_1": "2026-11-20", "county": "Davidson", "court_name": "General Sessions",
          "case_no": "GS1", "referral_source": "Google", "dob": ""}


@pytest.fixture
def alerts(monkeypatch):
    sent = []
    monkeypatch.setattr(email_service, "_send", lambda *a, **kw: True)
    monkeypatch.setattr(email_service, "_send_firm_alert", lambda **kw: sent.append(kw))
    return sent


def _send(fields=FIELDS, urgent=None):
    email_service.send_intake_email(name=fields["full_name"], email=fields["email"],
                                    case_type=fields["case_type"], assigned_attorney="Endocide",
                                    urgent_dates=urgent or [], fields=fields)


def test_portal_off_alert_carries_the_details(alerts, monkeypatch):
    monkeypatch.setattr(shared, "PUBLIC_SITE_ONLY", True)
    _send(urgent=[{"label": "Court Date", "date": "2026-11-20", "days_away": 5}])
    (a,) = alerts
    assert a["subject"] == "[NEW INTAKE] Criminal Defense (URGENT) — Dana <b>Cole</b>"
    assert a["reply_to"] == "dana@example.com"
    html, text = a["html_body"], a["text_body"]
    for s in ('href="tel:6155550101"', 'href="mailto:dana@example.com"', "2026-11-20", "Davidson",
              "GS1", "Google", "Arrested Friday."):
        assert s in html, s
    assert "Name: Dana <b>Cole</b>" in text and "DUI <script>x</script>" in text and "URGENT" in text
    # Everything the stranger typed is escaped in the HTML.
    assert "<script>" not in html and "&lt;script&gt;" in html and "Dana &lt;b&gt;Cole" in html
    assert "Date of birth" not in html                     # blank fields are left out


def test_portal_live_alert_stays_bare(alerts, monkeypatch):
    monkeypatch.setattr(shared, "PUBLIC_SITE_ONLY", False)
    _send()
    (a,) = alerts
    assert a["subject"] == "[NEW INTAKE] Criminal Defense"
    assert "Dana" not in a["html_body"] + a["text_body"] and "555-0101" not in a["html_body"]
    assert "Incoming Leads" in a["html_body"] and not a.get("reply_to")


def test_intake_route_passes_the_fields(client, monkeypatch):
    seen = {}
    monkeypatch.setattr("blueprints.intake.send_intake_email", lambda **kw: seen.update(kw) or True)
    client.post("/intake/submit", json={"full_name": "Dana Cole", "email": "dana@example.com",
                                        "phone": "615-555-0101", "matter_description": "DUI"})
    assert seen["fields"]["phone"] == "615-555-0101" and seen["fields"]["matter_description"] == "DUI"



@pytest.mark.parametrize("bad", ["dana@example.com?cc=x@evil.com", "a@b.com,c@d.com", "Dana <dana@example.com>",
                                 "dana@example.com&body=hi", "no-at-sign", "a b@example.com"])
def test_odd_addresses_get_no_link_or_reply_to(alerts, monkeypatch, bad):
    monkeypatch.setattr(shared, "PUBLIC_SITE_ONLY", True)
    _send({**FIELDS, "email": bad})
    (a,) = alerts
    assert a["reply_to"] == "" and "mailto:" not in a["html_body"]
