// Backups card (Insights tab): when one was last downloaded.
// Uses _show, _note and _el from attorney_security.js.

function backupLoad() {
  fetch("/portal/attorney/backup/status").then(r => r.json()).then(d => {
    const wrap = document.getElementById("backup-status");
    document.getElementById("backup-download").disabled = !d.configured;
    _show(wrap, d.configured
      ? _el("p", {className: "sec-note", textContent: d.last_download
          ? "Last downloaded " + d.last_download.replace("T", " ").slice(0, 16)
            + " (" + Math.max(1, Math.round(d.size / 1e6)) + " MB)"
          : "No backup has been downloaded yet."})
      : _note("Backups aren't set up: add BACKUP_ENCRYPTION_KEY to the server's settings.", true));
  }).catch(() => {});
}

document.addEventListener("DOMContentLoaded", () => {
  const form = document.getElementById("backup-form");
  if (!form) return;
  backupLoad();
  form.addEventListener("submit", () => {
    const btn = document.getElementById("backup-download");
    setTimeout(() => { btn.disabled = true; btn.textContent = "Preparing the backup…"; }, 0);
    setTimeout(() => { btn.textContent = "Download a backup"; backupLoad(); }, 20000);
  });
});
