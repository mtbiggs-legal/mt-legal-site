// Trusted devices (Insights tab): the browsers allowed to reach the hosted
// attorney side. Uses _el, _show, _note, _busy and _postJSON from
// attorney_security.js. Data only ever becomes text.

function devicesRender(list, locked) {
  const wrap = document.getElementById("devices-list");
  if (!wrap) return;
  const rows = (list || []).map(d => {
    const btn = _el("button", {type: "button", className: "btn btn-secondary"}, "Remove");
    btn.addEventListener("click", () => deviceRemove(d, btn));
    return _el("tr", {},
      _el("td", {}, d.name + (d.this_device ? " (this device)" : "")),
      _el("td", {}, (d.added || "").slice(0, 10)),
      _el("td", {}, (d.last_seen || "").replace("T", " ").slice(0, 16)),
      _el("td", {}, btn));
  });
  _show(wrap,
    locked ? null : _note("This copy of the portal isn't locked (only the hosted portal is). " +
                          "Devices added here apply to this copy's data only."),
    rows.length ? _el("table", {className: "dash-table"},
      _el("thead", {}, _el("tr", {}, ["Device", "Added", "Last used", ""].map(h => _el("th", {}, h)))),
      _el("tbody", {}, rows)) : _note("No trusted devices yet."));
}

function devicesLoad() {
  fetch("/portal/attorney/devices").then(r => r.json())
    .then(d => devicesRender(d.devices, d.locked))
    .catch(() => {});
}

function deviceRemove(d, btn) {
  const msg = d.this_device
    ? "Remove THIS device? You'll lose access to the attorney side from it until you add it again."
    : "Remove " + d.name + "? It will no longer reach the attorney sign-in.";
  if (!confirm(msg)) return;
  _busy(btn, true);
  _postJSON("/portal/attorney/devices/remove", {id: d.id})
    .then(r => { if (r.error) { _busy(btn, false); return; } devicesLoad(); })
    .catch(() => _busy(btn, false));
}

document.addEventListener("DOMContentLoaded", () => {
  const add = document.getElementById("devices-add");
  if (!add) return;
  devicesLoad();
  add.addEventListener("click", () => {
    const out = document.getElementById("devices-result");
    _busy(add, true);
    _postJSON("/portal/attorney/devices/link", {})
      .then(d => {
        if (d.error) { _show(out, _note(d.error, true)); return; }
        const box = _el("input", {type: "text", readOnly: true, value: d.link, style: "width:100%"});
        _show(out, _note("Open this link on the new device before " + d.expires.replace("T", " ").slice(0, 16) +
                         ". It works once. Don't send it by email or text to anyone else."), box);
        box.select();
      })
      .catch(() => _show(out, _note("Couldn't make a link. Try again.", true)))
      .finally(() => _busy(add, false));
  });
});
