// Daily background jobs (Insights tab): when each last ran, and "Run now".
// Uses _el, _show, _note, _busy and _postJSON from attorney_security.js.

function jobsRender(d) {
  const wrap = document.getElementById("jobs-status");
  if (!wrap) return;
  const when = t => t ? t.replace("T", " ").slice(0, 16) : "not yet";
  const hour = (h, m) => h === null ? "off" : "daily from " + ((h % 12) || 12) + (m ? ":" + String(m).padStart(2, "0") : "") + (h < 12 ? " AM" : " PM");
  const rows = (d.jobs || []).map(j => {
    const res = j.last_result || {};
    const facts = Object.keys(res).filter(k => typeof res[k] !== "object").map(k => k + ": " + res[k]).join(", ");
    const btn = _el("button", {type: "button", className: "btn btn-secondary", textContent: "Run now"});
    btn.addEventListener("click", () => {
      _busy(btn, true);
      _postJSON("/portal/attorney/jobs/run", {name: j.name})
        .then(() => setTimeout(jobsLoad, 6000))
        .finally(() => setTimeout(() => _busy(btn, false), 6000));
    });
    return _el("div", {style: "margin:.4rem 0 .8rem"},
      _el("strong", {textContent: j.title}),
      _el("p", {className: "sec-note", textContent:
        hour(j.hour, j.minute) + " · last finished " + when(j.last_finished) + (j.running ? " · running now" : "")
        + (facts ? " · " + facts : "")}),
      j.last_error ? _note("Last try failed: " + j.last_error, true) : null,
      btn);
  });
  _show(wrap, ...rows);
}

function jobsLoad() {
  fetch("/portal/attorney/jobs/status").then(r => r.json()).then(jobsRender).catch(() => {});
}

document.addEventListener("DOMContentLoaded", () => {
  if (document.getElementById("jobs-status")) jobsLoad();
});
