// Court setting notices, dockets and clerk-portal screenshots: read the client's
// next court date with AI, review it, save it to the file and Google Calendar.
// Relies on attorney_security.js globals (_el, _show, _note, _stale, _busy, _postJSON)
// and _currentClient. Every value from the document becomes text
// or an input .value only.

const COURT_SETTING_EXTS = ["pdf", "docx", "png", "jpg", "jpeg", "txt"];
const COURT_SETTING_SKIP = ["Scheduling Orders", "Drafts", "Filing Packages"];
let csFile = null;
let csCategory = null;
let csUser = null;

function csEl(id) { return document.getElementById(id); }

// Shown on a document row when the file is something the reader can open.
function courtSettingReadable(name, category) {
  const ext = (String(name).split(".").pop() || "").toLowerCase();
  return COURT_SETTING_EXTS.includes(ext) && !COURT_SETTING_SKIP.includes(category);
}

function openCourtSetting(filename, folder) {
  if (!_currentClient) return;
  const username = _currentClient.username;
  csFile = filename;
  csCategory = folder;
  csUser = username;
  const panel = csEl("cs-review");
  panel.style.display = "block";
  csEl("cs-file").textContent = filename;
  _show(csEl("cs-form"));
  _show(csEl("cs-result"));
  _show(csEl("cs-status"), _note("Reading the document…"));
  _busy(csEl("cs-save"), true);
  panel.scrollIntoView({behavior: "smooth", block: "nearest"});
  const category = csCategory;
  _postJSON("/portal/attorney/court-setting/extract", {username, category, filename})
    .then(d => { if (!_stale(username) && csFile === filename) csRender(d); })
    .catch(() => { if (!_stale(username) && csFile === filename) csRender({success: false, error: "Request failed."}); });
}

function csField(id, label, input, extra) {
  input.id = id;
  return _el("div", {className: "form-group" + (extra ? " " + extra : "")}, _el("label", {htmlFor: id}, label), input);
}

function csRender(d) {
  const ex = (d.success && d.extraction && d.extraction.setting) || {};
  const cur = d.current || {};
  const found = !!ex.found;
  if (!d.success) {
    _show(csEl("cs-status"), _note((d.error || "Could not read the document.") + " You can enter the court date below.", true));
  } else if (!found) {
    _show(csEl("cs-status"), _note("No setting for this client was found in the document. " +
      "Check the notes below, or enter the court date yourself.", true));
  } else {
    const conf = ["high", "medium", "low"].includes(ex.confidence) ? ex.confidence : "low";
    _show(csEl("cs-status"),
      _el("div", {className: "cs-found" + (conf === "low" ? " sched-low" : "")},
        _el("span", {className: "sched-conf sched-conf-" + conf}, conf + " confidence"),
        ex.name_on_document ? _el("span", {}, " Matched: " + ex.name_on_document) : null,
        ex.evidence ? _el("div", {className: "sched-evidence"}, (ex.page ? "p. " + ex.page + " — " : "") + ex.evidence) : null));
  }
  const types = window._COURT_SETTING_TYPES || ["Other"];
  const pick = found ? ex : cur;
  const dateIn = _el("input", {type: "date", value: pick.date || ""});
  const timeIn = _el("input", {type: "time", value: pick.time || ""});
  const typeIn = _el("select", {}, types.map(t => _el("option", {value: t}, t)));
  typeIn.value = types.includes(pick.setting_type) ? pick.setting_type : "Other";
  const roomIn = _el("input", {type: "text", maxLength: 200, value: (found ? ex.courtroom : cur.courtroom) || ""});
  // Court and case number already on file win; the document's wording fills
  // them only when the file has none, and is shown when it differs.
  const courtIn = _el("input", {type: "text", maxLength: 200, value: cur.court || (found && ex.court) || ""});
  const caseIn = _el("input", {type: "text", maxLength: 60, value: cur.case_no || (found && ex.case_no) || ""});
  const differs = [["Court", cur.court, ex.court], ["Case no.", cur.case_no, ex.case_no]]
    .filter(([, mine, doc]) => found && mine && doc && mine.toLowerCase() !== doc.toLowerCase())
    .map(([label, , doc]) => label + " on the document: " + doc);
  const docSays = differs.length ? _note(differs.join(" · ")) : null;
  const was = cur.date && cur.date !== dateIn.value
    ? _note("Current next court date: " + cur.date + (cur.time ? " " + cur.time : "") +
            (cur.setting_type ? " (" + cur.setting_type + ")" : "")) : null;
  const later = (ex.later_settings || []).length
    ? _note("Later settings in the document: " + ex.later_settings.map(s =>
        s.date + (s.time ? " " + s.time : "") + " " + s.setting_type).join("; ")) : null;
  const notes = d.success && d.extraction && d.extraction.notes ? _note(d.extraction.notes) : null;
  _show(csEl("cs-form"),
    _el("div", {className: "form-grid"},
      csField("cs-date", "Court date", dateIn),
      csField("cs-time", "Time (optional)", timeIn),
      csField("cs-type", "Setting", typeIn),
      csField("cs-room", "Courtroom / division", roomIn),
      csField("cs-court", "Court", courtIn, "full"),
      csField("cs-case", "Case / warrant no.", caseIn)),
    was, docSays, later, notes);
  _busy(csEl("cs-save"), false);
}

function csSave() {
  if (!_currentClient || !csFile) return;
  const username = _currentClient.username;
  const filename = csFile;
  const out = csEl("cs-result");
  const val = id => (csEl(id) ? csEl(id).value.trim() : "");
  const body = {username, filename, category: csCategory, date: val("cs-date"), time: val("cs-time"),
                setting_type: val("cs-type"), courtroom: val("cs-room"), court: val("cs-court"), case_no: val("cs-case")};
  if (!body.date) return _show(out, _note("Enter the court date.", true));
  const btn = csEl("cs-save");
  _busy(btn, true);
  _show(out, _note("Saving…"));
  _postJSON("/portal/attorney/court-setting/confirm", body)
    .then(d => {
      if (_stale(username) || csFile !== filename) return;
      if (!d.success) return _show(out, _note(d.error || "Save failed.", true));
      _currentClient.next_court_date = d.next_court_date;
      _currentClient.next_court_setting = d.next_court_setting;
      _currentClient.court = d.court;
      _currentClient.case_no = d.case_no;
      if (window.renderOverviewStats) renderOverviewStats(_currentClient);
      _show(out, _note("Saved: next court date " + d.next_court_date +
                       (d.next_court_setting.time ? " at " + courtTimeLabel(d.next_court_setting.time) : "") + "."),
            (d.warnings || []).map(w => _note(w, true)));
    })
    .catch(() => _show(out, _note("Request failed — reload the page and try again.", true)))
    .finally(() => _busy(btn, false));
}

document.addEventListener("DOMContentLoaded", () => {
  const cancel = csEl("cs-cancel");
  if (!cancel) return;
  cancel.addEventListener("click", () => { csFile = null; csEl("cs-review").style.display = "none"; });
  csEl("cs-save").addEventListener("click", csSave);
});
