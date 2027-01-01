"""Dedicated practice-area pages and their links from the homepage/footer."""

from markupsafe import escape

import pytest

from blueprints.public import PRACTICE_AREAS


def test_every_practice_area_page_renders(client):
    for slug, area in PRACTICE_AREAS.items():
        resp = client.get(f"/practice/{slug}")
        assert resp.status_code == 200, slug
        html = resp.get_data(as_text=True)
        # Jinja autoescapes "&", so compare against the escaped form (names
        # like "DeFi & Digital Assets" would otherwise never match).
        assert str(escape(area["name"])) in html
        for item in area["focus"]:
            assert str(escape(item)) in html


def test_unknown_practice_area_404s(client):
    assert client.get("/practice/not-a-real-area").status_code == 404


def test_practice_page_cta_prefills_the_first_case_type(client):
    resp = client.get("/practice/nashville-dui-attorney")
    html = resp.get_data(as_text=True)
    assert "/intake?case_type=Criminal%20Defense%20%E2%80%94%20DUI" in html


def test_practice_page_links_to_other_areas_not_itself(client):
    resp = client.get("/practice/civil-litigation")
    html = resp.get_data(as_text=True)
    section = html.split("Other practice areas", 1)[1]
    for slug in PRACTICE_AREAS:
        if slug == "civil-litigation":
            continue
        assert f"/practice/{slug}" in section
    # The "other areas" list itself must not link back to the current page
    # (the site-wide footer legitimately does, so this is scoped to that list).
    other_areas_block = section.split("</section>", 1)[0]
    assert 'href="/practice/civil-litigation"' not in other_areas_block


def test_every_practice_page_has_a_personal_note(client):
    from blueprints.practice_areas import PRACTICE_AREAS
    for slug, area in PRACTICE_AREAS.items():
        assert area["story"]["paras"], slug
        html = client.get(f"/practice/{slug}").get_data(as_text=True)
        assert "From Madison" in html and area["story"]["heading"] in html, slug


def test_practice_area_case_types_route_to_the_managing_partner():
    """MT Legal is a solo practice: every case type a practice page offers must
    route to the managing partner shown on that page -- otherwise the page
    would promise one attorney and the backend would hand the client to another."""
    from shared import CASE_ATTORNEY_MAP, MANAGING_PARTNER
    for slug, area in PRACTICE_AREAS.items():
        for case_type in area["case_types"]:
            assert CASE_ATTORNEY_MAP.get(case_type) == MANAGING_PARTNER["username"], (
                f"{slug}: {case_type!r} routes to {CASE_ATTORNEY_MAP.get(case_type)!r}")


def test_practice_area_case_types_exist_in_intake_dropdown():
    html = open("templates/intake.html", encoding="utf-8").read()
    for slug, area in PRACTICE_AREAS.items():
        for case_type in area["case_types"]:
            assert f'<option value="{case_type}">' in html, (slug, case_type)


def test_tokenization_page_renders_process_and_faqs(client):
    html = client.get("/practice/rwa-tokenization").get_data(as_text=True)
    area = PRACTICE_AREAS["rwa-tokenization"]
    for step in area["process"]:
        assert str(escape(step["title"])) in html
    for faq in area["faqs"]:
        assert str(escape(faq["q"])) in html


def test_homepage_practice_grid_links_to_dedicated_pages(client):
    html = client.get("/").get_data(as_text=True)
    for slug in PRACTICE_AREAS:
        assert f'href="/practice/{slug}"' in html


CRIMINAL = [s for s, a in PRACTICE_AREAS.items() if a["group"] == "criminal"]
PLANNING = [s for s, a in PRACTICE_AREAS.items() if a["group"] == "planning"]


def test_homepage_leads_with_three_ways_in(client):
    html = client.get("/").get_data(as_text=True)
    paths = html.split('class="ed-paths"', 1)[1].split('class="ed-paths-more"', 1)[0]
    assert paths.count("<h2>") == 3
    assert "sued over a debt" in paths and "arrested or charged" in paths and "my crypto" in paths
    # Criminal defense sits in the middle and calls; the others book a call with their own case type.
    assert paths.index("sued over a debt") < paths.index("tel:+1") < paths.index("my crypto")
    assert paths.count("/intake?case_type=Civil%20Litigation") == 1
    assert paths.count("/intake?case_type=Estate%20Planning") == 1


def test_other_practice_areas_stay_in_the_menu(client):
    from blueprints.practice_areas import practice_menu
    html = client.get("/").get_data(as_text=True)
    menu = html.split('id="practice-menu"', 1)[1].split("</nav>", 1)[0]
    for slug in PRACTICE_AREAS:
        assert f'href="/practice/{slug}"' in menu, slug
    assert sum(len(links) for _, links in practice_menu()) == len(PRACTICE_AREAS)


@pytest.mark.parametrize("slug", CRIMINAL)
def test_criminal_pages_put_the_phone_first(client, slug):
    html = client.get(f"/practice/{slug}").get_data(as_text=True)
    head = html.split('class="ed-page-head"', 1)[1].split("</section>", 1)[0]
    assert head.index('href="tel:+1') < head.index("/intake?case_type=Criminal%20Defense")
    assert 'class="call-bar"' in html


@pytest.mark.parametrize("slug", PLANNING)
def test_planning_pages_put_booking_first(client, slug):
    html = client.get(f"/practice/{slug}").get_data(as_text=True)
    head = html.split('class="ed-page-head"', 1)[1].split("</section>", 1)[0]
    assert head.index("/intake?case_type=Estate%20Planning") < head.index('href="tel:+1')
    assert 'class="call-bar"' not in html


@pytest.mark.parametrize("slug,title", [
    ("nashville-dui-attorney", "Nashville DUI Attorney"),
    ("nashville-domestic-assault-attorney", "Nashville Domestic Assault Attorney"),
    ("nashville-probation-violation-attorney", "Nashville Probation Violation Attorney"),
    ("murfreesboro-criminal-defense-attorney", "Murfreesboro Criminal Defense Attorney"),
    ("nashville-estate-planning-attorney", "Nashville Estate Planning Attorney"),
    ("tennessee-cryptocurrency-estate-planning-attorney", "Tennessee Cryptocurrency Estate Planning"),
])
def test_landing_pages_are_titled_and_in_the_sitemap(client, slug, title):
    html = client.get(f"/practice/{slug}").get_data(as_text=True)
    assert f"<title>{title}" in html and "Attorney</h1>" in html
    assert f"/practice/{slug}</loc>" in client.get("/sitemap.xml").get_data(as_text=True)


def test_every_practice_page_title_and_description_is_different(client):
    import re
    seen = set()
    for slug in PRACTICE_AREAS:
        html = client.get(f"/practice/{slug}").get_data(as_text=True)
        seen.add((re.search("<title>(.*?)</title>", html).group(1),
                  re.search('name="description" content="([^"]*)"', html).group(1)))
    assert len(seen) == len(PRACTICE_AREAS)
    assert len({t for t, _ in seen}) == len({d for _, d in seen}) == len(PRACTICE_AREAS)


def test_murfreesboro_page_does_not_claim_an_office_there(client):
    html = client.get("/practice/murfreesboro-criminal-defense-attorney").get_data(as_text=True)
    assert "Do you have an office in Murfreesboro?" in html and "No. Our office is in downtown Nashville" in html
    assert '"serviceType"' in html
    service = html.split('"@type": "Service"', 1)[1].split("}, {", 1)[0]
    assert "Rutherford County" in service and "Davidson County" not in service


def test_homepage_practice_cards_have_no_numbers(client):
    html = client.get("/").get_data(as_text=True)
    practice_section = html.split('id="practice"', 1)[1].split("</section>", 1)[0]
    assert "01" not in practice_section and "<span class=\"ed-num\">" not in practice_section


def test_footer_practice_links_point_to_practice_pages(client):
    html = client.get("/").get_data(as_text=True)
    assert 'href="/practice/dui-drugs-probation"' in html
    assert 'href="/practice/domestic-violence"' in html
    assert "/practice/personal-injury" not in html
    assert 'href="/practice/civil-rights"' in html
    assert 'href="/practice/stablecoins"' in html
    assert 'href="/practice/civil-litigation"' in html


def test_intake_prefills_case_type_only_for_known_options():
    html = open("templates/intake.html", encoding="utf-8").read()
    assert "case_type" in html and "URLSearchParams" in html


def test_emerging_tech_hub_links_its_areas_and_renders_topics(client):
    from blueprints.practice_areas import EMERGING_TECH_AREAS, EMERGING_TECH_TOPICS
    html = client.get("/emerging-tech").get_data(as_text=True)
    for slug in EMERGING_TECH_AREAS:
        assert f'href="/practice/{slug}"' in html
    for t in EMERGING_TECH_TOPICS:
        assert str(escape(t["title"])) in html


def test_homepage_boxes_open_meet_madison_and_emerging_tech(client):
    html = client.get("/").get_data(as_text=True)
    assert 'href="/meet-the-firm"' in html and 'href="/emerging-tech"' in html


def test_no_numbered_step_boxes_on_public_pages(client):
    for path in ["/", "/meet-the-firm", "/emerging-tech",
                 *(f"/practice/{slug}" for slug in PRACTICE_AREAS)]:
        assert "ed-process" not in client.get(path).get_data(as_text=True), path


@pytest.mark.parametrize("path", ["/research", "/drafting"])
def test_research_and_drafting_tools_are_attorney_only(client, attorney_session, path):
    assert client.get(path).status_code == 302          # public visitor -> attorney login
    assert attorney_session.get(path).status_code == 200


def test_public_pages_do_not_link_attorney_tools(client):
    for path in ["/", "/meet-the-firm", "/emerging-tech", "/practice/dui-drugs-probation"]:
        html = client.get(path).get_data(as_text=True)
        assert 'href="/research"' not in html and 'href="/drafting"' not in html, path


def test_why_nashville_page_renders_and_is_linked_from_homepage(client):
    assert client.get("/why-nashville").status_code == 200
    assert 'href="/why-nashville"' in client.get("/").get_data(as_text=True)


def test_homepage_explore_boxes_all_open_pages(client):
    html = client.get("/").get_data(as_text=True)
    explore = html.split("ed-boxes--explore", 1)[1].split("</section>", 1)[0]
    assert "<details" not in explore
    for href in ["/meet-the-firm", "/emerging-tech", "/case-search", "/how-it-works"]:
        assert f'href="{href}"' in explore
        assert client.get(href).status_code == 200
    # Questions and service area are always expanded on the homepage.
    assert "Is there a consultation fee?" in html and "Davidson County" in html


def test_service_area_counties_link_to_case_search_with_county_preset(client):
    from shared import SERVICE_COUNTIES
    html = client.get("/").get_data(as_text=True)
    for c in SERVICE_COUNTIES:
        assert f'href="/case-search?county={c}"' in html
    page = client.get("/case-search?county=Bedford").get_data(as_text=True)
    assert "URLSearchParams(location.search).get('county')" in page
    assert '<option value="Bedford">' in page


def test_old_real_estate_tokenization_url_redirects(client):
    resp = client.get("/practice/real-estate-tokenization")
    assert resp.status_code == 301 and resp.headers["Location"].endswith("/practice/rwa-tokenization")


@pytest.mark.parametrize("slug", ["ai-emerging-tech", "defi-digital-assets"])
def test_retired_practice_pages_redirect_to_emerging_tech(client, slug):
    resp = client.get(f"/practice/{slug}")
    assert resp.status_code == 301 and resp.headers["Location"].endswith("/emerging-tech")


def test_stablecoins_page_covers_agentic_payments(client):
    html = client.get("/practice/stablecoins").get_data(as_text=True)
    assert "Stablecoins &amp; Agentic Commerce" in html and "What are agentic payments?" in html


def test_old_criminal_defense_url_redirects_to_the_dui_page(client):
    resp = client.get("/practice/criminal-defense")
    assert resp.status_code == 301 and resp.headers["Location"].endswith("/practice/dui-drugs-probation")


def test_personal_injury_is_gone_from_the_public_site(client):
    assert client.get("/practice/personal-injury").status_code == 404
    for path in ["/", "/intake", "/meet-the-firm", "/llms.txt"]:
        html = client.get(path).get_data(as_text=True).lower()
        assert "personal injury" not in html and "personal-injury" not in html, path


def test_criminal_sub_types_use_the_criminal_portal_prompts():
    from services import prompts
    for t in ("Criminal Defense — DUI", "Criminal Defense — Domestic Violence"):
        assert prompts.issuespot_prompt(t) == prompts.ISSUESPOT_PROMPTS["Criminal Defense"]
        assert prompts.draft_prompt(t).startswith(prompts.DRAFT_PROMPTS["Criminal Defense"])


def test_homepage_cards_pop_out_and_keep_their_buttons_outside(client):
    html = client.get("/").get_data(as_text=True)
    paths = html.split('class="ed-paths"', 1)[1].split('class="ed-paths-more"', 1)[0]
    cards = paths.split('<details class="ed-path-pop">')[1:]
    assert len(cards) == 3
    for card in cards:
        popout, buttons = card.split("</details>", 1)
        assert 'class="ed-box-body"' in popout
        # A closed card must still show its call or booking button.
        assert "btn " not in popout and "btn " in buttons
    arrest = next(card for card in cards if "arrested or charged" in card)
    for slug in CRIMINAL:
        assert f'href="/practice/{slug}"' in arrest


@pytest.mark.parametrize("slug", PRACTICE_AREAS)
def test_questions_are_pop_out_boxes(client, slug):
    html = client.get(f"/practice/{slug}").get_data(as_text=True)
    faq = html.split('id="faq"', 1)[1].split("</section>", 1)[0]
    assert "ed-boxes--pop" in faq
    assert faq.count("<details") == len(PRACTICE_AREAS[slug]["faqs"])


def test_phone_banner_keeps_blog_and_client_login_reachable(client):
    html = client.get("/").get_data(as_text=True)
    header = html.split('class="site-header"', 1)[1].split("</header>", 1)[0]
    menu = header.split('id="practice-menu"', 1)[1].split('class="nav-link', 1)[0]
    assert 'class="nav-menu-phone"><a href="/blog' in menu
    # One Client Login for wide screens, one for phones; CSS shows only one.
    assert header.count(">Client Login</a>") == 2
    assert header.count("nav-link--phone") == 1


def test_something_else_shows_a_few_areas_and_folds_the_rest(client):
    from blueprints.practice_areas import practice_menu
    html = client.get("/").get_data(as_text=True)
    block = html.split('class="ed-paths-more"', 1)[1].split("</section>", 1)[0]
    shown, folded = block.split('<details class="ed-more">', 1)
    for slug in ("domestic-violence", "civil-litigation", "civil-rights"):
        assert f'href="/practice/{slug}"' in shown
    # Every area in the menu's list appears exactly once, shown or folded.
    for slug, _label in practice_menu()[2][1]:
        assert block.count(f'href="/practice/{slug}"') == 1
    assert "See more" in folded and folded.count("<a ") == len(practice_menu()[2][1]) - 3


def test_homepage_boxes_come_before_the_courthouse_quote(client):
    html = client.get("/").get_data(as_text=True)
    assert html.index("ed-paths-more") < html.index("ed-boxes--explore") < html.index("ed-quote--divider")


def test_civil_litigation_replaced_family_law(client):
    html = client.get("/practice/civil-litigation").get_data(as_text=True)
    for word in ("small claims", "garnish", "lien", "$25,000"):
        assert word in html.lower()
    assert "/intake?case_type=Civil%20Litigation" in html
    old = client.get("/practice/family-law")
    assert old.status_code == 301 and old.headers["Location"].endswith("/")
    for page in ("/", "/practice/civil-rights", "/sitemap.xml", "/llms.txt"):
        body = client.get(page).get_data(as_text=True).lower()
        assert "civil-litigation" in body and "family-law" not in body and "family law" not in body


def test_criminal_defense_is_the_middle_card_and_phones_start_on_it(client):
    html = client.get("/").get_data(as_text=True)
    paths = html.split('class="ed-paths"', 1)[1].split('class="ed-paths-more"', 1)[0]
    cards = paths.split('<details class="ed-path-pop">')[:3]
    assert [c.rstrip().endswith('ed-path--urgent">') for c in cards] == [False, True, False]
    assert "row.scrollLeft" in paths
