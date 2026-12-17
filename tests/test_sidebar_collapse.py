"""Attorney portal sidebar and page addresses."""
import re

import pytest


def test_sidebar_sections_are_collapsible_except_recent_clients(attorney_session):
    html = attorney_session.get("/attorney-portal").get_data(as_text=True)
    keys = re.findall(r'data-collapse="([a-z]+)"[^>]*aria-expanded="false" aria-controls="sb-\1"', html)
    assert keys == ["workspace", "clients", "searches"]
    for key in keys:
        assert f'id="sb-{key}" hidden' in html      # closed when the page opens
    assert 'id="sb-recent">' in html and 'id="sb-recent" hidden' not in html   # always open
    assert "js/attorney_sidebar.js" in html


@pytest.mark.parametrize("path", ["/attorney-portal/inbox", "/attorney-portal/clients",
                                  "/attorney-portal/clients/c1234abcd/documents"])
def test_portal_sub_addresses_serve_the_portal(attorney_session, path):
    r = attorney_session.get(path)
    assert r.status_code == 200
    html = r.get_data(as_text=True)
    assert 'id="portal-crumbs"' in html and "js/attorney_router.js" in html
    assert 'id="atty-tabs" class="client-page-head"' in html


def test_sub_addresses_need_an_attorney(client_session, client):
    assert client_session.get("/attorney-portal/clients/x").status_code in (302, 401, 403, 404)
    assert client.get("/attorney-portal/inbox").status_code in (302, 401, 403, 404)


def test_client_tabs_live_in_the_client_page_not_the_sidebar(attorney_session):
    html = attorney_session.get("/attorney-portal").get_data(as_text=True)
    sidebar = html.split('<aside class="portal-sidebar">')[1].split("</aside>")[0]
    assert "atty-tabs" not in sidebar and "showAttyTab" not in sidebar
    head = html.split('id="atty-tabs"')[1].split("</section>")[0]
    for tab in ("overview", "client-info", "time", "messages", "documents", "research", "security"):
        assert f'"showAttyTab",["{tab}"' in head, tab
