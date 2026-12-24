"""blueprints/public.py — Public-facing pages and lead capture."""

import logging

from datetime import date, datetime
from flask import (
    Blueprint, Response, abort, current_app, jsonify, redirect, render_template, request,
    send_from_directory, url_for,
)

import re
import secrets

import shared
from services import blog, indexnow, storage
from shared import public, csrf_exempt
from services.security import rate_limit
from shared import (
    require_auth, require_attorney, CASE_SEARCHES_DIR, CASE_ATTORNEY_MAP,
    FIRM_NAME, MANAGING_PARTNER, SERVICE_COUNTIES, partner_photo_filename,
    get_anthropic_client, MODEL,
)
from services.storage import _load_page_visits, _save_page_visits, write_json
from blueprints.email_service import send_lead_email
from blueprints.practice_areas import (
    PRACTICE_AREAS, EMERGING_TECH_AREAS, EMERGING_TECH_TOPICS, other_areas,
)

log = logging.getLogger(__name__)

public_bp = Blueprint("public", __name__)


@public_bp.route("/")
@public
@require_auth
def index():
    return render_template("index.html", areas=PRACTICE_AREAS)


@public_bp.route("/meet-the-firm")
@public
@require_auth
def meet_the_firm():
    return render_template(
        "meet_the_firm.html", all_areas=PRACTICE_AREAS,
        og_image_file="og-meet-madison.jpg",
        og_image_alt=f"{MANAGING_PARTNER['display']}, trial attorney, {FIRM_NAME}, Nashville")


# ── Search engines and browsers ───────────────────────────────────────────────

# Public pages listed in sitemap.xml (practice pages are added from the data).
_SITEMAP_ENDPOINTS = (
    "public.index", "public.meet_the_firm", "public.emerging_tech", "public.why_nashville",
    "public.case_search", "public.how_it_works", "intake.intake",
)


@public_bp.route("/favicon.ico")
@public
def favicon():
    """Browsers and Google ask for /favicon.ico at the site root."""
    return send_from_directory(current_app.static_folder, "favicon.ico",
                               mimetype="image/vnd.microsoft.icon", max_age=86400)


# Google Search Console ownership check: it fetches this exact file from the root.
GOOGLE_SITE_VERIFICATION = "google60e1ea6c610b5ed3.html"


@public_bp.route(f"/{GOOGLE_SITE_VERIFICATION}")
@public
def google_site_verification():
    return Response(f"google-site-verification: {GOOGLE_SITE_VERIFICATION}",
                    mimetype="text/html")


# IndexNow ownership check: engines fetch the key file before trusting a ping.
@public_bp.route(f"/{indexnow.KEY}.txt")
@public
def indexnow_key():
    return Response(indexnow.KEY, mimetype="text/plain")


# AI search, assistant and training crawlers, named so the welcome is explicit.
# They share the "*" group's rules: the public site yes, portals and tools no.
_AI_CRAWLERS = (
    "GPTBot", "OAI-SearchBot", "ChatGPT-User",
    "ClaudeBot", "Claude-SearchBot", "Claude-User", "anthropic-ai",
    "PerplexityBot", "Perplexity-User", "Google-Extended", "Applebot-Extended",
    "Amazonbot", "meta-externalagent", "DuckAssistBot", "MistralAI-User", "CCBot",
)


@public_bp.route("/robots.txt")
@public
def robots_txt():
    lines = (["User-agent: *"] + [f"User-agent: {bot}" for bot in _AI_CRAWLERS] + [
        "Allow: /",
        "Disallow: /portal/", "Disallow: /client-portal", "Disallow: /attorney-portal",
        "Disallow: /client-login", "Disallow: /attorney-login", "Disallow: /research",
        "Disallow: /drafting", "Disallow: /calendar/", "Disallow: /api/",
        "Disallow: /blog/review/",
        "",
        "# Plain-text guide to this site for AI assistants: " + url_for("public.llms_txt", _external=True),
        "Sitemap: " + url_for("public.sitemap_xml", _external=True),
    ])
    return Response("\n".join(lines) + "\n", mimetype="text/plain")


# ── AI assistants (llms.txt, see llmstxt.org) ────────────────────────────────

def _llms_header():
    return [
        f"# {FIRM_NAME}",
        "",
        f"> {FIRM_NAME} is a client-centered solo law practice in Nashville, Tennessee, led by "
        f"{MANAGING_PARTNER['display']}, {MANAGING_PARTNER['title']}. It pairs traditional "
        "practice (criminal defense including DUI, drug possession, probation violations and "
        "domestic assault, orders of protection, wills and estate planning, civil litigation "
        "including small claims, garnishments and liens, civil rights litigation) with dedicated support for cryptocurrency and digital assets "
        "(crypto estate planning and Bitcoin inheritance, digital asset structuring, stablecoins "
        "and agentic commerce, real-world asset tokenization).",
        "",
        "- Service area: Nashville and Middle Tennessee ("
        + ", ".join(SERVICE_COUNTIES) + " counties).",
        "- The attorney is a trial attorney who has been involved in the crypto space since 2017. "
        "Clients work with him directly, start to finish.",
        "- Consultations: a free 30-minute phone call.",
        f"- Phone: {shared.FIRM_PHONE_DISPLAY}. Office: "
        + ", ".join(p.strip() for p in shared.FIRM_ADDRESS.split(";") if p.strip()) + ".",
        "- Nothing on this site is legal advice. Readers should consult an attorney about their "
        "own situation.",
        "",
    ]


@public_bp.route("/llms.txt")
@public
@require_auth
def llms_txt():
    def link(endpoint, title, note, **kw):
        return f"- [{title}]({url_for(endpoint, _external=True, **kw)}): {note}"

    lines = _llms_header() + ["## Practice areas", ""]
    lines += [link("public.practice_area", a["name"], a["tagline"], slug=s)
              for s, a in PRACTICE_AREAS.items()]
    lines += [
        "", "## The firm", "",
        link("public.index", "Home", "Overview of the firm and every practice area."),
        link("public.meet_the_firm", "Meet the Firm", f"About {MANAGING_PARTNER['name']}, the firm's attorney."),
        link("public.how_it_works", "How It Works", "From the first message to a written engagement and a secure client portal."),
        link("intake.intake", "Schedule a consultation", "Intake form for new clients."),
        "", "## Emerging tech", "",
        link("public.emerging_tech", "Emerging Tech", "Hub for AI, blockchain, stablecoin and tokenization law, with short briefings."),
        link("public.why_nashville", "Why Nashville", "Nashville as a growing tech hub, including Oracle's East Bank campus."),
        link("public.case_search", "Case Search", "Free lookup of official Tennessee court records by county."),
        "", "## Blog", "",
        link("blog.index", "Blog", "Plain-English articles, Q&As and tips on criminal defense, crypto law, civil rights and estate planning."),
        link("blog.feed", "RSS feed", "New posts, newest first."),
    ]
    lines += [link("blog.post", p["title"], p["summary"], slug=p["slug"]) for p in blog.published_posts()]
    lines += [
        "", "## Optional", "",
        link("public.llms_full_txt", "Full text", "Every practice page and briefing in one plain-text file."),
    ]
    return Response("\n".join(lines) + "\n", mimetype="text/plain")


@public_bp.route("/llms-full.txt")
@public
@require_auth
def llms_full_txt():
    lines = _llms_header()
    for slug, a in PRACTICE_AREAS.items():
        lines += [f"## {a['name']}", "",
                  url_for("public.practice_area", slug=slug, _external=True), "", a["tagline"], ""]
        if a.get("overview"):
            lines += [a["overview"], ""]
        if a.get("helps"):
            lines += ["How the firm helps:"] + [f"- {h}" for h in a["helps"]] + [""]
        if a.get("focus"):
            lines += ["Focus areas:"] + [f"- {f}" for f in a["focus"]] + [""]
        if a.get("structures"):
            lines += ["Structures:"]
            lines += [f"- {s['name']}: {s['summary']}" + (f" Fits: {s['fits']}" if s.get("fits") else "")
                      for s in a["structures"]]
            lines += [""]
        for f in a.get("faqs", []):
            lines += [f"### {f['q']}", "", f["a"], ""]
    lines += ["## Emerging tech briefings", "", url_for("public.emerging_tech", _external=True), ""]
    for t in EMERGING_TECH_TOPICS:
        lines += [f"### {t['title']} ({t['label']})", "", t["body"], ""]
    posts = blog.published_posts()
    if posts:
        lines += ["## Blog posts", ""]
    for p in posts:
        lines += [f"### {p['title']}", "", url_for("blog.post", slug=p["slug"], _external=True), "",
                  p["summary"], "", p["body"], ""]
    return Response("\n".join(lines), mimetype="text/plain")


@public_bp.route("/sitemap.xml")
@public
def sitemap_xml():
    urls = [url_for(e, _external=True) for e in _SITEMAP_ENDPOINTS]
    urls += [url_for("public.practice_area", slug=s, _external=True) for s in PRACTICE_AREAS]
    urls.append(url_for("blog.index", _external=True))
    body = "".join(f"  <url><loc>{u}</loc></url>\n" for u in urls)
    for p in blog.published_posts():
        day = (p.get("updated_at") or p.get("published_at") or "")[:10]
        lastmod = f"<lastmod>{day}</lastmod>" if day else ""
        loc = url_for("blog.post", slug=p["slug"], _external=True)
        body += f"  <url><loc>{loc}</loc>{lastmod}</url>\n"
    xml = ('<?xml version="1.0" encoding="UTF-8"?>\n'
           '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n'
           + body + "</urlset>\n")
    return Response(xml, mimetype="application/xml")


@public_bp.route("/case-search")
@public
@require_auth
def case_search():
    return render_template("case_search.html")


@public_bp.route("/how-it-works")
@public
@require_auth
def how_it_works():
    return render_template("how_it_works.html")


@public_bp.route("/why-nashville")
@public
@require_auth
def why_nashville():
    return render_template("why_nashville.html")


@public_bp.route("/emerging-tech")
@public
@require_auth
def emerging_tech():
    areas = {slug: PRACTICE_AREAS[slug] for slug in EMERGING_TECH_AREAS}
    return render_template("emerging_tech.html", areas=areas, topics=EMERGING_TECH_TOPICS)


# Renamed practice areas: old URLs keep working.
_MOVED_PRACTICE_AREAS = {
    "real-estate-tokenization": "rwa-tokenization",
    "criminal-defense":         "dui-drugs-probation",
}


# Practice areas no longer offered: their old pages point to the Emerging Tech hub.
_RETIRED_PRACTICE_AREAS = {"ai-emerging-tech", "defi-digital-assets"}


@public_bp.route("/practice/<slug>")
@public
@require_auth
def practice_area(slug):
    if slug in _RETIRED_PRACTICE_AREAS:
        return redirect(url_for("public.emerging_tech"), 301)
    if slug == "family-law":   # no longer offered; nothing here replaces it
        return redirect(url_for("public.index"), 301)
    if slug in _MOVED_PRACTICE_AREAS:
        return redirect(url_for("public.practice_area", slug=_MOVED_PRACTICE_AREAS[slug]), 301)
    area = PRACTICE_AREAS.get(slug)
    if not area:
        abort(404)
    attorney = {
        "name":  MANAGING_PARTNER["name"],
        "role":  MANAGING_PARTNER["title"],
        "blurb": "A client-centered trial attorney with dedicated support for DeFi and digital assets. "
                 "You work with him directly, start to "
                 "finish — no hand-offs to associates.",
        "photo": partner_photo_filename(),
    }
    return render_template("practice_area.html", area=area, slug=slug,
                           attorney=attorney, other_areas=other_areas(slug))


def _field(data: dict, key: str, limit: int) -> str:
    """A posted string field, trimmed and capped; anything else becomes ""."""
    v = data.get(key, "")
    return v.strip()[:limit] if isinstance(v, str) else ""


@public_bp.route("/capture/lead", methods=["POST"])
@public
@csrf_exempt
@require_auth
@rate_limit("lead", limit=5, window=3600)
def capture_lead():
    data = request.get_json()
    if not data:
        return jsonify({"error": "No data received."}), 400

    name = _field(data, "name", 200)
    if not name:
        return jsonify({"error": "Name is required."}), 400

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    # A random name: the visitor's own text never becomes part of a path.
    filename   = f"{timestamp}_{secrets.token_hex(6)}_lead.json"
    case_type  = _field(data, "case_type", 100)

    record = {
        "timestamp":         timestamp,
        "name":              name,
        "phone":             _field(data, "phone", 40),
        "email":             _field(data, "email", 200),
        "case_type":         case_type,
        "source":            _field(data, "source", 100),
        "notes":             _field(data, "notes", 5000),
        "assigned_attorney": CASE_ATTORNEY_MAP.get(case_type, MANAGING_PARTNER["username"]),
    }

    storage.write_encrypted_json(shared.LEADS_DIR / filename, record)

    # Auto-reply email: warm acknowledgment + booking link
    if record.get("email", "").strip():
        try:
            send_lead_email(
                name              = name,
                email             = record["email"],
                case_type         = case_type,
                assigned_attorney = record["assigned_attorney"],
            )
        except Exception:
            log.warning("Ignored error in public", exc_info=True)

    return jsonify({"success": True})


@public_bp.route("/follow-up/schedule", methods=["POST"])
@public
@csrf_exempt
@require_auth
@rate_limit("followup", limit=5, window=3600)
def follow_up_schedule():
    data = request.get_json()
    if not data:
        return jsonify({"error": "No data received."}), 400

    name  = _field(data, "name", 200)
    phone = _field(data, "phone", 40)
    if not name or not phone:
        return jsonify({"error": "Name and phone number are required."}), 400

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    filename   = f"{timestamp}_{secrets.token_hex(6)}_followup.json"
    case_type  = _field(data, "case_type", 100)

    record = {
        "timestamp":         timestamp,
        "type":              "follow_up",
        "name":              name,
        "phone":             phone,
        "case_type":         case_type,
        "message":           _field(data, "message", 5000),
        "assigned_attorney": CASE_ATTORNEY_MAP.get(case_type, MANAGING_PARTNER["username"]),
    }

    storage.write_encrypted_json(shared.LEADS_DIR / filename, record)

    return jsonify({"success": True})


# How many prior turns of the public chat to replay to the model.
_CHAT_HISTORY_TURNS = 12

CHAT_CLOSED_REPLY = (
    f"Thanks for reaching out to {FIRM_NAME}. Our office is not accepting new clients "
    "or offering consultations until after January 1, 2027, so this chat can't answer "
    "questions or set up an appointment yet. If you have an urgent legal problem, such "
    "as an arrest, an upcoming court date, or a filing deadline, please contact another "
    "licensed Tennessee attorney right away rather than waiting. Please don't share "
    "personal or confidential details here. We look forward to hearing from you in the "
    "new year."
)


@public_bp.route("/chat/message", methods=["POST"])
@public
@csrf_exempt
@require_auth
@rate_limit("chat", limit=30, window=600)
def chat_message():
    """Public marketing-site chat widget.

    Deliberately anonymous: it never looks up or writes to a client account.
    Logged-in clients talk to their attorney through /portal/client/message,
    which authenticates them via the session instead of a posted username.
    """
    data = request.get_json() or {}
    text = _field(data, "message", 4000)
    if not text:
        return jsonify({"error": "Message is empty."}), 400
    if date.today() < shared.CHAT_OPENS_ON:
        return jsonify({"success": True, "reply": CHAT_CLOSED_REPLY})

    system = (
        f"You are a helpful legal assistant for {FIRM_NAME}, a Nashville, Tennessee law "
        f"practice led by {MANAGING_PARTNER['display']}. It is a client-centered firm "
        "for criminal defense (DUI, drug possession, probation violations, domestic assault), "
        "wills and estate planning, and cryptocurrency estate planning, including Bitcoin "
        "inheritance and digital asset trusts. It also handles orders of protection, civil litigation "
        "(small claims, debt lawsuits, garnishments, liens, contract disputes), civil rights litigation, digital asset structuring, stablecoins and agentic commerce, "
        "and real-world asset tokenization, across Nashville and Middle Tennessee. Someone who "
        "has been arrested or has a court date coming up should call the office. It does not handle personal injury cases. The attorney is a trial attorney who has been involved in the crypto space since "
        "2017, and the firm focuses on representing individuals against bigger players. A core "
        "belief of the firm is that client representation and decentralization share one idea: protecting the individual, their privacy, and their "
        "fundamental rights from overreaching power. You help answer "
        "general legal questions and direct "
        "people to schedule a consultation for specific legal advice (a free "
        "30-minute phone call; legal work after that is under a written fee agreement). "
        f"The office phone is {shared.FIRM_PHONE_DISPLAY}. Always recommend "
        "consulting with an attorney for personalized advice."
    )

    # Replay the conversation so follow-up questions keep their context.
    turns = []
    for turn in (data.get("history") or [])[-_CHAT_HISTORY_TURNS:]:
        role    = turn.get("role")
        if not isinstance(turn, dict):
            continue
        content = turn.get("content")
        content = content.strip()[:4000] if isinstance(content, str) else ""
        if role in ("user", "assistant") and content:
            turns.append({"role": role, "content": content})
    # The model requires an alternating transcript that starts with the user.
    while turns and turns[0]["role"] != "user":
        turns.pop(0)
    turns.append({"role": "user", "content": text})

    try:
        ai      = get_anthropic_client()
        message = ai.messages.create(
            model=MODEL,
            max_tokens=1024,
            system=system,
            messages=turns,
        )
        return jsonify({"success": True, "reply": message.content[0].text})
    except Exception:
        # Log the detail for us; never show provider errors to site visitors.
        current_app.logger.exception("Website chat failed")
        return jsonify({"error": "The assistant is unavailable right now."}), 500


@public_bp.route("/api/track-visit", methods=["POST"])
@public
@csrf_exempt
@require_auth
@rate_limit("visit", limit=120, window=600)
def api_track_visit():
    data = request.get_json() or {}
    page = data.get("page", "unknown")
    if not isinstance(page, str) or not re.fullmatch(r"[A-Za-z0-9_\-/]{1,60}", page):
        return jsonify({"success": True})
    visits = _load_page_visits()
    if page not in visits and len(visits) >= 200:
        return jsonify({"success": True})
    visits[page] = visits.get(page, 0) + 1
    _save_page_visits(visits)
    return jsonify({"success": True})


@public_bp.route("/api/page-visits")
@require_attorney
def api_page_visits():
    """Marketing analytics — attorney dashboard only, not public."""
    return jsonify(_load_page_visits())


# ── Case-search helpers ────────────────────────────────────────────────────────

_DAVIDSON_URLS = {
    "criminal": ("https://sci.ccc.nashville.gov/Search/Search",
                 "Criminal Court Clerk — Davidson County"),
    "civil":    ("https://caselink.nashville.gov/public/",
                 "Davidson County Civil Courts (CaseLink)"),
}


def _clerk_url(county: str, case_type: str):
    key = case_type.lower()
    if county.lower() == "davidson":
        return _DAVIDSON_URLS.get(key, _DAVIDSON_URLS["criminal"])
    subdomain = county.lower().replace(" ", "")
    path = "cmCaseList.aspx" if key == "criminal" else "cvCaseList.aspx"
    return (f"https://{subdomain}.tncrtinfo.com/{path}",
            f"{county} County Court Clerk (TNCRTInfo)")


# ── Case search ────────────────────────────────────────────────────────────────

@public_bp.route("/api/case-search", methods=["POST"])
@public
@require_auth
@rate_limit("case_search", limit=30, window=600)
def api_case_search():
    data      = request.get_json(force=True) or {}
    county    = _field(data, "county", 60)
    if county and not re.fullmatch(r"[A-Za-z .'\-]+", county):
        return jsonify({"error": "Please select a county and case type."}), 400
    case_type = (data.get("case_type") or "").strip().lower()
    if not county or case_type not in ("criminal", "civil"):
        return jsonify({"error": "Please select a county and case type."}), 400
    url, court_name = _clerk_url(county, case_type)
    record = {
        "timestamp":   datetime.now().isoformat(),
        "county":      county,
        "case_type":   case_type,
        "ip":          request.remote_addr,
        "destination": url,
    }
    ts = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    write_json(CASE_SEARCHES_DIR / f"search_{ts}.json", record)
    return jsonify({"url": url, "court_name": court_name})
