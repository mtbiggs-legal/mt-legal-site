"""services/matter_checklists.py — the must-do steps for each matter.

Three lists (criminal defense, estate planning, crypto trust), cut down from the
firm's matter playbook. A matter gets the list its case type points to until the
attorney picks another. What was done, when, and the attorney's notes are kept per
matter, encrypted, in CLIENT_FILES_DIR/<username>/.private/matter-checklists.json:
outside the client record and documents, so the client portal never sees them.

Steps are saved by key. Reword a label or its guidance freely; don't reuse a key.
"""

import re
import threading
from datetime import datetime

import shared
from services import matters, storage

MAX_NOTE = 1000
STATUSES = ("", "done", "na")               # na: the attorney says the step doesn't apply

TRACKS = {
    "criminal": ("Criminal defense", (
        ("open", "Conflict check and appointment or fee terms confirmed",
         "Check conflicts and the scope of the appointment or engagement. For appointed work, confirm the "
         "payment route, limits, approval rules and claim deadline."),
        ("deadlines", "Court, custody, bond conditions and deadlines recorded",
         "Record the court, custody status, bond conditions, charging documents, next appearance and "
         "deadlines, with backup reminders."),
        ("contact", "Private client contact made",
         "Try the same day. Put detention, release, safety, an interpreter and expiring evidence first. Record "
         "goals, timeline, witnesses and the next update. Log failed attempts and retry promptly."),
        ("preserve", "Evidence preserved, discovery requested",
         "Act at once on short retention windows (video, 911 audio). Send targeted preservation requests, pursue "
         "discovery and exculpatory material, and track what is received and what is missing."),
        ("review", "Evidence reviewed, including with the client",
         "Index by source and date. Mark key timestamps and contradictions, compare them with the charging "
         "narrative, and go over the critical evidence with the client."),
        ("investigate", "Witnesses, scene and defense leads checked",
         "Respect contact restrictions. Record helpful and harmful facts. Get any required approval for an "
         "investigator or expert before the expense."),
        ("strategy", "Elements, defenses and motions decided",
         "Match the proof to each element. Check exposure, defenses, suppression and motion deadlines. Decide "
         "what to litigate now, or note why it waits."),
        ("offers", "Offers and consequences explained, client's decision recorded",
         "Pass on every offer promptly. Cover the proof, exposure, collateral effects (immigration, firearms, "
         "license), alternatives, and diversion or dismissal terms. Record the client's own decision."),
        ("hearing", "Hearing prepared, written order checked",
         "Confirm witnesses, subpoenas, exhibits and client attendance ahead of time. Compare the written order "
         "with the ruling, and explain conditions and the next date right away."),
        ("close", "Appeal deadline calendared, closing letter sent",
         "Calendar review and appeal deadlines and advise the client. Confirm any continuing duties, withdrawal "
         "or successor counsel. Reconcile time and claims, then send the closing letter."),
    )),
    "estate": ("Estate planning", (
        ("engage", "Conflict check and signed engagement",
         "Check conflicts, identity, domicile and who is paying. Put the client, fee, revision limit, exclusions "
         "and deliverables in writing."),
        ("interview", "Private interview: capacity and free choice",
         "Meet the client alone. Assess understanding and voluntariness. Map spouse, children, dependents, earlier "
         "instruments and obligations. Note the reasons for any unusual gift. Pause on any capacity or pressure "
         "concern."),
        ("assets", "Assets, titles and beneficiary designations listed",
         "List title, joint ownership, insurance, retirement and POD/TOD designations. Flag what passes outside "
         "the will and who will make any changes."),
        ("plan", "Plan approved: executor, backups, guardians",
         "Confirm the executor and alternate, guardians if needed, specific gifts, residue and backup "
         "beneficiaries. Walk through a beneficiary dying first. Save the approved instructions."),
        ("draft", "Draft checked against instructions",
         "Compare every name and gift with the instructions. Check revocation, survivorship, powers, residue and "
         "totals. Test for failed gifts and gaps."),
        ("approve", "Final version approved by the client",
         "Explain who receives what and what passes separately. Log revisions, confirm approval and lock the "
         "final version."),
        ("sign", "Signed before two disinterested witnesses, affidavit notarized",
         "Recheck capacity and free choice. The testator identifies the will and signs before both witnesses "
         "together; each witness signs in front of the testator and the other. Complete the witness affidavit "
         "with a notary. Inspect every signature before anyone leaves. "
         "See Tenn. Code Ann. §§ 32-1-104 and 32-2-110."),
        ("close", "Original delivered, closing letter sent",
         "Record who has the original and how to store it. Give a copy, any beneficiary changes still to make, "
         "and when to review: marriage, birth, a move or a death."),
    )),
    "crypto_trust": ("Crypto trust", (
        ("engage", "Conflict check, scope, and \"we never hold keys\" explained",
         "Check conflicts, capacity, family needs, ownership and existing plans. Define the covered assets, "
         "documents and who handles funding. Explain that the firm will never hold keys or move funds."),
        ("holdings", "Holdings mapped, with no keys or passwords in the file",
         "Use aliases. For each exchange, wallet or protocol record the owner, network, custody, restrictions, "
         "debt, where tax records are and proof of ownership. Never record keys, recovery words, passwords or "
         "backup codes, here or anywhere in the file."),
        ("succession", "Trustee, backups and incapacity plan chosen",
         "Choose the trustee and backups, how incapacity is shown, technical help and oversight. Work through "
         "death, incapacity and a missing signer."),
        ("providers", "Each exchange or wallet provider's rules checked",
         "Review title options, terms, fiduciary forms and online directions that could override the plan. Being "
         "able to see an account is not the same as owning it."),
        ("draft", "Trust and pour-over will drafted",
         "Cover trust property, beneficiaries, trustee duties and powers, succession, distributions, valuation, "
         "custody, delegation, retention and liquidation. Coordinate the pour-over will and existing powers of "
         "attorney."),
        ("funding_list", "Funding list made",
         "For each alias: current owner, target owner, transfer method, approvals, proof needed, who does it and "
         "by when. Refer tax and collateral questions out before anything moves."),
        ("sign", "Reviewed and signed",
         "Get informed approval. Confirm trust creation requirements and any asset-specific formalities. Sign the "
         "pour-over will with the full will-signing procedure: two disinterested witnesses together, and the "
         "affidavit notarized. Record who holds the originals."),
        ("funding", "Funding verified with proof",
         "The client or an authorized custodian makes the transfers. Inspect a redacted confirmation or "
         "assignment. Mark each asset verified, excluded or pending. A balance screenshot alone does not show "
         "the trust owns it."),
        ("rehearsal", "Successor walkthrough done",
         "With permission, have the successor explain how to prove authority, find the instructions and contact "
         "providers. Use a made-up wallet and a lost-device scenario, never live transfers or credentials."),
        ("close", "30-day follow-up and closing letter",
         "Reconcile the funding list, chase missing proof and write down unresolved risks with owners and dates. "
         "Confirm closure or remaining duties in writing. Offer annual and custody-change reviews."),
    )),
}
_KEYS = {track: {s[0] for s in steps} for track, (_, steps) in TRACKS.items()}
_lock = threading.Lock()


class ChecklistError(ValueError):
    pass


def track_for(case_type: str) -> str:
    """The list a case type points to, or "" when none fits ("Real Estate" isn't an estate plan)."""
    t = str(case_type or "").lower()
    plan = re.search(r"\b(estate plan\w*|wills?|trusts?)\b", t)
    if plan and re.search(r"\b(crypto\w*|defi|digital assets?|bitcoin)\b", t):
        return "crypto_trust"
    if plan:
        return "estate"
    return "criminal" if "criminal" in t else ""


def _path(username: str):
    return shared.CLIENT_FILES_DIR / username / ".private" / "matter-checklists.json"


def _load(username: str) -> dict:
    path = _path(username)
    data = storage.read_encrypted_json(path, None)
    if isinstance(data, dict):
        return data
    if path.exists():                        # never show it as blank, or save over it
        raise ChecklistError("This client's saved checklist couldn't be read, so nothing was changed.")
    return {}


def _matter(username: str, matter_id: str = "") -> dict:
    """The matter asked for, or the client's current one."""
    for m in matters.list_for(username):
        if m["id"] == matter_id or (not matter_id and m["current"]):
            return m
    raise ChecklistError("Matter not found.")


def _view(matter: dict, state: dict) -> dict:
    suggested = track_for(matter.get("case_type"))
    chosen = state.get("track") if state.get("track") in TRACKS else ""
    track = chosen or suggested
    saved = (state.get("items") or {}).get(track) or {}
    items = [{"key": key, "label": label, "guide": guide,
              **{k: (saved.get(key) or {}).get(k, "") for k in ("status", "at", "by", "note")}}
             for key, label, guide in (TRACKS[track][1] if track else ())]
    return {"matter": matter["id"], "title": matter.get("title") or "Matter", "matter_status": matter["status"],
            "track": track, "tracks": [{"key": k, "label": v[0]} for k, v in TRACKS.items()], "items": items}


def view(username: str) -> dict:
    """The current matter's checklist."""
    m = _matter(username)
    return _view(m, _load(username).get(m["id"]) or {})


def preview(username: str, matter_id: str, track: str) -> dict:
    """The matter's checklist as it would look on another list."""
    return _view(_matter(username, matter_id), {**(_load(username).get(matter_id) or {}), "track": track})


def summary(client: dict) -> dict:
    """The current matter's checklist for a client record already loaded, writing nothing
    (for looking across every client)."""
    mid = client.get("current_matter") or ""
    state = _load(client["username"]).get(mid) or {}
    return _view({"id": mid, "title": client.get("matter_title") or client.get("case_type"),
                  "status": "", "case_type": client.get("case_type")}, state)


def _change(username: str, matter_id: str, change) -> dict:
    if not matter_id:
        raise ChecklistError("Matter not found.")
    m = _matter(username, matter_id)
    with _lock:
        data = _load(username)
        state = data.setdefault(m["id"], {})
        change(state, _view(m, state)["track"])
        path = _path(username)
        path.parent.mkdir(parents=True, exist_ok=True)
        storage.write_encrypted_json(path, data)
    return _view(m, state)


def choose(username: str, matter_id: str, track: str) -> dict:
    """Use this list for the matter. Work already recorded on another list is kept."""
    if track not in TRACKS:
        raise ChecklistError("Choose one of the checklists.")
    return _change(username, matter_id, lambda state, _: state.update(track=track))


def set_step(username: str, matter_id: str, track: str, key: str, by: str, status: str = None,
             note: str = None) -> dict:
    """Record a step's status, its note, or both. `track` is the list the page was showing."""
    return set_steps(username, matter_id, track, [key], by, status, note)


def set_steps(username: str, matter_id: str, track: str, keys: list, by: str, status: str = None,
              note: str = None) -> dict:
    """set_step for several steps at once: all of them are saved, or none."""
    if not keys or any(key not in _KEYS.get(track, ()) for key in keys):
        raise ChecklistError("Unknown checklist step.")
    if status is not None and status not in STATUSES:
        raise ChecklistError("Unknown status.")
    if note is not None:
        note = str(note).strip()
        if len(note) > MAX_NOTE:
            raise ChecklistError(f"Keep a note under {MAX_NOTE:,} characters.")

    def change(state, showing):
        if track != showing:
            raise ChecklistError("This matter's checklist was changed. Reopen the client to see it.")
        state["track"] = track               # work has started: a new case type no longer swaps the list
        for key in keys:
            item = state.setdefault("items", {}).setdefault(track, {}).setdefault(key, {})
            if status is not None:
                item.update(status=status, by=by if status else "",
                            at=datetime.now().strftime("%Y-%m-%dT%H:%M:%S") if status else "")
            if note is not None:
                item["note"] = note
    return _change(username, matter_id, change)
