// attorney_documents.js: A client's documents: list, upload, delete, preview.
// Split out of attorney_portal.js; loaded right after it (see attorney_portal.html),
// and like it, defines global functions the templates call.

// ── Document management ───────────────────────────────────────────────────────
var _docs = [];              // every document of the open client, from all folders
var _collections = {};       // the client's private collections: {name: ["Folder/file", ...]}
var _collectionDoc = null;   // {username, ref} while the Collections form is open
var _docsSeen = "";          // what is on screen, so a live refresh with no change leaves it alone
var _removedOpen = false;

function docType(folder) {
  const t = (window._DOC_TYPES || []).find(x => x.folders.includes(folder));
  return t ? t.label : "Other";
}

function resetDocControls() {
  _docs = [];
  _collections = {};
  _docsSeen = "";
  closeCollections();
  document.getElementById("doc-search").value = "";
  document.getElementById("doc-type-filter").value = "";
  document.getElementById("doc-collection-filter").value = "";
  document.getElementById("doc-upload-as").value = "Other";
}

function loadDocumentList() {
  if (!_currentClient) return;
  if (_removedOpen) loadRemovedDocs();
  const username = _currentClient.username;
  const current = () => _currentClient && _currentClient.username === username;
  const wrap = document.getElementById("doc-file-list");
  if (!_docs.length) _show(wrap, _el("p", {className: "doc-empty"}, "Loading…"));
  fetch("/portal/attorney/documents/" + encodeURIComponent(username))
    .then(r => r.json())
    .then(d => {
      if (!current()) return;               // another client was opened meanwhile
      if (d.error) { _show(wrap, _el("p", {className: "doc-empty"}, d.error)); return; }
      setDocFiles(d);
    })
    .catch(() => { if (current()) _show(wrap, _el("p", {className: "doc-empty"}, "Couldn't load documents. Try again.")); });
}

function setDocFiles(d) {
  const all = Object.values(d.files || {}).flat();
  const groups = d.collections || {};
  const seen = _currentClient.username + JSON.stringify([all, groups]);
  if (seen === _docsSeen) return;
  _docsSeen = seen;
  _docs = all;
  _collections = groups;
  renderDocs();
}

function renderDocs() {
  const filter = document.getElementById("doc-type-filter");
  const picked = filter.value;
  const tally = {};
  _docs.forEach(f => { const t = docType(f.category); tally[t] = (tally[t] || 0) + 1; });
  const labels = (window._DOC_TYPES || []).map(t => t.label);
  // Only types this client has (plus the one picked, if its last file just went).
  _show(filter, [_el("option", {value: ""}, "All types (" + _docs.length + ")")].concat(
    labels.filter(l => tally[l] || l === picked).map(l => _el("option", {value: l}, l + " (" + (tally[l] || 0) + ")"))));
  filter.value = picked;

  const group = document.getElementById("doc-collection-filter");
  const names = Object.keys(_collections);
  const chosen = names.includes(group.value) ? group.value : "";
  _show(group, [_el("option", {value: ""}, "Any")].concat(
    names.map(n => _el("option", {value: n}, n + " (" + _collections[n].length + ")"))));
  group.value = chosen;
  document.getElementById("doc-collection-control").style.display = names.length ? "" : "none";

  const words = document.getElementById("doc-search").value.toLowerCase().split(/\s+/).filter(Boolean);
  const sort = document.getElementById("doc-sort").value;
  const plain = f => f.name.toLowerCase().replace(/[_-]+/g, " ");
  const byName = (a, b) => a.name.localeCompare(b.name, undefined, {numeric: true, sensitivity: "base"});
  const byNew = (a, b) => b.mtime - a.mtime || byName(a, b);
  const order = {newest: byNew, oldest: (a, b) => a.mtime - b.mtime || byName(a, b), name: byName,
                 type: (a, b) => labels.indexOf(docType(a.category)) - labels.indexOf(docType(b.category)) || byNew(a, b)};
  const files = _docs
    .filter(f => !picked || docType(f.category) === picked)
    .filter(f => !chosen || _collections[chosen].includes(f.category + "/" + f.name))
    .filter(f => words.every(w => plain(f).includes(w) || f.name.toLowerCase().includes(w)))
    .sort(order[sort] || byNew);

  document.getElementById("doc-file-count").textContent =
    files.length === _docs.length ? files.length + (files.length === 1 ? " file" : " files")
                                  : files.length + " of " + _docs.length + " files";
  const wrap = document.getElementById("doc-file-list");
  if (!files.length) {
    _show(wrap, _el("p", {className: "doc-empty"},
      _docs.length ? "No documents match." : "No documents yet. Drop files above to add them."));
    return;
  }
  const rows = [];
  let heading = null;
  files.forEach(f => {
    const type = docType(f.category);
    if (sort === "type" && type !== heading) {
      heading = type;
      rows.push(_el("h2", {className: "doc-group"}, type));
    }
    rows.push(_docRow(f, type));
  });
  _show(wrap, rows);
}

function _docRow(f, type) {
  const name = f.name, folder = f.category;
  const ext = (name.split(".").pop() || "").toLowerCase();
  const more = [];
  const add = (label, run, cls) => more.push(
    _el("button", {type: "button", className: "doc-menu-item" + (cls || ""), onclick: run}, label));
  if (folder === "Scheduling Orders") add("Read dates", () => openSchedReview(name));
  if (window.courtSettingReadable && courtSettingReadable(name, folder)) add("Read next court date", () => openCourtSetting(name, folder));
  if (window.esignSignable && esignSignable(name) && folder !== "Signed Documents") add("Send for signature", () => openEsign(name, folder));
  if (window.openFiling && (ext === "pdf" || ext === "txt") && folder !== "Filing Packages" && folder !== "Signed Documents") {
    add("Prepare filing", () => openFiling(name, folder));
  }
  add("Collections", () => openCollections(folder + "/" + name));
  add("Delete", () => deleteDocument(name, folder), " doc-menu-del");
  const inGroups = Object.keys(_collections).filter(n => _collections[n].includes(folder + "/" + name));
  return _el("div", {className: "doc-file-row"},
    _el("div", {className: "doc-file-icon"}, docIcon(name)),
    _el("div", {className: "doc-file-main"},
      _el("button", {type: "button", className: "doc-file-name", title: "Open a preview",
                     onclick: () => previewDocument(name, ext, folder)}, name),
      _el("div", {className: "doc-file-meta"},
        [type, f.modified, fmtBytes(f.size), f.client_can_see ? "Client can see" : "🔒 Only you"].join(" · ")),
      inGroups.length ? _el("div", {className: "doc-file-meta"}, "In: " + inGroups.join(", ")) : null),
    _el("div", {className: "doc-file-actions"},
      _el("a", {className: "doc-btn", title: "Download " + name, href: "/portal/attorney/document/" +
                [_currentClient.username, folder, name].map(encodeURIComponent).join("/")}, "↓ Download"),
      _el("details", {className: "doc-menu"},
        _el("summary", {className: "doc-btn", title: "More for " + name}, "More ▾"),
        _el("div", {className: "doc-menu-list"}, more))));
}

function initDocControls() {
  const search = document.getElementById("doc-search");
  if (!search) return;
  search.addEventListener("input", renderDocs);
  document.getElementById("doc-sort").addEventListener("change", renderDocs);
  document.getElementById("doc-type-filter").addEventListener("change", renderDocs);
  document.getElementById("doc-collection-filter").addEventListener("change", renderDocs);
  document.getElementById("collection-new").addEventListener("keydown", e => { if (e.key === "Enter") saveCollections(); });
  // One menu open at a time; a click anywhere (or on an item) or Escape closes it.
  const closeMenus = keep => document.querySelectorAll(".doc-menu[open]").forEach(m => { if (m !== keep) m.open = false; });
  document.addEventListener("click", e => {
    const summary = e.target.closest && e.target.closest(".doc-menu > summary");
    closeMenus(summary ? summary.parentElement : null);
  });
  document.addEventListener("keydown", e => { if (e.key === "Escape") { closeMenus(null); closeCollections(); } });
}
document.addEventListener("DOMContentLoaded", initDocControls);

// ── Private collections ───────────────────────────────────────────────────────
function openCollections(ref) {
  if (!_currentClient) return;
  _collectionDoc = {username: _currentClient.username, ref};
  document.getElementById("collection-doc").textContent = ref.slice(ref.indexOf("/") + 1);
  document.getElementById("collection-new").value = "";
  document.getElementById("collection-error").textContent = "";
  _show(document.getElementById("collection-list"), Object.keys(_collections).map(n =>
    _el("label", {className: "doc-collection-pick"},
      _el("input", {type: "checkbox", value: n, checked: _collections[n].includes(ref)}), n)));
  document.getElementById("collection-modal").style.display = "flex";
  document.getElementById("collection-new").focus();
}

function closeCollections() {
  _collectionDoc = null;
  document.getElementById("collection-modal").style.display = "none";
}

function saveCollections() {
  const doc = _collectionDoc;
  if (!doc) return;
  const names = [...document.querySelectorAll("#collection-list input:checked")].map(b => b.value);
  const added = document.getElementById("collection-new").value.trim();
  const btn = document.getElementById("collection-save");
  const fail = text => { if (_collectionDoc === doc) document.getElementById("collection-error").textContent = text; };
  btn.disabled = true;
  fetch("/portal/attorney/document-collections", {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({username: doc.username, document: doc.ref, collections: added ? names.concat(added) : names}),
  }).then(r => r.json())
    .then(d => {
      if (d.error) { fail(d.error); return; }
      if (_collectionDoc === doc) closeCollections();
      if (_currentClient && _currentClient.username === doc.username) loadDocumentList();
    })
    .catch(() => fail("Couldn't reach the portal. Try again."))
    .finally(() => { btn.disabled = false; });
}

// ── Document preview ──────────────────────────────────────────────────────────
function previewDocument(filename, ext, folder) {
  if (!_currentClient) return;
  const u   = encodeURIComponent(_currentClient.username);
  const cat = encodeURIComponent(folder);
  const fn  = encodeURIComponent(filename);
  const previewUrl  = `/portal/attorney/preview/${u}/${cat}/${fn}`;
  const downloadUrl = `/portal/attorney/document/${u}/${cat}/${fn}`;

  document.getElementById("doc-preview-title").textContent = filename;
  document.getElementById("doc-preview-dl").href = downloadUrl;

  const body   = document.getElementById("doc-preview-body");
  const images = ["jpg","jpeg","png","gif","bmp","webp"];
  const texts  = ["txt","rtf"];

  if (ext === "pdf" || ext === "html") {
    body.innerHTML = `<iframe src="${previewUrl}" title="${escHtml(filename)}"></iframe>`;
  } else if (ext === "docx") {
    const docxUrl = previewUrl.replace("/preview/", "/docx-preview/");
    body.innerHTML = `<iframe src="${docxUrl}" title="${escHtml(filename)}"></iframe>`;
  } else if (images.includes(ext)) {
    body.innerHTML = `<img src="${previewUrl}" alt="${escHtml(filename)}" />`;
  } else if (texts.includes(ext)) {
    body.innerHTML = `<pre style="color:var(--gray-3)">Loading…</pre>`;
    fetch(previewUrl).then(r => r.text()).then(text => {
      body.innerHTML = `<pre>${escHtml(text)}</pre>`;
    });
  } else {
    body.innerHTML = `
      <div class="doc-preview-no-support">
        <div style="font-size:3.5rem;margin-bottom:.75rem">${docIcon(filename)}</div>
        <div style="font-family:Georgia,serif;font-size:1.05rem;font-weight:bold;color:var(--navy);margin-bottom:.5rem">
          ${escHtml(filename)}
        </div>
        <div style="font-family:Arial,sans-serif;font-size:.88rem;color:var(--gray-3);margin-bottom:1.5rem">
          Browser preview is not available for .${ext} files.
        </div>
        <a href="${downloadUrl}" class="btn btn-primary">↓ Download to View</a>
      </div>`;
  }

  document.getElementById("doc-preview-overlay").style.display = "flex";
}

function closeDocPreview(e) {
  if (e && e.target !== document.getElementById("doc-preview-overlay")) return;
  document.getElementById("doc-preview-overlay").style.display = "none";
  // Clear iframe/img src to stop loading
  document.getElementById("doc-preview-body").innerHTML = "";
}

function docIcon(name) {
  const ext = (name.split(".").pop() || "").toLowerCase();
  if (ext === "pdf")                             return "📄";
  if (["doc","docx"].includes(ext))              return "📝";
  if (["xls","xlsx"].includes(ext))              return "📊";
  if (["ppt","pptx"].includes(ext))              return "📋";
  if (["jpg","jpeg","png","gif","bmp","webp"].includes(ext)) return "🖼";
  if (ext === "txt" || ext === "rtf")            return "📃";
  if (ext === "html")                            return "🗒";
  return "📎";
}

function fmtBytes(b) {
  if (b < 1024)      return b + " B";
  if (b < 1048576)   return (b / 1024).toFixed(1) + " KB";
  return (b / 1048576).toFixed(1) + " MB";
}

function escHtml(s) {
  return String(s).replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;").replace(/"/g,"&quot;").replace(/'/g,"&#39;");
}

function deleteDocument(filename, folder) {
  if (!_currentClient) return;
  if (!confirm(`Delete "${filename}"?\n\nIt moves to Recently removed, where you can restore it.`)) return;
  fetch("/portal/attorney/delete-document", {
    method: "POST",
    headers: {"Content-Type":"application/json"},
    body: JSON.stringify({
      username: _currentClient.username,
      category: folder,
      filename,
    }),
  }).then(r => r.json()).then(d => {
    if (d.success) loadDocumentList();
    else alert("Error: " + d.error);
  });
}

// ── Recently removed ──────────────────────────────────────────────────────────
function toggleRemovedDocs() {
  _removedOpen = !_removedOpen;
  const btn = document.getElementById("doc-removed-toggle");
  btn.textContent = _removedOpen ? "Hide" : "Show";
  btn.setAttribute("aria-expanded", String(_removedOpen));
  document.getElementById("doc-removed-list").style.display = _removedOpen ? "" : "none";
  if (_removedOpen) loadRemovedDocs();
}

function loadRemovedDocs() {
  const wrap = document.getElementById("doc-removed-list");
  const note = text => _show(wrap, _el("p", {className: "doc-empty"}, text));
  if (!_currentClient) { note("Select a client from the sidebar first."); return; }
  const username = _currentClient.username;
  const current = () => _currentClient && _currentClient.username === username;
  note("Loading…");
  fetch("/portal/attorney/removed-documents/" + encodeURIComponent(username))
    .then(r => r.json())
    .then(d => {
      if (!current()) return;               // another client was opened meanwhile
      if (d.error) { note(d.error); return; }
      if (!d.items.length) { note("Nothing has been removed from this client's file."); return; }
      _show(wrap, d.items.map(it => _el("div", {className: "doc-file-row"},
        _el("div", {className: "doc-file-icon"}, docIcon(it.filename)),
        _el("div", {className: "doc-file-name"}, it.filename),
        _el("div", {className: "doc-file-meta"},
            it.category + " · removed " + it.removed_at.slice(0, 10) + (it.by ? " · " + it.by : "")),
        _el("div", {className: "doc-file-actions"},
          _el("button", {type: "button", className: "doc-btn", title: "Put it back in " + it.category,
                         onclick: () => changeRemovedDoc("restore", username, it)}, "↩ Restore"),
          _el("button", {type: "button", className: "doc-btn doc-btn-del", title: "Delete permanently",
                         onclick: () => changeRemovedDoc("purge", username, it)}, "🗑 Delete forever")))));
    })
    .catch(() => { if (current()) note("Couldn't load removed documents. Try again."); });
}

function changeRemovedDoc(action, username, it) {
  if (action === "purge" && !confirm(`Permanently delete "${it.filename}"?\n\nThis cannot be undone in the portal. ` +
      "Older backups, and Google Drive's trash, may still hold a copy for a while.")) return;
  fetch("/portal/attorney/" + action + "-document", {
    method: "POST",
    headers: {"Content-Type": "application/json"},
    body: JSON.stringify({username, id: it.id}),
  }).then(r => r.json())
    .then(d => { if (d.error) alert(d.error); })
    .catch(() => alert("Couldn't reach the portal. Check Recently removed before trying again."))
    .finally(loadDocumentList);
}

function initDocDropZone() {
  const zone  = document.getElementById("doc-drop-zone");
  const input = document.getElementById("doc-file-input");
  if (!zone) return;
  zone.addEventListener("dragover",  e => { e.preventDefault(); zone.classList.add("drag-over"); });
  zone.addEventListener("dragleave", ()  => zone.classList.remove("drag-over"));
  zone.addEventListener("dragend",   ()  => zone.classList.remove("drag-over"));
  zone.addEventListener("drop", e => {
    e.preventDefault();
    zone.classList.remove("drag-over");
    if (!_currentClient) { alert("Please select a client first."); return; }
    uploadFiles(e.dataTransfer.files);
  });
  zone.addEventListener("click", e => {
    if (e.target === input) return;
    if (!_currentClient) { alert("Please select a client first."); return; }
    input.value = "";
    input.click();
  });
}

function uploadFiles(files) {
  if (!_currentClient || !files || !files.length) return;
  const progress = document.getElementById("doc-upload-progress");
  const list = Array.from(files);
  const username = _currentClient.username;
  const folder = document.getElementById("doc-upload-as").value;
  const current = () => _currentClient && _currentClient.username === username;
  let done = 0;
  let lastSchedFile = null;
  const total = list.length;

  function next() {
    if (!list.length) {
      progress.textContent = total === 1
        ? "Upload complete."
        : `${done} file${done > 1 ? "s" : ""} uploaded.`;
      setTimeout(() => { progress.textContent = ""; }, 3000);
      if (!current()) return;               // another client was opened meanwhile
      loadDocumentList();
      if (window.openSchedReview && lastSchedFile) openSchedReview(lastSchedFile);
      // Refresh billing log and case overview with auto-billed entries
      if (_currentClient) {
        populateBillingLog(_currentClient);
        populateOverview(_currentClient);
      }
      return;
    }
    const file = list.shift();
    progress.textContent = `Uploading "${file.name}" (${done + 1} of ${total})…`;
    const form = new FormData();
    form.append("username", username);
    form.append("category", folder);
    form.append("file", file);
    fetch("/portal/attorney/upload-document", { method: "POST", body: form })
      .then(r => r.json())
      .then(d => {
        if (!d.success) { alert("Upload failed: " + (d.error || "unknown error")); }
        if (d.success && folder === "Scheduling Orders" && d.file && d.file.name) lastSchedFile = d.file.name;
        // Accumulate auto-billing entries into the in-memory client
        if (d.billing_entry && current()) {
          _currentClient.billing_log = _currentClient.billing_log || [];
          _currentClient.billing_log.push(d.billing_entry);
          if (d.total_hours !== null) _currentClient.hours_billed = d.total_hours;
        }
        done++;
        next();
      })
      .catch(err => { progress.textContent = "Upload error: " + err.message; });
  }
  next();
}
