def test_dashboard_has_calendar_status(attorney_session):
    html = attorney_session.get("/attorney-portal").get_data(as_text=True)
    assert 'id="calendar-status-body"' in html and "js/app.js" in html
