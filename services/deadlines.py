"""services/deadlines.py — Tennessee court deadlines, computed by the rules.

Each rule below carries its citation and was checked against the rule's text
on tncourts.gov (Tenn. R. Civ. P. 6.01, 6.05, 12.01, 33.01, 34.02, 36.01,
56.03, 56.04, 59.02; Tenn. R. Crim. P. 33, 45; Tenn. R. App. P. 4, 21) and
the legal-holiday list in Tenn. Code Ann. § 15-1-101 on 2026-12-20.

How time is counted (Rule 6.01 / Crim. P. 45(a) / App. P. 21(a)):
- the day of the act or event is not counted;
- short periods (under 11 days in civil cases, under 7 in criminal and
  appellate) skip intermediate Saturdays, Sundays and legal holidays;
- a last day on a Saturday, Sunday, legal holiday or a day the clerk's office
  is closed moves to the next day that isn't one;
- service by mail adds 3 days (Civ. P. 6.05, Crim. P. 45(d)).

Legal holidays (§ 15-1-101): Jan 1, MLK Day, Washington Day, Memorial Day,
Juneteenth (June 19), July 4, Labor Day, Columbus Day, Veterans' Day (Nov 11),
Thanksgiving, Dec 25 and Good Friday; on a Sunday the Monday is the holiday, on
a Saturday the Friday. Election days and days the governor appoints are also
holidays, and clerk closures count for filings: those vary, so the attorney
passes them as closed_days. The day after Thanksgiving is NOT a legal holiday.

Counting backward from a hearing ("at least 30 days before") lands on the
previous business day when the count ends on a non-business day: the earlier,
safe date. Where the rules leave room for doubt the earlier date is used and
the result says so. Every result is for the attorney to confirm: local rules
and court orders can change any of these periods.
"""

from datetime import date, timedelta

CIVIL, CRIMINAL, APPEAL, SESSIONS = "civil", "criminal", "appeal", "general sessions"
SHORT = {CIVIL: 11, CRIMINAL: 7, APPEAL: 7, SESSIONS: None}   # None: calendar days only

RULES = {
    "civil_answer": dict(
        title="Answer to complaint", area=CIVIL, days=30, after=True,
        trigger="service of the summons and complaint on the defendant", cite="Tenn. R. Civ. P. 12.01",
        notes=["A Rule 12 motion changes the time: 15 days after notice the court denied or postponed it."]),
    "civil_answer_after_rule12": dict(
        title="Responsive pleading after a Rule 12 motion is denied or postponed", area=CIVIL, days=15,
        after=True, trigger="notice of the court's action on the motion", cite="Tenn. R. Civ. P. 12.01(1)"),
    "civil_reply_counterclaim": dict(
        title="Reply to counterclaim", area=CIVIL, days=30, after=True, mail=True,
        trigger="service of the answer containing the counterclaim", cite="Tenn. R. Civ. P. 12.01"),
    "interrogatory_answers": dict(
        title="Answers or objections to interrogatories", area=CIVIL, days=30, after=True, mail=True,
        defendant_45=True, trigger="service of the interrogatories", cite="Tenn. R. Civ. P. 33.01"),
    "production_response": dict(
        title="Written response to requests for production", area=CIVIL, days=30, after=True, mail=True,
        defendant_45=True, trigger="service of the requests", cite="Tenn. R. Civ. P. 34.02"),
    "admission_responses": dict(
        title="Answers or objections to requests for admission", area=CIVIL, days=30, after=True, mail=True,
        defendant_45=True, trigger="service of the requests", cite="Tenn. R. Civ. P. 36.01",
        notes=["Matters not answered or objected to in time are ADMITTED."]),
    "msj_serve_motion": dict(
        title="Serve motion for summary judgment (latest day)", area=CIVIL, days=30, after=False,
        trigger="the hearing on the motion", cite="Tenn. R. Civ. P. 56.04"),
    "msj_response": dict(
        title="Response to summary judgment (statement of facts and opposing affidavits)", area=CIVIL,
        days=5, after=False, trigger="the hearing on the motion",
        cite="Tenn. R. Civ. P. 56.03, 56.04"),
    "civil_new_trial": dict(
        title="Motion for new trial or to alter or amend (filed and served)", area=CIVIL, days=30,
        after=True, trigger="entry of the judgment", cite="Tenn. R. Civ. P. 59.02",
        notes=["Runs from entry of judgment, not service: no added days for mail."]),
    "notice_of_appeal": dict(
        title="Notice of appeal (filed with the appellate court clerk)", area=APPEAL, days=30, after=True,
        trigger="entry of the judgment appealed from", cite="Tenn. R. App. P. 4(a)",
        notes=["Can't be extended (Tenn. R. App. P. 21(b)); jurisdictional in civil cases.",
               "A timely post-judgment motion (e.g. Rule 59) changes when the 30 days start: see "
               "Tenn. R. App. P. 4(b) and 4(c)."]),
    "general_sessions_appeal": dict(
        title="Appeal from general sessions to circuit court", area=SESSIONS, days=10, after=True,
        trigger="the general sessions judgment", cite="Tenn. Code Ann. § 27-5-108",
        notes=["Jurisdictional: a late appeal is dismissed.",
               "Counted in calendar days (Tenn. Code Ann. § 1-3-102), the earlier and safer reading; "
               "don't rely on Rule 6.01's short-period rule for more time."]),
    "criminal_new_trial": dict(
        title="Motion for new trial (in writing)", area=CRIMINAL, days=30, after=True,
        trigger="entry of the order of sentence", cite="Tenn. R. Crim. P. 33(b)",
        notes=["The court may not extend this time (Tenn. R. Crim. P. 45(b)(3)).",
               "Amendments are liberally allowed until the day of the hearing."]),
    "criminal_motion_notice": dict(
        title="Serve written motion and notice of hearing (latest day)", area=CRIMINAL, days=5,
        after=False, trigger="the hearing", cite="Tenn. R. Crim. P. 45(c)(1)",
        notes=["Unless a rule or court order sets a different period."]),
    "criminal_state_affidavits": dict(
        title="State's opposing affidavits on a motion for new trial", area=CRIMINAL, days=10, after=True,
        trigger="filing of the defendant's affidavits", cite="Tenn. R. Crim. P. 33(c)(2)(B)",
        notes=["The court may extend up to 20 more days for good cause or by written stipulation."]),
}


class DeadlineError(ValueError):
    pass


# ── Holidays ─────────────────────────────────────────────────────────────────

def _nth_weekday(year, month, weekday, n):
    d = date(year, month, 1)
    d += timedelta(days=(weekday - d.weekday()) % 7)
    return d + timedelta(weeks=n - 1)


def _last_weekday(year, month, weekday):
    d = date(year, month + 1, 1) - timedelta(days=1) if month < 12 else date(year, 12, 31)
    return d - timedelta(days=(d.weekday() - weekday) % 7)


def _easter(year):
    a, b, c = year % 19, year // 100, year % 100
    d, e = b // 4, b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month, day = divmod(h + l - 7 * m + 114, 31)
    return date(year, month, day + 1)


def holidays(year: int) -> dict:
    """{date: name} of Tennessee legal holidays (§ 15-1-101) observed in `year`."""
    fixed = {date(year, 1, 1): "New Year's Day", date(year, 6, 19): "Juneteenth",
             date(year, 7, 4): "Independence Day", date(year, 11, 11): "Veterans' Day",
             date(year, 12, 25): "Christmas Day"}
    out = {}
    for d, name in fixed.items():
        if d.weekday() == 6:
            out[d + timedelta(days=1)] = name + " (observed)"
        elif d.weekday() == 5:
            out[d - timedelta(days=1)] = name + " (observed)"
        else:
            out[d] = name
    # New Year's Day of next year on a Saturday is observed on Dec 31 of this year.
    if date(year + 1, 1, 1).weekday() == 5:
        out[date(year, 12, 31)] = "New Year's Day (observed)"
    out[_nth_weekday(year, 1, 0, 3)] = "Martin Luther King, Jr. Day"
    out[_nth_weekday(year, 2, 0, 3)] = "Washington Day"
    out[_last_weekday(year, 5, 0)] = "Memorial Day"
    out[_nth_weekday(year, 9, 0, 1)] = "Labor Day"
    out[_nth_weekday(year, 10, 0, 2)] = "Columbus Day"
    out[_nth_weekday(year, 11, 3, 4)] = "Thanksgiving Day"
    out[_easter(year) - timedelta(days=2)] = "Good Friday"
    return out


def _why_closed(d: date, closed: set) -> str:
    if d.weekday() == 5:
        return "a Saturday"
    if d.weekday() == 6:
        return "a Sunday"
    name = holidays(d.year).get(d)
    if name:
        return f"{name}, a legal holiday"
    if d in closed:
        return "a day you marked closed"
    return ""


def _fmt(d: date) -> str:
    return f"{d:%a %b} {d.day}, {d.year}"


def _parse(value, what) -> date:
    try:
        return date.fromisoformat(str(value or "").strip()[:10])
    except ValueError:
        raise DeadlineError(f"{what} must be a date like 2027-01-05.") from None


# ── Counting ─────────────────────────────────────────────────────────────────

def _count(start: date, days: int, forward: bool, short: int | None, closed: set, steps: list) -> date:
    step = timedelta(days=1 if forward else -1)
    if short and days < short:
        d, n = start, 0
        while n < days:
            d += step
            if not _why_closed(d, closed):
                n += 1
        steps.append(f"{days} days is under {short}, so Saturdays, Sundays and legal holidays in between "
                     f"aren't counted: {_fmt(d)}.")
    else:
        d = start + step * days
        steps.append(f"{days} days {'after' if forward else 'before'}: {_fmt(d)}.")
    why = _why_closed(d, closed)
    while why:
        nxt = d + step
        steps.append(f"{_fmt(d)} is {why}, so it moves to {_fmt(nxt)}"
                     + ("." if forward else " (the earlier day, to be safe)."))
        d, why = nxt, _why_closed(nxt, closed)
    return d


def compute(rule: str, on: str, served_by_mail: bool = False, summons_served: str = "",
            closed_days=None) -> dict:
    """The deadline for `rule` counted from `on` (the trigger date, or the hearing
    date for "before" rules), with each step explained."""
    r = RULES.get(rule)
    if not r:
        raise DeadlineError("Unknown rule. Rules: " + ", ".join(RULES))
    start = _parse(on, "The date")
    closed = {_parse(c, "Each closed day") for c in (closed_days or [])}
    short = SHORT[r["area"]]
    days, notes = r["days"], list(r.get("notes") or [])
    steps = [f"Counted from {r['trigger']}: {_fmt(start)} (that day isn't counted)."
             if r["after"] else f"Counted back from {r['trigger']}: {_fmt(start)} (that day isn't counted)."]
    if served_by_mail:
        if r.get("mail"):
            days += 3
            steps.append(f"Served by mail: 3 days added (Tenn. R. Civ. P. 6.05), {days} days in all.")
        else:
            notes.append("Service by mail adds no time here: this period doesn't run from service of a paper.")
    due = _count(start, days, r["after"], short, closed, steps)

    if r.get("defendant_45") and summons_served:
        s = _parse(summons_served, "summons_served")
        steps.append(f"A defendant may instead answer within 45 days after service of the summons and "
                     f"complaint ({_fmt(s)}):")
        alt = _count(s, 45, True, short, closed, steps)
        if alt > due:
            steps.append(f"The later date applies: {_fmt(alt)}.")
            due = alt
        else:
            steps.append(f"That is no later, so {_fmt(due)} stands.")
    elif r.get("defendant_45"):
        notes.append("If the responding party is a defendant recently served, the time may run to 45 days "
                     "after service of the summons and complaint: give summons_served to check.")

    return {"rule": rule, "title": r["title"], "due": due.isoformat(), "due_display": _fmt(due),
            "citation": r["cite"], "counted_from": start.isoformat(), "steps": steps, "notes": notes,
            "verify": "Confirm against the rule, any local rule and any court order before relying on it. "
                      "Election days, governor-appointed days and clerk closures aren't known here unless "
                      "passed as closed_days."}


def rule_list() -> list:
    return [{"rule": k, "title": r["title"], "area": r["area"], "days": r["days"],
             "direction": "after" if r["after"] else "before", "counted_from": r["trigger"],
             "citation": r["cite"]} for k, r in RULES.items()]
