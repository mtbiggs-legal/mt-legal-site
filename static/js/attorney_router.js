// Page addresses for the attorney portal, so the browser's back and forward
// buttons (and the on-screen back arrow) move between portal pages instead of
// leaving the portal:
//
//   /attorney-portal                         dashboard
//   /attorney-portal/inbox, /firm-admin, /insights, /research, /leads,
//                   /new-client, /conflict-check, /clients (all clients)
//   /attorney-portal/clients/<username>[/<tab>]   a client's page
//
// It wraps the existing navigation functions: each one a person triggers pushes
// a history entry; going back or forward calls them again without pushing.
// Live refreshes (attorney_live.js sets _liveBg) never push. Loaded after
// attorney_nav.js and every script that defines a navigation function.

(function () {
  var BASE = "/attorney-portal";
  var SECTIONS = {
    "":               {fn: "showDashboard",      btn: "dashboard-btn",       label: "Dashboard"},
    "inbox":          {fn: "showEmailReview",    btn: "inbox-tab-btn",       label: "Inbox"},
    "firm-admin":     {fn: "showFirmAdmin",      btn: "firm-admin-tab-btn",  label: "Firm admin"},
    "insights":       {fn: "showInsights",       btn: "insights-tab-btn",    label: "Insights"},
    "research":       {fn: "showGlobalResearch", btn: "global-research-btn", label: "Research"},
    "leads":          {fn: "loadLeads",          btn: "leads-tab-btn",       label: "Incoming leads"},
    "new-client":     {fn: "showNewClientTab",   btn: "new-client-tab-btn",  label: "New client"},
    "conflict-check": {fn: "showConflictCheck",  btn: "conflict-check-btn",  label: "Conflict check"},
    "clients":        {fn: "showAllClients",     btn: "see-all-clients-btn", label: "All clients"},
  };
  // Client tab (panel name) <-> address segment, and its label.
  var TABS = [
    ["overview", "", "Overview"], ["client-info", "info", "Client info"], ["time", "time", "Time and notes"],
    ["messages", "messages", "Messages"], ["documents", "documents", "Documents"],
    ["research", "research", "Research"], ["security", "parties", "Parties and security"],
  ];
  var routing = false;            // true while replaying a route: don't push
  var depth = 0;                  // portal pages behind this one in history

  function tabBySeg(seg) { return TABS.find(function (t) { return t[1] === seg; }); }
  function tabByName(name) { return TABS.find(function (t) { return t[0] === name; }); }

  function clientPath(username, tabName) {
    var t = tabByName(tabName || "overview");
    return BASE + "/clients/" + encodeURIComponent(username) + (t && t[1] ? "/" + t[1] : "");
  }

  function quiet() { return routing || (typeof _liveBg !== "undefined" && _liveBg); }

  function push(path) {
    if (quiet()) return;
    if (path === location.pathname) { renderCrumbs(); return; }
    depth += 1;
    history.pushState({mtl: true, depth: depth}, "", path);
    renderCrumbs();
  }

  function wrap(name, toPath) {
    var original = window[name];
    if (typeof original !== "function") return;
    window[name] = function () {
      var result = original.apply(this, arguments);
      var path = toPath.apply(null, arguments);
      if (path) push(path);
      return result;
    };
  }

  Object.keys(SECTIONS).forEach(function (seg) {
    wrap(SECTIONS[seg].fn, function () { return seg ? BASE + "/" + seg : BASE; });
  });
  wrap("selectClient", function (username) { return clientPath(username, "overview"); });
  wrap("selectClientAndTab", function (username, tab) { return clientPath(username, tab); });
  wrap("showAttyTab", function (name) {
    return (typeof _currentClient !== "undefined" && _currentClient && tabByName(name))
      ? clientPath(_currentClient.username, name) : null;
  });

  // ── Replaying an address ───────────────────────────────────────────────────
  function parse(path) {
    var rest = path.indexOf(BASE) === 0 ? path.slice(BASE.length).replace(/^\/+|\/+$/g, "") : "";
    var parts = rest ? rest.split("/").map(decodeURIComponent) : [];
    if (parts[0] === "clients" && parts[1]) {
      var t = tabBySeg(parts[2] || "");
      return {client: parts[1], tab: t ? t[0] : "overview"};
    }
    return {section: SECTIONS[parts[0] || ""] ? (parts[0] || "") : ""};
  }

  function route(path) {
    var r = parse(path);
    routing = true;
    try {
      if (r.client) {
        if (typeof _currentClient !== "undefined" && _currentClient && _currentClient.username === r.client) {
          goToTab(r.tab);
        } else {
          selectClientAndTab(r.client, r.tab);
        }
      } else {
        var s = SECTIONS[r.section];
        window[s.fn](document.getElementById(s.btn));
      }
    } finally {
      routing = false;
    }
    renderCrumbs();
  }

  // Go somewhere from a breadcrumb or link inside the portal.
  window.portalNavigate = function (path) {
    if (path === location.pathname) return;
    route(path);
    depth += 1;
    history.pushState({mtl: true, depth: depth}, "", path);
    renderCrumbs();
  };

  window.portalBack = function () {
    if (depth > 0) history.back();
    else window.portalNavigate(BASE);
  };

  // ── Breadcrumb bar ─────────────────────────────────────────────────────────
  function clientName(username) {
    if (typeof _currentClient !== "undefined" && _currentClient && _currentClient.username === username) {
      return _currentClient.client_name || username;
    }
    var hit = (window._ALL_CLIENTS_DATA || []).find(function (c) { return c.username === username; });
    return (hit && hit.client_name) || username;
  }

  function crumb(label, path) {
    if (!path) {
      var here = _el("span", {className: "crumb-here"}, label);
      here.setAttribute("aria-current", "page");
      return here;
    }
    var a = _el("a", {href: path, className: "crumb-link"}, label);
    a.addEventListener("click", function (e) { e.preventDefault(); window.portalNavigate(path); });
    return a;
  }

  function renderCrumbs() {
    var bar = document.getElementById("portal-crumbs");
    if (!bar) return;
    var r = parse(location.pathname);
    var trail = [];
    if (r.client) {
      var t = tabByName(r.tab);
      trail.push(crumb("Clients", BASE + "/clients"));
      trail.push(crumb(clientName(r.client), t && t[1] ? clientPath(r.client, "overview") : null));
      if (t && t[1]) trail.push(crumb(t[2]));
    } else if (r.section) {
      trail.push(crumb(SECTIONS[r.section].label));
    }
    if (!trail.length) { bar.hidden = true; _show(bar); return; }
    bar.hidden = false;
    var back = _el("button", {type: "button", className: "crumb-back", title: "Back"}, "←");
    back.setAttribute("aria-label", "Back");
    back.addEventListener("click", window.portalBack);
    var nodes = [back, crumb("Dashboard", BASE)];
    trail.forEach(function (n) {
      var sep = _el("span", {className: "crumb-sep"}, "/");
      sep.setAttribute("aria-hidden", "true");
      nodes.push(sep, n);
    });
    _show(bar, nodes);
  }
  window.renderPortalCrumbs = renderCrumbs;

  // ── Start ──────────────────────────────────────────────────────────────────
  // The first entry is a guard: going back past the portal's first page shows
  // the "Leave the portal?" choice instead of leaving.
  var start = location.pathname;
  history.replaceState({mtlGuard: true}, "", start);
  history.pushState({mtl: true, depth: 0}, "", start);

  window.addEventListener("popstate", function (e) {
    var st = e.state || {};
    if (st.mtlGuard || !st.mtl) {
      history.pushState({mtl: true, depth: 0}, "", location.pathname);
      depth = 0;
      var modal = document.getElementById("nav-guard-modal");
      if (modal) modal.style.display = "flex";
      return;
    }
    depth = st.depth || 0;
    route(location.pathname);
  });

  window.addEventListener("DOMContentLoaded", function () {
    if (parse(start).client || parse(start).section) route(start);
    else renderCrumbs();
  });
})();
