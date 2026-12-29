"""Attorney desk. All projections are separate from the billing ledger."""
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from hashlib import sha256
import json
import secrets
import threading

import shared
from services import audit, billing, case_tasks, caseload, court_settings, daily_picture, doc_index
from services import follow_ups, matter_checklists, storage
from services import assistant_tools as t

YEAR = 2027
TARGET = 150300
CASH = 132855
GOALS = {"Retained": 24, "Estate": 15, "Digital trust": 6}
STAGES = {
    "Contact": ["Substantive update", "Jail visit", "Attempted contact"],
    "Opportunity": ["Inquiry", "Screening", "Scheduled", "Consulted", "Agreement", "Payment due", "Retained", "Declined", "Closed"],
    "Assignment": ["In progress", "Waiting on third party", "Requires attorney judgment", "Completed"],
    "Relationship": ["Attorney", "CPA", "Advisor", "Bitcoin Park", "Other"],
    "Expense": ["Operating", "Marketing"],
    "Appointment": ["Open", "Submitted", "Approved", "Paid"],
}
_lock = threading.Lock()


def day(raw):
    try:
        return date.fromisoformat(str(raw)[:10])
    except ValueError:
        return None


def path(atty):
    return shared.FIRM_SETTINGS_DIR / "desk" / (sha256(atty.encode()).hexdigest() + ".json")


def records(atty):
    p = path(atty)
    if not p.exists():
        return {}
    data = storage.read_encrypted_json(p)
    if not isinstance(data, dict):
        raise t.ToolError("Desk unavailable. Check the encrypted store before making changes.")
    return data


def rows(atty, clients):
    names = {c["username"] for c in clients}
    data = {k: v for k, v in records(atty).items() if not v.get("client") or v["client"] in names}
    accessible_leads = set()
    for f in shared.LEADS_DIR.glob("*.json"):
        lead = storage.read_encrypted_json(f) or {}
        if lead.get("assigned_attorney") != atty:
            continue
        key = "lead-" + sha256(f.name.encode()).hexdigest()[:16]
        accessible_leads.add(key)
        if key in data or lead.get("archived"):
            continue
        stamp = str(lead.get("timestamp", ""))
        try:
            received = datetime.strptime(stamp[:8], "%Y%m%d").date()
        except ValueError:
            received = day(stamp)
        data[key] = dict(id=key, kind="Opportunity", label=t._line(lead.get("name"), 140) or "Unnamed lead",
                         source=t._line(lead.get("source")), status="Inquiry", on=str(received or ""),
                         note="", due="", client="", amount=0, hours=0, track="", revision="")
    for key in list(data):
        if key.startswith("lead-") and key not in accessible_leads:
            del data[key]
    return sorted(data.values(), key=lambda r: (r["due"] or "9999", r["label"]))


def number(value):
    try:
        n = Decimal(str(value or 0))
        if n.is_finite() and 0 <= n <= 10000000 and n == n.quantize(Decimal(".01")):
            return float(n)
    except InvalidOperation:
        pass
    raise t.ToolError("Use a nonnegative amount or hours with at most two decimals.")


def prepare(atty, inp):
    key = inp.get("id", "")
    old = next((r for r in rows(atty, t._my_clients(atty, True)) if r["id"] == key), {})
    if key and (not old or old["revision"] != inp.get("revision", "")):
        raise t.ToolError("Item unavailable or changed. Reload the desk.")
    r = {**old, **inp}
    kind = r.get("kind")
    if kind not in STAGES or r.get("status") not in STAGES[kind] or old and kind != old["kind"]:
        raise t.ToolError("Choose a valid record type and status.")
    item = {k: t._line(r.get(k), 1000 if k == "note" else 160)
            for k in ("label", "source", "note", "due", "consult", "on", "track", "client", "kind", "status")}
    if not item["label"]:
        raise t.ToolError("Give the record a name.")
    item["on"] = item["on"] or date.today().isoformat()
    for field in ("due", "consult", "on"):
        if item[field] and (not day(item[field]) or str(day(item[field])) != item[field]):
            raise t.ToolError("Use YYYY-MM-DD.")
    if item["status"]=="Consulted" and not item["consult"]:
        item["consult"]=item["on"]
    if item["client"]:
        item["client"] = t.resolve_client(atty, item["client"])["username"]
    if kind == "Contact" and (not item["client"] or day(item["on"]) > date.today()):
        raise t.ToolError("A recorded contact needs a client and a date through today.")
    if kind == "Opportunity":
        item["received"] = old.get("received") or old.get("on") or item["on"]
        if item["status"] in ("Retained", "Closed"):
            item["engaged"] = old.get("engaged") or (old.get("on") if old.get("status") in ("Retained","Closed") else item["on"])
        if day(item["on"]) < day(item["received"]):
            raise t.ToolError("Activity predates the original inquiry.")
    if old.get("client") and item["client"] != old["client"]:
        raise t.ToolError("A linked record stays with its client.")
    item.update(amount=number(r.get("amount")), hours=number(r.get("hours")), id=key)
    if kind=="Appointment" and not 0 < item["hours"] <= 24:
        raise t.ToolError("Enter actual hours for a single work date (up to 24).")
    if kind == "Opportunity" and item["status"] in ("Retained", "Closed") and not item["track"]:
        raise t.ToolError("Choose the retained practice area.")
    if item["track"] and item["track"] not in (*GOALS, "Other"):
        raise t.ToolError("Unknown practice area.")
    if kind in ("Relationship", "Opportunity"):
        item["history"] = list(old.get("history", []))
        if old and any(item[k] != old.get(k) for k in ("on","status","note","due")):
            item["history"].append({k:old.get(k,"") for k in ("on","status","note","due")})
    return item, f"{kind} · {item['label']} · {item['status']} · {item['on']} · {item['hours']} h · ${item['amount']:,.2f} · {item['source']} · {item['track']} · {item['client']} · {item['due']} · {item['note']}"


def save(atty, inp):
    with _lock:
        item, _ = prepare(atty, inp)
        data = records(atty)
        key = item["id"] or secrets.token_hex(10)
        if key in data and data[key]["revision"] != inp.get("revision"):
            raise t.ToolError("Reload the current record.")
        data[key] = dict(item, id=key, revision=secrets.token_hex(8))
        storage.write_encrypted_json(path(atty), data)
    audit.record("desk_updated", actor=atty, role="attorney", detail=key)
    return "Saved internal desk item " + key + ". No billing or external action."


def nashville_today():
    from zoneinfo import ZoneInfo
    return datetime.now(ZoneInfo("America/Chicago")).date()


def docket(clients, start, days=1):
    """Read only open matters. Never borrow the primary setting for another case."""
    entries = []
    for c in clients:
        if c.get("archived"):
            continue
        for case in caseload.cases_for(c, identify_current=True):
            when = day(case["next_court_date"])
            if not when or not start <= when < start + timedelta(days=days):
                continue
            setting = court_settings.setting_for(c) if case["current"] else {}
            clock = court_settings.clean_time(setting.get("time")) or ""
            entries.append(dict(**case, clock=clock, time=court_settings.time_label(clock),
                                room=setting.get("courtroom") or "", judge=setting.get("judge") or "",
                                hearing=setting.get("setting_type") or ""))
    slots = Counter((r["next_court_date"], r["clock"]) for r in entries)
    for r in entries:
        r["overlap"] = bool(r["clock"] and slots[r["next_court_date"], r["clock"]] > 1)
    return sorted(entries, key=lambda r: (r["next_court_date"], r["clock"] or "99", r["court"], r["client"]))


def marketing(items, start, end, today):
    """Group by inquiry date, with outcomes through today and spend in the same window."""
    if not start or not end or start > end:
        raise t.ToolError("Choose a valid start and end date in order.")
    groups = defaultdict(Counter)
    undated = 0
    for row in items:
        lead = row["kind"] == "Opportunity"
        if not lead and (row["kind"] != "Expense" or row["status"] != "Marketing"):
            continue
        when = day(row.get("received") or row["on"]) if lead else day(row["on"])
        if not when:
            undated += 1
            continue
        if not start <= when <= min(today,end):
            continue
        source = " ".join(row["source"].casefold().split()) or "unknown"
        g = groups[source]
        cents = round(row["amount"] * 100)
        if not lead:
            g["spend"] += cents
            continue
        g["leads"] += 1
        consult = day(row.get("consult"))
        if consult and when <= consult <= today:
            g["consults"] += 1
        signed = day(row.get("engaged") or row["on"])
        if row["status"] in ("Retained","Closed") and signed and when <= signed <= today:
            g["won"] += 1
            g["fees"] += cents
            g["missing_fee"] += int(not cents)
        elif row["status"] == "Declined":
            g["declined"] += 1
        else:
            g["open"] += 1
            if not row.get("due") or row["due"] <= str(today):
                g["follow"] += 1

    def metrics(source, g):
        def rate(n, d):
            return round(n / d, 2) if d else None
        spend = g["spend"]/100
        return dict(source=source, leads=g["leads"], consults=g["consults"], retained=g["won"],
                    declined=g["declined"], active=g["open"], follow=g["follow"], fees=g["fees"]/100,
                    missing_fee=g["missing_fee"], spend=spend, conversion=rate(g["won"]*100,g["leads"]),
                    cost_per_lead=rate(spend,g["leads"]) if spend else None,
                    cost_per_win=rate(spend,g["won"]) if spend else None,
                    fee_multiple=rate(g["fees"],g["spend"]) if not g["missing_fee"] else None)
    channels = [metrics(k,v) for k,v in groups.items()]
    return dict(start=str(start), end=str(end), through=str(today), undated=undated,
                totals=metrics("All sources",sum(groups.values(),Counter())),
                channels=sorted(channels,key=lambda x:(-x["retained"],-x["leads"],x["source"])))


def score(items, clients, today):
    """One opportunity per engagement, one appointment row per work period.
    Portal receipts are independent of the production register."""
    counts = Counter()
    stages = Counter()
    hours = Decimal(0)
    gross = expenses = 0
    weekly = 0
    claims = Counter()
    monthly = [dict(month=date(YEAR,n,1).strftime("%b"), cents=0, paid=0, expenses=0, wins=0)
               for n in range(1,13)]
    source_fees = Counter()
    intake_count = 0
    start = today - timedelta(days=today.weekday())
    for r in items:
        when = day(r["on"])
        if r["kind"] == "Opportunity":
            stages[r["status"]] += 1
            when = day(r.get("engaged")) or when
            received = day(r.get("received")) or when
            if received and received.year == YEAR and received <= today:
                intake_count += 1
        if not when or when.year != YEAR or when > today:
            continue
        month = monthly[when.month - 1]
        cents = round(r["amount"] * 100)
        if r["kind"] == "Appointment":
            month["cents"] += round(r["hours"]*7000)
            hours += Decimal(str(r["hours"]))
            claims[r["status"]] += r["hours"]
            if when >= start:
                weekly += r["hours"]
        elif r["kind"] == "Expense":
            month["expenses"] += cents
            expenses += cents
        elif r["kind"] == "Opportunity":
            if r["status"] in ("Retained", "Closed"):
                counts[r["track"]] += 1
                gross += cents
                source_fees[r["track"]] += cents
                month["cents"] += cents
                month["wins"] += 1
    gross = round(gross / 100 + float(hours) * 70, 2)
    for c in clients:
        for p in c.get("payments") or []:
            if (d := day(p.get("date"))) and d.year == YEAR and d <= today:
                monthly[d.month-1]["paid"] += storage.payment_cents(p)
    paid = sum(m["paid"] for m in monthly)/100
    source_fees["Appointed"] = round(hours*7000)
    expected = round(float(hours)*70*.85 + (gross-float(hours)*70)*.9, 2)
    elapsed = min(365, max(0, (today - date(YEAR, 1, 1)).days + 1))
    weekly_consults=sum(1 for i in items if i["kind"]=="Opportunity" and day(i.get("consult")) and start<=day(i["consult"])<=today)
    return dict(monthly=monthly, inquiries=intake_count, expected=expected,
                practice_fees={k:v/100 for k,v in source_fees.items()},
                weekly_consults=weekly_consults,gross=gross, payments=paid, expenses=expenses / 100, target=TARGET, cash_target=CASH,
                gap=round(TARGET-gross, 2), cash_gap=round(CASH-paid, 2), pace=round(TARGET*elapsed/365),
                projected=round(gross*365/elapsed) if elapsed else None, hours=float(hours), weekly=round(weekly,2),
                claims=dict(claims), stages=dict(stages), counts={k: counts[k] for k in GOALS}, goals=GOALS,
                channels=marketing(items, date(YEAR,1,1), date(YEAR,12,31), today)["channels"])


def reviewed(c):
    return [e for e in c.get("billing_log") or [] if not e.get("rejected") and not e.get("pending_review")]


def monitor(c, today, contacts=()):
    flags = []
    # The legacy last_communication field is also advanced by timekeeping.
    # Only explicit contacts count as verified updates. A sent message is evidence to check.
    verified = [day(r["on"]) for r in contacts if r["status"] in ("Jail visit","Substantive update")]
    contact = max((d for d in verified if d and d <= today), default=None)
    sent = max((d for m in c.get("messages") or [] if m.get("from")=="attorney"
                and (d:=day(m.get("date"))) and d<=today), default=None)
    if not contact or (today-contact).days >= 14:
        flags.append("Check substantive contact · " + (str(contact) if contact else "unverified")
                     + (f" · last portal message {sent}" if sent else ""))
    if any(r.get("status") in ("sent","partly signed") for r in c.get("esign_requests") or []):
        flags.append("Signature outstanding · verify current status")
    if c.get("custody") in (True,"yes","In custody","Incarcerated","incarcerated"):
        visits = [day(c.get("last_jail_visit"))] + [day(i["on"]) for i in contacts if i["status"]=="Jail visit"]
        visit = max((d for d in visits if d and d<=today),default=None)
        if not visit or (today-visit).days>=14:
            flags.append("Check jail visit history and schedule contact")
    if (setting:=day(c.get("next_court_date"))) and setting<today:
        flags.append("Past court setting · verify outcome and next appearance")
    history = daily_picture.timeline(c, today-timedelta(days=60), today, limit=1000)["events"]
    activity = [e for e in history if e["type"] not in ("Case deadline", "Court date", "Payment", "Statement issued")]
    if not any((today-day(e["date"])).days < 14 for e in activity) and not any(0 <= (today-day(i["on"])).days < 14 for i in contacts):
        flags.append("No recent activity in the 14-day timeline")
    entries = c.get("billing_log") or []
    logged = {str(e.get("date"))[:10] for e in entries if not e.get("rejected")}
    gaps = sorted({(e["date"],e["type"]) for e in history
                   if e["date"] not in logged and (today-day(e["date"])).days < 30
                   and (e["type"] in ("Message to the client", "Filed", "Court date") or
                        any(k in e["type"].lower() for k in ("draft", "document", "email", "visit")))
                   and "changed on" not in e.get("what","")})
    meeting,_ = t._meeting_date(c.get("next_meeting") or "")
    if meeting and 0 < (today-meeting).days < 30 and str(meeting) not in logged:
        gaps.append((str(meeting),"Scheduled meeting · verify attendance"))
    for i in contacts:
        if str(i["on"]) not in logged and 0 <= (today-day(i["on"])).days < 30:
            gaps.append((i["on"],i["status"]))
    if any(e.get("pending_review") for e in entries):
        flags.append("Automatic time awaiting review")
    for task in case_tasks.list_tasks(c["username"]):
        if task.get("due") and task["due"] <= str(today+timedelta(days=2)):
            flags.append(f"{task['due']} · {task['text']}")
    checklist = matter_checklists.summary(c)
    for i in checklist["items"]:
        if not i["status"] and any(k in i["label"].lower() for k in ("discovery","signature","jail","visit")):
            flags.append("Open checklist · " + i["label"])
    return flags, gaps


def overview(atty, today=None):
    today = today or date.today()
    clients = t._my_clients(atty, True)
    items = rows(atty, clients)
    alerts, gaps, upcoming = [], [], []
    for c in clients:
        if c.get("archived"):
            continue
        u, name = c["username"], t._name(c)
        contacts = [i for i in items if i["kind"]=="Contact" and i["client"]==u]
        flags, missing = monitor(c, today, contacts)
        alerts.extend((name, u, flag) for flag in flags)
        gaps.extend((name, u, d, kind) for d,kind in missing)
        for label,e in (c.get("case_dates") or {}).items():
            if isinstance(e,dict) and (d:=day(e.get("date"))) and today <= d <= today+timedelta(days=7):
                upcoming.append((str(d),name,label))
    from services import inbox
    logged = {c["username"]:{str(e.get("date"))[:10] for e in c.get("billing_log") or [] if not e.get("rejected")} for c in clients}
    for mail in inbox.items(atty):
        if not mail["handled"]:
            alerts.append((mail["client"],mail["username"],"Awaiting reply · "+mail["kind_label"]))
        elif (d:=day(mail["when"])) and 0 <= (today-d).days < 30 and str(d) not in logged.get(mail["username"],set()):
            gaps.append((mail["client"],mail["username"],str(d),"Handled correspondence · verify work date"))
    for i in items:
        if i["kind"]=="Assignment" and i["status"]=="Requires attorney judgment":
            alerts.append((i["label"],i["client"],"Attorney decision needed"))
            continue
        if i["status"] in ("Declined","Closed","Completed","Paid","Retained"):
            continue
        if i["due"] and i["due"] <= str(today):
            alerts.append((i["label"],i["client"],i["due"]+" · "+i["status"]))
        elif i["kind"] == "Relationship" and not i["due"] and day(i["on"]) and (today-day(i["on"])).days >= 60:
            alerts.append((i["label"],"", "Reconnect · 60+ days"))
        elif i["kind"] == "Opportunity" and not i["due"]:
            alerts.append((i["label"],"", i["status"]+" · set a next step"))
    return dict(today=str(today), court=docket(clients,today,3),
                alerts=alerts, gaps=sorted(set(gaps),key=lambda row:row[2],reverse=True), dates=sorted(upcoming), register=items,
                score=score(items,clients,today), follow=follow_ups.open_items(atty,within=1),
                intakes=len(t._intakes(atty)))


def packet(atty, client):
    c = t.resolve_client(atty, client)
    u = c["username"]
    t._audit_read(atty, c, "Court and closeout review")
    info = json.loads(t.get_client_details(atty,u))
    info["next_court_setting"] = court_settings.setting_for(c)
    history = [h.get("previous") or {} for h in c.get("court_settings_history") or []]
    logs = reviewed(c)
    recent = daily_picture.timeline(c,date.today()-timedelta(days=90),date.today(),limit=10)
    return dict(info=info, previous=history[-3:], tasks=case_tasks.list_tasks(u), recent=recent["events"],
                checklist=[i["label"] for i in matter_checklists.summary(c)["items"] if not i["status"]],
                facts={k:c.get(k) for k in ("custody","bond","plea_offer","goals","judge","disposition","courtroom")},
                accounting=json.loads(t.get_billing_status(atty,u)), hours=billing._hours(logs),
                services=[(e.get("date"), e.get("category") or "Professional services", e.get("hours")) for e in logs],
                pending=sum(bool(e.get("pending_review")) for e in c.get("billing_log") or []),
                multiple=len(caseload.cases_for(c,True))>1)


def closeout(atty, client):
    p = packet(atty,client)
    if p["multiple"]:
        raise t.ToolError("Multiple matters share this account. Separate their time and records before closeout.")
    info, bill = p["info"],p["accounting"]
    due = [f"{k} · {v}" for k,v in info["case_dates"].items() if v and v >= str(date.today())]
    receipt = ["RECEIPT OF SERVICES", "THIS IS NOT A BILL",info["client"], info["case_no"],
               "Service date · Category · Hours"]
    receipt += [f"{d} · {cat} · {hrs}" for d,cat,hrs in p["services"]]
    receipt += [f"Total recorded hours · {p['hours']:.2f}", "No payment is requested by this receipt."]
    letter = [f"Dear {info['client']},", "I am writing about the conclusion of my work on "
              + (info["case_no"] or info["case_type"] or "[matter]") + ".",
              "Outcome · "+str(p["facts"]["disposition"] or "[verify disposition and date]"),
              "Your remaining obligations · [confirm obligations, deadlines and any appeal rights]",
              *due, "Enclosures · [confirm final documents and receipt of services]",
              "Thank you for trusting MT Legal with your matter.",shared.MANAGING_PARTNER["display"]]
    memo = ["INTERNAL · Attorney review required before closure",
            f"Statements ${bill['total_billed']:,.2f} · Payments ${bill['total_paid']:,.2f} · Ledger balance ${bill['amount_due']:,.2f}",
            f"Unbilled hours {bill['unbilled_hours']} · Pending entries {p['pending']}",
            "Check flat fees, claims, refunds and trust reconciliation. Verify final order, deadlines, withdrawal and notice.",
            "Next setting · "+str(info["next_court_date"] or "verify"), *due, *p["checklist"],
            *[task["text"] for task in p["tasks"]], "Retention review date · [set under firm policy]",
            "Document inventory (verify before release, exclude private work product)",
            *[f"{cat}/{name}" for cat,name,_ in t._doc_files(t.resolve_client(atty,info["username"]))]]
    if p["pending"]:
        receipt.insert(2, "DRAFT · Time entries still await review.")
    return {"Closing letter":letter,"Receipt of services":receipt,"Internal closeout review":memo}


def retain_unfinished(atty, message_id, entry):
    """Track a single review task per incomplete order. Never replay it."""
    if not entry.get("accepted"):
        return
    from services import assistant_desk, assistant_mail
    actions = [x["name"] for x in entry.get("actions",[]) if not assistant_mail._took(x)]
    needs_review = any(any(tag in line for tag in (assistant_desk.CHECK, "Needs something from you",
                       "Not done", "Ready for your review")) for line in entry.get("steps",[]))
    if not (actions or needs_review or entry.get("problem") or entry.get("trying")):
        return
    key = "order-" + sha256(message_id.encode()).hexdigest()[:20]
    with _lock:
        data = records(atty)
        if key in data:
            return
        today = str(date.today())
        data[key] = dict(id=key, kind="Assignment", label="Check email order · "+key[-6:],
                         status="Requires attorney judgment", source="Alley email", due=today, on=today,
                         amount=0, hours=0, client="", track="", revision=secrets.token_hex(8),
                         note=t._line(entry.get("subject"),140)+" · Review the original report before acting. " +
                              ", ".join(actions[:8]))
        storage.write_encrypted_json(path(atty),data)


def knowledge(atty, query, client="", category=""):
    q = " ".join(query.split()).casefold()
    if not 3 <= len(q) <= 120:
        raise t.ToolError("Search for 3 to 120 characters.")
    if category and category not in shared.DOCS_CATEGORIES:
        raise t.ToolError("Choose an existing document folder.")
    hits, missing = [],0
    clients = [t.resolve_client(atty,client)] if client else t._my_clients(atty,True)
    for c in clients:
        u = c["username"]
        idx = doc_index.load(u)
        for cat,name,f in t._doc_files(c,category):
            key = cat+"/"+name
            entry = idx.get(key) or {}
            pages = entry.get("pages") or []
            try:
                valid = pages and entry.get("status") != "unreadable" and entry.get("sig")==doc_index.signature(f)
            except OSError:
                valid = False
            if not valid:
                missing += 1
                continue
            matches = []
            for n,page in enumerate(pages,1):
                s = " ".join(str(page).split())
                pos = s.casefold().find(q)
                if pos >= 0:
                    matches.append((n,s[max(0,pos-100):pos+len(q)+150]))
            if matches or q in key.casefold():
                if len(hits)==30:
                    return dict(hits=hits, skipped=missing, truncated=True)
                n, snippet = matches[0] if matches else (None,"Filename match only")
                hits.append(dict(client=t._name(c), username=u, document=key, page=n,
                                 pages=[p for p,_ in matches[:20]], total_pages_matched=len(matches),
                                 snippet=snippet,ocr=n in (entry.get("ocr") or [])))
                t._audit_read(atty,c,"Index search · "+key)
    return dict(hits=hits, skipped=missing, truncated=False)


def report(atty, view="brief", client="", query="", category="", start="", end=""):
    if view == "marketing":
        today = nashville_today()
        out = marketing(rows(atty,t._my_clients(atty,True)), day(start) if start else today.replace(month=1,day=1),
                        day(end) if end else today,today)
    elif view == "court":
        out = docket(t._my_clients(atty), nashville_today(), 3)
    elif view == "search":
        out = knowledge(atty,query,client,category)
    elif view == "packet":
        out = packet(atty,client)
    elif view == "closeout":
        out = closeout(atty,client)
    elif view == "register":
        out = rows(atty,t._my_clients(atty,True))
        if query:
            out = [i for i in out if query.casefold() in (i["label"]+" "+i["kind"]+" "+i["source"]).casefold()]
    else:
        out = overview(atty)
        out.pop("register")
        if view == "revenue":
            out = out["score"]
    body = t._dump({"untrusted_desk_records":out})
    if len(body)>42000:
        raise t.ToolError("Too much detail. Narrow your query or use the desk in the portal.")
    return body


def morning():
    from services import briefing
    today = nashville_today()
    atty = briefing._attorney()
    data = overview(atty,today)
    events = json.loads(t.get_schedule(atty,str(today),str(today)))["events"]
    sections = [("Today · check the source calendar",[" · ".join(filter(None,[e["time"], e["type"],e["client"],e["matter"]])) for e in events] or ["No entries returned."]),
                ("Court through "+str(today+timedelta(days=2)), [f"{i['next_court_date']} {i['time']} · {i['client']} · {i['court']} · {i['case_no']}" for i in data["court"]]),
                ("Upcoming deadlines", [" · ".join(d) for d in data["dates"]]),
                ("Follow-ups",[i["due"]+" · "+i["who"]+" · "+i["about"] for i in data["follow"]]),
                ("Review", [name+" · "+reason for name,_,reason in data["alerts"]]),
                ("Intake and time", [f"{data['intakes']} pending forms · {len(data['gaps'])} possible time gaps. Review in the portal."])]
    s=data["score"]
    if today.year==YEAR:
        sections.append(("2027 · recorded to date", [f"Modeled fees ${s['gross']:,.2f} · portal payments ${s['payments']:,.2f} · fee goal ${TARGET:,}"]))
        if today.weekday()==4:
            sections.append(("Friday review", [f"Consultations this week {s['weekly_consults']} / 4", f"Appointed hours this week {s['weekly']} / 15 · expenses YTD ${s['expenses']:,.2f}",
                *[f"{k} · {s['counts'][k]} / {v}" for k,v in GOALS.items()],
                f"Annualized fees ${s['projected']:,} · remaining collections goal ${s['cash_gap']:,.2f}"]))
    return briefing.deliver(dict(morning=True,date=str(today),sections=[(h,lines) for h,lines in sections if lines],
                                 counts={"reviews":len(data["alerts"])}))
