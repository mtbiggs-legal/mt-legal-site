// Google Drive document storage (Insights tab): status and "Sync now".
// Uses _el, _show, _note, _busy and _postJSON from attorney_security.js.

function driveRender(s) {
  const wrap = document.getElementById("drive-status");
  if (!wrap) return;
  if (!s.enabled) {
    _show(wrap, _note("Off. Documents are stored only in the portal. (Settings: DRIVE_STORAGE, DRIVE_SHARED_DRIVE_ID.)"));
    document.getElementById("drive-sync-now").style.display = "none";
    return;
  }
  const when = t => t ? t.replace("T", " ").slice(0, 16) : "not yet";
  _show(wrap,
    s.error ? _note(s.error, true) : _note("Connected."),
    _el("p", {className: "sec-note"},
      s.files + " documents in Drive · " + s.queued + " waiting to upload · last checked " + when(s.last_pull)),
    s.unknown ? _note(s.unknown + " file(s) in Drive are outside a client's category folders and were not imported.") : null);
}

function driveLoad() {
  fetch("/portal/attorney/drive/status").then(r => r.json()).then(driveRender).catch(() => {});
}

document.addEventListener("DOMContentLoaded", () => {
  const btn = document.getElementById("drive-sync-now");
  if (!btn) return;
  driveLoad();
  btn.addEventListener("click", () => {
    _busy(btn, true);
    _postJSON("/portal/attorney/drive/sync", {})
      .then(() => setTimeout(driveLoad, 4000))
      .finally(() => setTimeout(() => _busy(btn, false), 4000));
  });
});
