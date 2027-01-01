// Overview domain selection, mobile detail view, and scroll/pick preservation across htmx polls.
(function () {
  var PICK_KEY = "mendarr.pick";
  var small = window.matchMedia && window.matchMedia("(max-width:1000px)");
  var savedScroll = 0;

  function readPick() {
    try { return sessionStorage.getItem(PICK_KEY) || ""; } catch (e) { return ""; }
  }

  function writePick(domain) {
    try { sessionStorage.setItem(PICK_KEY, domain); } catch (e) { /* private mode */ }
  }

  function syncDetail() {
    var detail = Boolean(small && small.matches && location.hash === "#detail");
    document.body.classList.toggle("detail", detail);
    if (detail) { window.scrollTo(0, 0); }
  }

  function selectDomain(domain, opts) {
    var root = document.getElementById("overview");
    if (!root || !domain) { return false; }
    var rows = root.querySelectorAll(".drow[data-domain]");
    var panels = root.querySelectorAll(".pdata[data-domain]");
    var matchedRow = null;
    var matchedPanel = null;

    rows.forEach(function (row) {
      if (row.dataset.domain === domain) { matchedRow = row; }
    });
    panels.forEach(function (panel) {
      if (panel.dataset.domain === domain) { matchedPanel = panel; }
    });
    if (!matchedRow || !matchedPanel) { return false; }

    rows.forEach(function (row) {
      row.setAttribute("aria-selected", row === matchedRow ? "true" : "false");
    });
    panels.forEach(function (panel) {
      panel.hidden = panel !== matchedPanel;
    });

    var aside = document.getElementById("domain-panel");
    if (aside) {
      aside.classList.toggle("is-mended", matchedPanel.dataset.mended === "1");
    }
    writePick(domain);

    if (opts && opts.openMobile && small && small.matches) {
      if (location.hash !== "#detail") { location.hash = "#detail"; }
      syncDetail();
    }
    return true;
  }

  function restorePick() {
    var stored = readPick();
    if (stored) { selectDomain(stored, { openMobile: false }); }
  }

  document.addEventListener("click", function (e) {
    if (!e.target || !e.target.closest) { return; }
    if (e.target.closest(".back")) {
      if (location.hash === "#detail") {
        history.replaceState(null, "", location.pathname + location.search);
      }
      syncDetail();
      return;
    }
    var pickEl = e.target.closest("[data-pick]");
    if (pickEl) {
      selectDomain(pickEl.dataset.pick, { openMobile: true });
      return;
    }
    var row = e.target.closest(".drow[data-domain]");
    if (row) {
      selectDomain(row.dataset.domain, { openMobile: true });
    }
  });

  document.addEventListener("keydown", function (e) {
    if (e.key !== "ArrowDown" && e.key !== "ArrowUp") { return; }
    var active = document.activeElement;
    if (!active || !active.classList || !active.classList.contains("drow")) { return; }
    var rows = Array.prototype.slice.call(document.querySelectorAll("#domain-list .drow[data-domain]"));
    var idx = rows.indexOf(active);
    if (idx < 0) { return; }
    var next = rows[idx + (e.key === "ArrowDown" ? 1 : -1)];
    if (!next) { return; }
    e.preventDefault();
    next.focus();
    selectDomain(next.dataset.domain, { openMobile: false });
  });

  // Preserve scroll position and picked domain across the 15 s #overview outerHTML poll.
  document.addEventListener("htmx:beforeSwap", function (e) {
    var target = e.detail && e.detail.target;
    if (target && target.id === "overview") {
      var col = target.querySelector(".left-col");
      savedScroll = col ? col.scrollTop : 0;
    }
  });

  document.addEventListener("htmx:afterSwap", function (e) {
    var target = (e.detail && e.detail.elt) || e.target;
    if (target && target.id === "overview") {
      restorePick();
      var col = target.querySelector(".left-col");
      if (col && savedScroll) { col.scrollTop = savedScroll; }
    }
  });

  window.addEventListener("hashchange", syncDetail);
  if (small && small.addEventListener) {
    small.addEventListener("change", syncDetail);
  }

  restorePick();
  syncDetail();
})();
