"""services/caseload.py — counting and sorting the attorney's cases.

Charges are typed by hand ("Aggravated Assault", "Agg. Assault", "aggravated
assault; vandalism under $1,000"), so a plain word search miscounts. Here each
charge is compared on its own, with common abbreviations spelled out. A case
counts only when the words asked for appear together in one charge; anything
less certain is returned separately for the attorney to check, never counted
or dropped silently.

One case is one open matter (services/matters.py), so a client with two open
matters is two cases.
"""

import re
from collections import Counter

BLANK = "(not entered)"

# Whole words only. Spell out what a Tennessee criminal docket or a hurried note shortens.
ABBREVIATIONS = {
    "agg": "aggravated", "aggr": "aggravated", "aggrav": "aggravated",
    "asslt": "assault", "aslt": "assault", "att": "attempted", "attempt": "attempted",
    "burg": "burglary", "dom": "domestic", "dv": "domestic violence", "dwi": "dui",
    "misd": "misdemeanor", "fel": "felony", "poss": "possession", "robb": "robbery",
    "sch": "schedule", "sched": "schedule", "viol": "violation", "vop": "violation of probation",
    "w": "with",
}
PHRASES = (("driving under the influence", "dui"),)


def words(text) -> list:
    """The text as comparable words: lower case, abbreviations and plurals evened out."""
    out = []
    for w in re.findall(r"[a-z]+|\d[\d,]*[a-z]*", str(text or "").lower()):
        w = ABBREVIATIONS.get(w, w.replace(",", ""))
        if len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
            w = w[:-1]
        out += w.split()
    joined = " ".join(out)
    for phrase, short in PHRASES:
        joined = re.sub(rf"\b{phrase}\b", short, joined)
    return joined.split()


def charges(text) -> list:
    """One entry per charge, as written. A comma inside an amount ($1,000) doesn't split."""
    return [p.strip() for p in re.split(r"[;\n]|,(?!\d{3}\b)", str(text or "")) if p.strip(" .")]


def _together(want: list, have: list) -> bool:
    n = len(want)
    return any(have[i:i + n] == want for i in range(len(have) - n + 1))


def _county(text) -> list:
    return [w for w in words(text) if w != "county"]


def _is_criminal(case: dict) -> bool:
    return "criminal" in case["case_type"].lower()


def cases_for(client: dict, include_closed: bool = False, *, identify_current=False) -> list:
    """A client's cases: the current matter from the record, others from the matters table."""
    from services import matters
    rows = {m["id"]: m for m in matters.saved(client["username"])}
    current = rows.pop(client.get("current_matter"), None)
    found = [(client, client.get("charges", ""), client.get("charge_level", ""), client.get("legal_issue", ""),
              bool(client.get("archived")) or bool(current and current["status"] == "closed"))]
    found += [(m, m.get("charges"), m.get("charge_level"), m.get("legal_issue") or m.get("title", ""),
               bool(client.get("archived")) or m["status"] == "closed") for m in rows.values()]
    return [{**({"current": src is client} if identify_current else {}),
             "client": client.get("client_name") or client["username"], "username": client["username"],
             "case_no": src.get("case_no") or "", "case_type": src.get("case_type") or "",
             "charges": str(ch or ""), "charge_level": str(level or ""), "issue": str(issue or ""),
             "county": src.get("county") or "", "court": src.get("court") or "",
             "next_court_date": src.get("next_court_date") or "", "closed": closed}
            for src, ch, level, issue, closed in found if include_closed or not closed]


def _charge_match(case: dict, want: list) -> tuple:
    """("yes" | "check" | "missing" | "no", why)"""
    if case["charges"].strip():
        if any(_together(want, words(c)) for c in charges(case["charges"])):
            return "yes", ""
        if set(want) <= set(words(case["charges"])):
            return "check", "The words are in the charges, but not together in one charge."
        return "no", ""
    if set(want) <= set(words(case["issue"])):
        return "check", "No charge is entered; the legal issue mentions it."
    if _is_criminal(case):
        return "missing", "No charge is entered."
    return "no", ""


def _field_match(case: dict, field: str, want: list) -> str:
    have = _county(case[field]) if field == "county" else words(case[field])
    if not have:
        # A civil case has no charge level to be missing.
        return "no" if field == "charge_level" and not _is_criminal(case) else "missing"
    return "yes" if (have == want if field == "county" else set(want) <= set(have)) else "no"


def _tally(values) -> dict:
    return dict(Counter(v or BLANK for v in values).most_common())


def breakdown(cases: list) -> dict:
    label, per_charge = {}, Counter()
    for c in cases:
        for ch in {" ".join(words(x)): x for x in charges(c["charges"])}.items():
            label.setdefault(*ch)
            per_charge[ch[0]] += 1
    county = {}
    for c in cases:
        county.setdefault(" ".join(_county(c["county"])), re.sub(r"\s+county$", "", c["county"].strip(), flags=re.I))
    return {
        "practice_area": _tally(re.split(r"\s+[—–-]\s+", c["case_type"])[0].strip() for c in cases),
        "case_type": _tally(c["case_type"].strip() for c in cases),
        "county": _tally(county[" ".join(_county(c["county"]))] for c in cases),
        "court": _tally(c["court"].strip() for c in cases),
        "charge_level": _tally(c["charge_level"].strip().lower() for c in cases if _is_criminal(c)),
        "charge": {label[k]: n for k, n in per_charge.most_common()},
    }


def report(clients: list, charge: str = "", case_type: str = "", county: str = "", court: str = "",
           charge_level: str = "", include_closed: bool = False) -> dict:
    """Count the cases that match every filter given, and break them down."""
    want_charge = words(charge)
    fields = {"case_type": words(case_type), "county": _county(county), "court": words(court),
              "charge_level": words(charge_level)}
    for given, want in ((charge, want_charge), (case_type, fields["case_type"]), (county, fields["county"]),
                        (court, fields["court"]), (charge_level, fields["charge_level"])):
        if str(given or "").strip() and not want:
            raise ValueError(f"{given!r} has no words to look for.")
    counted, check, missing, other = [], [], [], Counter()
    for client in clients:
        for case in cases_for(client, include_closed):
            state = {f: _field_match(case, f, want) for f, want in fields.items() if want}
            why = ""
            if want_charge:
                state["charge"], why = _charge_match(case, want_charge)
                if state["charge"] == "no":
                    other.update(charges(case["charges"]))
            row = {k: v for k, v in case.items() if k != "issue" and v != ""}
            if "no" in state.values():
                continue
            blank = [f for f, s in state.items() if s == "missing"]
            if blank:
                missing.append({**row, "missing": blank})
            elif "check" in state.values():
                check.append({**row, "legal_issue": case["issue"], "why": why})
            else:
                counted.append((row, case))
    for rows in (check, missing):
        rows.sort(key=lambda r: r["client"].lower())
    counted.sort(key=lambda r: r[0]["client"].lower())
    out = {"cases_counted": len(counted), "clients_counted": len({c["username"] for _, c in counted}),
           "scope": "open and closed cases" if include_closed else "open cases only; closed and archived left out",
           "breakdown": breakdown([c for _, c in counted]),
           "cases": [r for r, _ in counted[:150]], "check_these": check[:50], "missing_info": missing[:50]}
    if want_charge:
        out["other_charges"] = dict(other.most_common(60))
    return out
