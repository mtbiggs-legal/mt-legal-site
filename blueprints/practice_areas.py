"""blueprints/practice_areas.py — Marketing copy for the practice-area pages.

The copy lives in content/practice_areas.toml (see the notes at the top of that
file); this module loads it once at import.
"""

import tomllib
from pathlib import Path

_CONTENT = Path(__file__).resolve().parent.parent / "content" / "practice_areas.toml"

with open(_CONTENT, "rb") as _f:
    _DATA = tomllib.load(_f)

# Display order is the order the areas appear in the file.
PRACTICE_AREAS = _DATA["practice_areas"]

# The Practice Areas menu and footer: each area's "group" puts it under one of these.
GROUPS = (("criminal", "Criminal Defense"), ("planning", "Estate & Crypto Planning"),
          ("more", "More Practice Areas"))


def menu_name(area: dict) -> str:
    """The short name used in menus and link lists."""
    return area.get("menu") or area["name"]


def practice_menu() -> list:
    """[(heading, [(slug, short name), ...]), ...] in display order."""
    return [(label, [(s, menu_name(a)) for s, a in PRACTICE_AREAS.items() if a["group"] == key])
            for key, label in GROUPS]


def other_areas(slug: str) -> list:
    """Every other area as (slug, short name), the ones in the same group first."""
    group = PRACTICE_AREAS[slug]["group"]
    rest = [(s, a) for s, a in PRACTICE_AREAS.items() if s != slug]
    rest.sort(key=lambda pair: pair[1]["group"] != group)   # stable: keeps file order
    return [(s, menu_name(a)) for s, a in rest]


# Emerging Tech hub (/emerging-tech): the practice areas it links into, and the
# expandable "what's changing" briefings underneath them.
EMERGING_TECH_AREAS  = _DATA["emerging_tech"]["areas"]
EMERGING_TECH_TOPICS = _DATA["emerging_tech"]["topics"]
