// Matter checklist (Case Overview): the must-do steps for the current matter.
// Reuses the globals from attorney_security.js: _el, _show, _note, _stale,
// _postJSON. Data only ever becomes text.

let _mcView = null;          // the checklist on screen
let _mcLoad = 0;             // the latest load; an older answer is dropped

function populateChecklist(c) {
  const card = document.getElementById("mc-card");
  const load = ++_mcLoad;
  if (!_mcView || _mcView.username !== c.username) card.style.display = "none";
  fetch("/portal/attorney/matter-checklist/" + encodeURIComponent(c.username))
    .then(r => r.json())
    .then(d => {
      if (load !== _mcLoad || _stale(c.username)) return;
      if (d.error) return mcFailed(d.error);
      mcRender(c.username, d.checklist);
    })
    .catch(() => { if (load === _mcLoad && !_stale(c.username)) mcFailed("Couldn't load the checklist. Reopen the client to try again."); });
}

// Something about the client changed (the assistant may have checked a step). Redraw only if
// the checklist really differs, keep open details open, and never drop a half-typed note.
function refreshChecklist(c) {
  const load = ++_mcLoad;
  const print = v => JSON.stringify([v.matter, v.title, v.matter_status, v.track,
    v.items.map(i => [i.key, i.status, i.at, i.note])]);
  _liveOriginalFetch("/portal/attorney/matter-checklist/" + encodeURIComponent(c.username))
    .then(r => r.json())
    .then(d => {
      if (load !== _mcLoad || _stale(c.username) || d.error) return;
      const same = _mcView && _mcView.username === c.username;
      if (same && print(_mcView) === print(d.checklist)) return;
      if (same && _mcView.matter === d.checklist.matter && mcTyping()) return;
      const open = same ? [...document.querySelectorAll("#mc-list .mc-more:not([hidden])")].map(m => m.id) : [];
      mcRender(c.username, d.checklist);
      open.forEach(id => { const b = document.querySelector('[aria-controls="' + id + '"]'); if (b) b.click(); });
    })
    .catch(() => {});
}

function mcTyping() {
  return _mcView.items.some(i => {
    const box = document.getElementById("mc-" + i.key + "-note");
    return box && (box === document.activeElement || box.value.trim() !== i.note);
  });
}

function mcFailed(text) {
  _mcView = null;
  document.getElementById("mc-card").style.display = "";
  ["mc-matter", "mc-progress"].forEach(id => { document.getElementById(id).textContent = ""; });
  document.getElementById("mc-track").style.display = "none";
  document.getElementById("mc-bar-fill").style.width = "0";
  _show(document.getElementById("mc-list"));
  _show(document.getElementById("mc-result"), _note(text, true));
}

function mcRender(username, view) {
  _mcView = Object.assign({username: username}, view);
  document.getElementById("mc-card").style.display = "";
  document.getElementById("mc-matter").textContent =
    view.title + (view.matter_status === "closed" ? " (closed matter)" : "");
  const pick = document.getElementById("mc-track");
  pick.style.display = "";
  pick.disabled = false;
  pick.replaceChildren(...(view.track ? [] : [_el("option", {value: ""}, "Choose a checklist…")]),
    ...view.tracks.map(t => _el("option", {value: t.key}, t.label)));
  pick.value = view.track;
  _show(document.getElementById("mc-list"), view.items.map(mcStep));
  _show(document.getElementById("mc-result"), view.track ? null
    : _note("No checklist matches this case type. Choose one above if it fits."));
  mcProgress();
}

function mcProgress() {
  const items = _mcView.items, needed = items.filter(i => i.status !== "na").length;
  const done = items.filter(i => i.status === "done").length;
  document.getElementById("mc-progress").textContent = items.length ? done + " of " + needed + " done" : "";
  document.getElementById("mc-bar-fill").style.width = (needed ? 100 * done / needed : items.length ? 100 : 0) + "%";
}

function mcStep(item) {
  const id = "mc-" + item.key, view = _mcView;
  const box = _el("input", {type: "checkbox", id: id});
  const na = _el("input", {type: "checkbox", id: id + "-na"});
  const meta = _el("span", {className: "mc-meta"});
  const note = _el("textarea", {id: id + "-note", rows: 2, maxLength: 1000, value: item.note,
    placeholder: "Private note. Never put keys or passwords here."});
  const saved = _el("span", {className: "mc-meta", role: "status"});
  const more = _el("div", {className: "mc-more", id: id + "-more", hidden: true},
    _el("p", {}, item.guide),
    _el("label", {className: "mc-na", htmlFor: na.id}, na, "Doesn't apply to this matter"),
    _el("label", {className: "mc-note-label", htmlFor: note.id}, "Note"), note, saved);
  const toggle = _el("button", {type: "button", className: "mc-toggle"});
  toggle.setAttribute("aria-controls", more.id);
  toggle.setAttribute("aria-label", "Details: " + item.label);
  const row = _el("li", {className: "mc-item"},
    _el("div", {className: "mc-row"}, box, _el("label", {htmlFor: id}, item.label), meta, toggle), more);

  let saving = false;

  function draw() {
    box.checked = item.status === "done";
    na.checked = item.status === "na";
    row.className = "mc-item" + (item.status ? " is-" + item.status : "");
    meta.textContent = item.status ? (item.status === "na" ? "Doesn't apply" : item.at.slice(0, 10)) : "";
    toggle.textContent = (item.note ? "Note" : "Details") + (more.hidden ? " ▾" : " ▴");
    toggle.setAttribute("aria-expanded", String(!more.hidden));
  }
  function save(change) {
    // Not while a note saves: the click that ends the typing may be on the checkbox.
    const lock = "status" in change;
    if (lock) { saving = true; [box, na].forEach(b => { b.disabled = true; }); }
    return _postJSON("/portal/attorney/matter-checklist", Object.assign(
      {username: view.username, matter: view.matter, track: view.track, key: item.key}, change))
      .then(d => {
        if (d.error) throw new Error(d.error);
        const now = d.checklist.items.find(i => i.key === item.key);
        if ("note" in change) item.note = now.note;
        else Object.assign(item, {status: now.status, at: now.at, by: now.by});
        if (_mcView === view) { mcProgress(); _show(document.getElementById("mc-result")); }
        return true;
      })
      .catch(e => {
        if (_mcView === view) _show(document.getElementById("mc-result"),
          _note(e instanceof TypeError || e instanceof SyntaxError ? "Couldn't save. Try again." : e.message, true));
        return false;
      })
      .finally(() => {
        if (lock) saving = false;
        if (saving) return;                    // a status is still on its way: leave the boxes alone
        [box, na].forEach(b => { b.disabled = false; });
        draw();
      });
  }
  box.addEventListener("change", () => save({status: box.checked ? "done" : ""}));
  na.addEventListener("change", () => save({status: na.checked ? "na" : ""}));
  note.addEventListener("change", () => {
    saved.textContent = "Saving…";
    save({note: note.value}).then(ok => { saved.textContent = ok ? "Note saved" : "Note not saved"; });
  });
  note.addEventListener("input", () => { saved.textContent = "Saves when you click away"; });
  toggle.addEventListener("click", () => { more.hidden = !more.hidden; draw(); });
  draw();
  return row;
}

document.getElementById("mc-track").addEventListener("change", e => {
  const view = _mcView, pick = e.target;
  if (!view || !pick.value) return;
  pick.disabled = true;
  _postJSON("/portal/attorney/matter-checklist", {username: view.username, matter: view.matter, track: pick.value})
    .then(d => {
      if (_mcView !== view || _stale(view.username)) return;
      if (d.error) throw new Error(d.error);
      mcRender(view.username, d.checklist);
    })
    .catch(() => {
      if (_mcView !== view) return;
      mcRender(view.username, view);
      _show(document.getElementById("mc-result"), _note("Couldn't change the checklist. Try again.", true));
    });
});
