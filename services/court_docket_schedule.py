"""Structured lookups for the uploaded Davidson County General Sessions docket.

Source: General Sessions Court Docket Schedule, effective January 5, 2026,
revised November 20, 2025. Weekly rotations run through January 24, 2028.
The eight listed judge positions repeat every eight weeks, starting in column
five on January 5, 2026. This describes the rotation, not a case-specific setting.
"""

from datetime import date, timedelta

START = date(2026, 1, 5)
END = date(2028, 1, 24)
SOURCE = "General Sessions Court Docket Schedule, effective January 5, 2026 (revised November 20, 2025)"

# Values follow the eight printed rotation columns, left to right.
ROTATIONS = {
    "5D": ["J. Bell", "Holt", "Jones", "Coleman", "Robinson", "R. Bell", "Non-DV", "Blackburn"],
    "1A": ["Blackburn", "J. Bell", "Holt", "Jones", "Coleman", "Robinson", "R. Bell", "Non-DV"],
    "3A": ["Non-DV", "Blackburn", "J. Bell", "Holt", "Jones", "Coleman", "Robinson", "R. Bell"],
    "1B": ["R. Bell", "Non-DV", "Blackburn", "J. Bell", "Holt", "Jones", "Coleman", "Robinson"],
    "3C": ["Robinson", "R. Bell", "Non-DV", "Blackburn", "J. Bell", "Holt", "Jones", "Coleman"],
    "5C": ["Coleman", "Robinson", "R. Bell", "Non-DV", "Blackburn", "J. Bell", "Holt", "Jones"],
    "Administrative Week": ["Jones", "Coleman", "Robinson", "R. Bell", "Non-DV", "Blackburn", "J. Bell", "Holt"],
    "MTMHI": ["Holt", "Jones", "Coleman", "Robinson", "R. Bell", "Non-DV", "Blackburn", "J. Bell"],
}

DOCKETS = {
    "5D": "Criminal bond. Trial dockets at 9:00 a.m. Monday through Thursday. Citation settlement at 10:00 a.m. Monday through Thursday. Booking cases have 8:30 a.m. and 10:30 a.m. settlement dockets Friday. State Trooper dockets at 8:45 a.m. and 9:45 a.m. Friday. General Sessions final forfeiture docket.",
    "1A": "Civil docket, including pro se matters.",
    "3A": "Criminal felony jail. Jail docket at 9:15 a.m. and felony jail review at 9:55 a.m.",
    "1B": "Traffic and civil. Metro Traffic at 8:30 a.m. Forfeiture appeals at 9:00 a.m. Wednesday. Civil docket at 10:00 a.m.",
    "3C": "Criminal misdemeanor jail. Misdemeanor jail docket at 9:15 a.m. and review at 9:45 a.m. Metro Animal Control docket Wednesday at 1:00 p.m., in 3C or TBD.",
    "5C": "Criminal bond. Trial dockets at 9:00 a.m. Monday through Thursday. Probation/return at 11:45 a.m. Settlement dockets at 8:30 a.m. and 10:30 a.m. Friday.",
    "Administrative Week": "Administrative week assignment.",
    "MTMHI": "10:00 a.m., 4th Floor Library.",
}

QUARTERLY_ROTATIONS = {
    "4B": {1: "Floyd", 4: "Walker", 7: "Hayes", 10: "Escobar"},
    "4C": {1: "Escobar", 4: "Floyd", 7: "Walker", 10: "Hayes"},
    "4D": {1: "Hayes", 4: "Escobar", 7: "Floyd", 10: "Walker"},
    "Non-DV Rotation": {1: "Walker", 4: "Hayes", 7: "Escobar", 10: "Floyd"},
}

SPECIAL_DOCKETS = [
    "Courtroom 3B: Veterans Court — Blackburn, Monday at 1:00 p.m. (11 a.m. staffing).",
    "Courtroom 3B: Athena's Court — Escobar, Tuesday at 2:00 p.m.",
    "Courtroom 3B: Mental Health Court — Blackburn, Tuesday at 1:00 p.m. (11 a.m. staffing), Thursday at 2:00 p.m., Friday at 8:00 a.m.",
    "Courtroom 3B: Environmental Court, Tuesday at 9:00 a.m. (Metro Citations) and 10:30 a.m. (Codes Warrants).",
    "Wednesday at 1:00 p.m.: Metro Court Animal Docket, 3C or TBD.",
    "DUI Court — Robinson, Wednesday staffing at 8:00 a.m. and docket at 8:30 a.m.",
    "Recovery — Robinson, Wednesday staffing at 1:00 p.m. and docket at 2:00 p.m.",
    "Competency Docket — Blackburn, Thursday at 1:00 p.m., 3rd Floor MP Room and 3B if needed.",
    "Shelter Court, every other Friday at 1:00 p.m. at Strobel House.",
    "Music City Community Court — Judge Rachel L. Bell, Monday through Saturday.",
    "L.E.G.A.C.Y. HRDC/P staffing, Monday through Friday, 1A/1B, 8:30 a.m.–12:30 p.m.",
    "R.E.S.T.O.R.E., Tuesday/Thursday in 3A, 3C, 5C, 5D and Saturday at 10:00 a.m. at McGruder Center.",
    "C.A.R.E., 1st and 3rd Thursday staffing at 2:00 p.m. and docket at 2:30 p.m. at McGruder Center.",
]


def _week_of(day: date) -> date:
    return day - timedelta(days=day.weekday())


def _same_judge(left: str, right: str) -> bool:
    def compact(value):
        value = " ".join(str(value or "").lower().replace(".", "").split())
        return value[6:] if value.startswith("judge ") else value
    a, b = compact(left), compact(right)
    if not a or not b:
        return True
    aliases = {"j bell": "j bell", "r bell": "r bell", "rachel bell": "r bell",
               "john bell": "j bell"}
    return aliases.get(a, a) == aliases.get(b, b)


def lookup(day: date, courtroom: str = "", judge: str = "") -> dict:
    week = _week_of(day)
    if week < START or week > END:
        raise ValueError(f"The uploaded schedule covers {START.isoformat()} through {END.isoformat()} only.")
    column = ((week - START).days // 7 + 4) % 8
    wanted_room = (courtroom or "").strip().upper()
    wanted_judge = (judge or "").strip()

    if wanted_room:
        aliases = {"ADMIN": "Administrative Week", "ADMINISTRATIVE": "Administrative Week",
                   "NON-DV": "Non-DV Rotation"}
        wanted_room = aliases.get(wanted_room, wanted_room)
        if wanted_room not in ROTATIONS and wanted_room not in QUARTERLY_ROTATIONS:
            raise ValueError("Choose a courtroom from 5D, 1A, 3A, 1B, 3C, 5C, MTMHI, 4B, 4C, or 4D.")

    assignments = []
    for room, judges in ROTATIONS.items():
        assigned = judges[column]
        if wanted_room and room.lower() != wanted_room.lower():
            continue
        if wanted_judge and not _same_judge(assigned, wanted_judge):
            continue
        assignments.append({"courtroom": room, "judge": assigned,
                            "docket": DOCKETS.get(room, "")})

    quarter = ((day.month - 1) // 3) * 3 + 1
    for room, by_month in QUARTERLY_ROTATIONS.items():
        assigned = by_month[quarter]
        if wanted_room and room.lower() != wanted_room.lower():
            continue
        if wanted_judge and not _same_judge(assigned, wanted_judge):
            continue
        assignments.append({"courtroom": room, "judge": assigned,
                            "docket": "Domestic-violence or non-DV rotation. Quarter begins "
                                      + date(day.year, quarter, 1).isoformat() + "."})

    return {"source": SOURCE, "requested_date": day.isoformat(), "week_of": week.isoformat(),
            "valid_through": END.isoformat(), "assignments": assignments,
            "special_dockets": SPECIAL_DOCKETS if not wanted_judge and not wanted_room else []}
