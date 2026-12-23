"""services/inbox.py — the portal's Inbox tab: conversations with clients.

Three sources, newest first within urgent and not urgent:
- portal messages the attorney hasn't answered (the assistant's automatic reply
  doesn't count as an answer),
- email from a current client's address,
- Google Voice texts, voicemails and missed calls from a current client's number.

Everything else in the mailbox stays in the mailbox; what matters of it is in
the daily summary (services/briefing.py). An item leaves the Inbox when it's
answered in the portal, ticked done, or cleared from the Gmail Inbox.
"""

from datetime import datetime

from services import email_review, storage
from services.accounts import can_access_client

PORTAL = "portal:"
KINDS = {"portal": "Portal message", "email": "Email", "text": "Text",
         "voicemail": "Voicemail", "missed_call": "Missed call"}


def _clients(attorney: str) -> list:
    return [c for c in storage.all_clients() if can_access_client(attorney, c) and not c.get("archived")]


def _name(c: dict) -> str:
    return c.get("client_name") or c.get("username", "")


def unanswered(client: dict) -> dict | None:
    """The client's latest portal message, if the attorney hasn't replied since."""
    msgs = [m for m in client.get("messages") or [] if isinstance(m, dict)]
    waiting = []
    for i in range(len(msgs) - 1, -1, -1):
        if msgs[i].get("from") == "attorney":
            break
        if msgs[i].get("from") == "client":
            waiting.append(i)
    if not waiting:
        return None
    last = msgs[waiting[0]]
    return {"text": str(last.get("text") or ""), "date": str(last.get("date") or ""), "count": len(waiting),
            "upto": waiting[0] + 1,
            "handled": int(client.get("messages_handled") or 0) > waiting[0]}


def _portal_time(value: str) -> str:
    try:
        return datetime.strptime(value[:16], "%Y-%m-%d %H:%M").isoformat()
    except ValueError:
        return ""


def _mail_time(r: dict) -> str:
    ms = int(r.get("received_ms") or 0)
    return datetime.fromtimestamp(ms / 1000).isoformat(timespec="seconds") if ms else ""


def items(attorney: str) -> list:
    """Every client conversation item, done ones included (marked handled)."""
    clients = _clients(attorney)
    out = []
    for c in clients:
        w = unanswered(c)
        if w:
            out.append({"id": f"{PORTAL}{w['upto']}:{c['username']}", "kind": "portal", "client": _name(c),
                        "username": c["username"], "when": _portal_time(w["date"]), "subject": "",
                        "text": w["text"][:600], "count": w["count"], "urgent": False,
                        "handled": w["handled"]})
    index = email_review.client_index(clients)
    for r in email_review.list_reviews():
        found = email_review.match_clients(r, index)
        if not found:
            continue
        voice = email_review.voice_info(r)
        out.append({"id": r["id"], "kind": voice["kind"] if voice else "email",
                    "client": " or ".join(_name(c) for c in found[:3]), "username": found[0]["username"],
                    "when": _mail_time(r), "subject": "" if voice else r.get("subject", ""),
                    "text": r.get("summary", ""), "count": 1, "urgent": bool(r.get("urgent")),
                    "urgency_reason": r.get("urgency_reason", ""), "deadlines": r.get("deadlines") or [],
                    "attachments": r.get("attachments") or [],
                    "unverified": not r.get("sender_verified", r.get("matched_client", False)),
                    "handled": bool(r.get("handled")), "gmail_url": r.get("gmail_url", "")})
    for i in out:
        i["kind_label"] = KINDS[i["kind"]]
    out.sort(key=lambda i: i["when"], reverse=True)
    out.sort(key=lambda i: not (i["urgent"] and not i["handled"]))
    return out


def set_handled(attorney: str, item_id: str, handled: bool) -> bool:
    if not item_id.startswith(PORTAL):
        return email_review.set_handled(item_id, handled)
    # The id says how many messages were on screen, so one that arrived since stays open.
    upto, _, username = item_id[len(PORTAL):].partition(":")
    if not upto.isdecimal() or username not in {c["username"] for c in _clients(attorney)}:
        return False

    def mark(c):
        c["messages_handled"] = min(int(upto), len(c.get("messages") or [])) if handled else 0
    return bool(storage.update_client_atomic(username, mark))


def other_mail(attorney: str, since_iso: str) -> dict:
    """For the daily summary: mail reviewed since then that isn't from a client,
    is still in the Gmail Inbox, and isn't marketing."""
    index = email_review.client_index(_clients(attorney))
    out = {"urgent": [], "voice": [], "court": [], "new_client": [], "rest": 0}
    for r in email_review.list_reviews():
        if (r.get("reviewed_at", "") <= since_iso or r.get("handled")
                or email_review.match_clients(r, index)):
            continue
        if r.get("urgent"):
            out["urgent"].append(r)
        elif r.get("category") == "spam":
            continue
        elif email_review.voice_info(r):
            out["voice"].append(r)
        elif r.get("category") in ("court", "new_client"):
            out[r["category"]].append(r)
        else:
            out["rest"] += 1
    return out
