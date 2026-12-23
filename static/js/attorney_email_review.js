// Attorney portal — Inbox tab: conversations with clients.
// Relies on _el, _note, _show, _postJSON from attorney_security.js, which loads first.
// XSS rule: message fields are untrusted; they only ever become text nodes.

let _erItems = [];

function showEmailReview(btn) {
  document.querySelectorAll(".client-list-item").forEach(b => b.classList.remove("active"));
  document.querySelectorAll("#portal-main .portal-panel").forEach(p => p.classList.remove("active"));
  document.querySelectorAll(".portal-tab-btn").forEach(b => b.classList.remove("active"));
  document.getElementById("atty-tabs").style.display = "none";
  document.getElementById("tab-email-review").classList.add("active");
  if (btn) btn.classList.add("active");
  _currentClient = null;
  erLoadStatus();
  erLoadList();
  // Then drop anything cleared from the Gmail inbox since the last check.
  _postJSON("/email-review/sync", {}).then(res => { if (res.changed) erLoadList(); }).catch(() => {});
}

function _erWhen(iso) {
  if (!iso) return "never";
  const d = new Date(iso);
  return isNaN(d) ? iso : d.toLocaleString([], {dateStyle: "medium", timeStyle: "short"});
}

function erLoadStatus() {
  const out = document.getElementById("er-status");
  const connect = document.getElementById("er-connect");
  fetch("/email-review/status").then(r => r.json()).then(s => {
    connect.style.display = s.connected ? "none" : "";
    if (!s.connected) {
      const why = {
        no_credentials_file: "credentials.json is missing (see docs/EMAIL_REVIEW_SETUP.md).",
        libraries_missing: "Google libraries are not installed.",
      }[s.reason] || "Click Connect Gmail and sign in to the firm mailbox.";
      return _show(out, _el("span", {}, "Gmail not connected. " + why));
    }
    _show(out, _el("span", {},
      _el("strong", {}, s.account || "Gmail connected"), " · last check ", _erWhen(s.last_check),
      " · ", s.auto ? "checks hourly" : "automatic checks off"));
  }).catch(() => _show(out, _note("Could not read the Gmail status.", true)));
}

function erLoadList() {
  fetch("/email-review/list").then(r => r.json()).then(data => {
    _erItems = data.items || [];
    erRender();
    erUpdateBadge();
  }).catch(() => _show(document.getElementById("er-list"), _note("Could not load the inbox.", true)));
}

function erUpdateBadge() {
  const badge = document.getElementById("inbox-badge");
  if (!badge) return;
  const n = _erItems.filter(r => !r.handled).length;
  badge.textContent = n;
  badge.style.display = n ? "" : "none";
}

function _erCard(r) {
  const deadlines = (r.deadlines || []).map(d =>
    _el("li", {}, _el("strong", {}, d.date || "Date unclear"), " — ", d.description || ""));
  const done = _el("input", {type: "checkbox", checked: !!r.handled,
                             onchange: e => erSetHandled(r.id, e.target.checked, e.target)});
  const open = r.kind === "portal"
    ? _el("button", {type: "button", className: "btn btn-secondary",
                     onclick: () => selectClientAndTab(r.username, "messages")}, "Open and reply")
    : _el("a", {href: r.gmail_url, target: "_blank", rel: "noopener"}, "Open in Gmail →");
  return _el("div", {className: "er-item" + (r.urgent && !r.handled ? " er-urgent" : "") + (r.handled ? " er-handled" : "")},
    _el("div", {className: "er-item-head"},
      _el("span", {className: "er-cat"}, r.kind_label),
      r.urgent ? _el("span", {className: "conflict-badge"}, "Urgent") : null,
      r.unverified ? _el("span", {className: "er-tag er-tag-warn", title: "This matches a client, but Gmail could not authenticate the sending domain. It may be forged."}, "Sender not authenticated") : null,
      _el("span", {className: "er-from"}, r.client),
      r.count > 1 ? _el("span", {}, `${r.count} messages waiting`) : null,
      _el("span", {className: "er-date"}, r.when ? _erWhen(r.when) : "")),
    r.subject ? _el("div", {className: "er-subject"}, r.subject) : null,
    _el("p", {className: "er-summary"}, r.text || ""),
    r.urgent && r.urgency_reason ? _el("p", {className: "er-reason"}, "Why urgent: " + r.urgency_reason) : null,
    deadlines.length ? _el("ul", {className: "er-deadlines"}, deadlines) : null,
    r.attachments && r.attachments.length ? _el("p", {className: "er-attach"}, "Attachments: " + r.attachments.join(", ")) : null,
    _el("div", {className: "er-item-foot"}, open,
      _el("label", {className: "er-check"}, done, " Done")));
}

function erRender() {
  const list = document.getElementById("er-list");
  const kind = document.getElementById("er-kind").value;
  const showDone = document.getElementById("er-show-handled").checked;
  const phone = ["text", "voicemail", "missed_call"];
  const rows = _erItems.filter(r => (showDone || !r.handled)
    && (!kind || (kind === "phone" ? phone.includes(r.kind) : r.kind === kind)));
  if (!rows.length) return _show(list, _note(kind ? "Nothing here." : "No clients are waiting on you."));
  _show(list, rows.map(_erCard));
}

function erSetHandled(id, handled, box) {
  box.disabled = true;
  _postJSON("/email-review/handled", {id, handled}).then(res => {
    box.disabled = false;
    if (res.error) { box.checked = !handled; return alert(res.error); }
    const r = _erItems.find(x => x.id === id);
    if (r) r.handled = handled;
    erRender();
    erUpdateBadge();
  }).catch(() => { box.disabled = false; box.checked = !handled; });
}

function erRun() {
  const btn = document.getElementById("er-run");
  const msg = document.getElementById("er-message");
  btn.disabled = true;
  _show(msg, _note("Checking the inbox… this can take a minute."));
  _postJSON("/email-review/run", {}).then(res => {
    btn.disabled = false;
    if (res.error) return _show(msg, _note(res.error, true));
    let text = `Checked ${res.reviewed} new email(s). Anything from a client is below.`;
    if (res.failed) text += ` ${res.failed} will be retried next check.`;
    if (res.remaining) text += ` ${res.remaining} more waiting; click Check now again.`;
    _show(msg, _note(text));
    erLoadStatus();
    erLoadList();
  }).catch(() => { btn.disabled = false; _show(msg, _note("The check failed.", true)); });
}

document.addEventListener("DOMContentLoaded", () => {
  if (!document.getElementById("tab-email-review")) return;
  document.getElementById("er-run").addEventListener("click", erRun);
  ["er-kind", "er-show-handled"].forEach(id =>
    document.getElementById(id).addEventListener("change", erRender));
  erLoadList();   // fills the sidebar badge
});
