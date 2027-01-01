// Browser backends rows & panels (Settings): live progress bar and auto-refresh via GET /ui/settings/backends.json.
(function () {
  var section = document.getElementById("backends");
  if (!section) return;

  var url = section.dataset.backendsUrl || "/ui/settings/backends.json";
  var panelsHost = document.getElementById("backends-panels");
  var actionsRow = section.querySelector("[data-backends-actions-row]");
  var actionsVal = section.querySelector("[data-backends-actions-val]");
  var autoRowVal = section.querySelector("[data-backends-auto]");
  var autoFact = document.querySelector("[data-backends-auto-fact]");
  var notice = document.querySelector("[data-worker-notice]");
  var notesSlot = document.querySelector("[data-backends-notes]");
  var csrfMeta = document.querySelector('meta[name="csrf-token"]');
  var csrf = csrfMeta ? csrfMeta.getAttribute("content") || "" : "";

  var FAST_MS = 2000;
  var IDLE_MS = 15000;
  var UPDATED_FLASH_MS = 10000;
  var PHASE_LABELS = {
    downloading: "Downloading…",
    extracting: "Extracting…",
    "smoke test": "Smoke test…",
    verifying: "Verifying…",
    installing: "Installing…"
  };
  var GEAR_SVG = '<svg class="ic ic-20" viewBox="0 0 24 24" aria-hidden="true" focusable="false">'
    + '<path d="M10.4 5 10.6 2.1h2.8L13.6 5l2.2.9 2.2-1.9 2 2-1.9 2.2.9 2.2 2.9.2v2.8l-2.9.2-.9 2.2 1.9 2.2-2 2-2.2-1.9-2.2.9-.2 2.9h-2.8L10.4 19l-2.2-.9L6 20l-2-2 1.9-2.2L5 13.6l-2.9-.2v-2.8L5 10.4l.9-2.2L4 6l2-2 2.2 1.9z"/>'
    + '<circle class="cut-s" cx="12" cy="12" r="2.5"/></svg>';

  var prevState = {};
  var wasUpdating = {};
  var updatedNotice = {}; // name -> { version, timer }
  var timer = null;
  var inFlight = false;
  var lastBusy = false;
  var lastDown = false;

  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"]/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c];
    });
  }

  function label(name) {
    return name === "camoufox" ? "camoucat" : (name || "");
  }

  function csrfField() {
    return '<input type="hidden" name="csrf" value="' + esc(csrf) + '">';
  }

  function isBusy(state) {
    return state === "updating" || state === "checking";
  }

  function isPollFast(state) {
    return state === "updating" || state === "checking" || state === "pending_restart";
  }

  function phaseLabel(phase) {
    if (!phase) return "Looking up the release…";
    if (PHASE_LABELS[phase]) return PHASE_LABELS[phase];
    return phase.charAt(0).toUpperCase() + phase.slice(1) + "…";
  }

  function formatBytes(done, total, pct) {
    if (total && total > 0) {
      return (done / 1048576).toFixed(1) + " / " + (total / 1048576).toFixed(1) + " MB";
    }
    return pct + "%";
  }

  function formatTs(v) {
    if (!v) return "-";
    var d = new Date(v * 1000);
    if (isNaN(d.getTime())) return "-";
    function pad(n) { return n < 10 ? "0" + n : "" + n; }
    return d.getFullYear() + "-" + pad(d.getMonth() + 1) + "-" + pad(d.getDate())
      + " " + pad(d.getHours()) + ":" + pad(d.getMinutes()) + ":" + pad(d.getSeconds());
  }

  function sourceLabel(source) {
    if (source === "missing") return "not installed";
    if (source === "custom") return "custom";
    if (source === "updated") return "updated";
    return "built-in";
  }

  function rowValueText(b) {
    if (isBusy(b.state)) {
      var pText = phaseLabel(b.phase);
      if (typeof b.progress === "number" && !isNaN(b.progress)) {
        var pct = Math.max(0, Math.min(100, Math.round(b.progress * 100)));
        return formatBytes(b.done_bytes || 0, b.total_bytes || 0, pct) + " · " + pct + "%";
      }
      return pText;
    }
    if (b.state === "failed") return "failed";
    if (b.state === "pending_restart") return "restart pending";
    if (updatedNotice[b.name]) return "updated to " + updatedNotice[b.name].version;
    if (b.source === "missing") return "not installed";
    if (b.source === "custom") return "custom mount";
    if (b.latest && b.latest !== b.installed) return (b.installed || "unknown") + " · update " + b.latest;
    return (b.installed || "unknown") + " · up to date";
  }

  function ensureRowPair(b) {
    var row = section.querySelector('.srow[data-backend="' + b.name + '"]');
    if (row) return row;
    var bLabel = label(b.name);
    row = document.createElement("button");
    row.type = "button";
    row.className = "srow";
    row.dataset.row = "be_" + b.name;
    row.dataset.sec = "Browser backends";
    row.dataset.title = bLabel;
    row.dataset.noSave = "1";
    row.dataset.backend = b.name;
    row.setAttribute("aria-selected", "false");
    row.innerHTML = '<span class="srow-name cut" title="' + esc(bLabel) + '">' + esc(bLabel) + "</span>"
      + '<span class="srow-val cut" data-backend-val></span>';

    var gear = document.createElement("button");
    gear.type = "button";
    gear.className = "more";
    gear.dataset.gear = "be_" + b.name;
    gear.dataset.sec = "Browser backends";
    gear.dataset.title = bLabel;
    gear.dataset.noSave = "1";
    gear.dataset.backendGear = b.name;
    gear.setAttribute("aria-pressed", "false");
    gear.setAttribute("aria-label", "More options for " + bLabel);
    gear.title = "More options for " + bLabel;
    gear.innerHTML = GEAR_SVG;

    if (actionsRow) {
      section.insertBefore(row, actionsRow);
      section.insertBefore(gear, actionsRow);
    } else {
      section.appendChild(row);
      section.appendChild(gear);
    }
    return row;
  }

  function ensurePanels(b) {
    if (!panelsHost) return { main: null, gear: null };
    var main = panelsHost.querySelector('[data-backend-panel="' + b.name + '"]');
    var gear = panelsHost.querySelector('[data-backend-gear-panel="' + b.name + '"]');
    var bLabel = label(b.name);
    if (!main) {
      main = document.createElement("div");
      main.className = "pfield";
      main.dataset.row = "be_" + b.name;
      main.dataset.backendPanel = b.name;
      main.hidden = true;
      main.innerHTML = '<dl class="p-facts">'
        + '<dt>Component</dt><dd data-bf="component"></dd>'
        + '<dt>Installed</dt><dd data-bf="installed"></dd>'
        + '<dt>Latest</dt><dd data-bf="latest"></dd>'
        + '<dt>State</dt><dd data-bf="state"></dd>'
        + '<dt>Last check</dt><dd data-bf="checked_at"></dd>'
        + "</dl>"
        + '<div data-bf="progress"></div>'
        + '<p class="ed-hint" data-bf="note" hidden></p>';
      panelsHost.appendChild(main);
    }
    if (!gear) {
      gear = document.createElement("div");
      gear.className = "pfield";
      gear.dataset.gear = "be_" + b.name;
      gear.dataset.backendGearPanel = b.name;
      gear.hidden = true;
      gear.innerHTML = '<p class="ed-desc">Install, update, or revert the <span class="num">' + esc(bLabel) + "</span> backend on the worker.</p>"
        + '<div data-bf="actions" class="pfield-actions"></div>'
        + '<div data-backend-restart="' + esc(b.name) + '" hidden>'
        + '<form method="post" action="/ui/settings/backends/restart">' + csrfField()
        + '<button type="submit" class="btn btn-danger btn-full">Restart now (closes open sessions)</button></form></div>';
      var rForm = gear.querySelector('form[action="/ui/settings/backends/restart"]');
      if (rForm) {
        rForm.addEventListener("submit", function (e) {
          if (!window.confirm("Restart the worker now? Open sessions and manual solves are closed.")) {
            e.preventDefault();
          }
        });
      }
      panelsHost.appendChild(gear);
    }
    return { main: main, gear: gear };
  }

  function updateRowProgress(row, b) {
    var existing = row.querySelector("[data-backend-prog]");
    if (!isBusy(b.state)) {
      if (existing) existing.remove();
      return;
    }
    var bLabel = label(b.name);
    var pText = phaseLabel(b.phase);
    var det = typeof b.progress === "number" && !isNaN(b.progress);
    var pct = det ? Math.max(0, Math.min(100, Math.round(b.progress * 100))) : 0;

    if (!existing) {
      existing = document.createElement("span");
      existing.className = "srow-prog";
      existing.dataset.backendProg = "1";
      existing.setAttribute("role", "progressbar");
      existing.setAttribute("aria-valuemin", "0");
      existing.setAttribute("aria-valuemax", "100");
      existing.innerHTML = '<span class="srow-prog-fill" style="display:block"></span>';
      row.appendChild(existing);
    }
    existing.classList.toggle("is-indet", !det);
    existing.setAttribute("aria-label", bLabel + " " + pText);
    var fill = existing.querySelector(".srow-prog-fill");
    if (det) {
      existing.setAttribute("aria-valuenow", String(pct));
      if (fill) fill.style.width = pct + "%";
    } else {
      existing.removeAttribute("aria-valuenow");
      if (fill) fill.style.width = "";
    }
  }

  function renderProgressBlock(b) {
    var bLabel = label(b.name);
    if (isBusy(b.state)) {
      var pText = phaseLabel(b.phase);
      if (typeof b.progress === "number" && !isNaN(b.progress)) {
        var pct = Math.max(0, Math.min(100, Math.round(b.progress * 100)));
        var bytesText = formatBytes(b.done_bytes || 0, b.total_bytes || 0, pct);
        return '<div class="p-heal" data-mode="det">'
          + '<div class="p-heal-title"><span class="backend-phase">' + esc(pText) + '</span> · <span class="backend-bytes">' + esc(bytesText) + "</span></div>"
          + '<div class="p-prog-track" role="progressbar" aria-valuemin="0" aria-valuemax="100" aria-valuenow="' + pct
          + '" aria-label="' + esc(bLabel + " " + pText) + '">'
          + '<div class="p-prog-fill" style="width:' + pct + '%"></div></div>'
          + '<p class="ed-hint">' + pct + "% complete</p></div>";
      }
      return '<div class="p-heal" data-mode="indet">'
        + '<div class="p-heal-title"><span class="backend-phase">' + esc(pText) + "</span></div>"
        + '<div class="progress-track progress-indeterminate" role="progressbar" aria-valuemin="0" aria-valuemax="100" aria-label="' + esc(bLabel + " " + pText) + '">'
        + '<div class="progress-fill"></div></div></div>';
    }
    if (b.state === "failed" || b.error) {
      return '<div class="p-heal fail"><div class="p-heal-title">Error</div><p class="p-heal-body">' + esc(b.error || "failed") + "</p></div>";
    }
    if (b.state === "pending_restart") {
      return '<div class="p-heal"><div class="p-heal-title">Restarting worker to load it</div>'
        + '<p class="p-heal-body">The worker restarts to load the new ' + esc(bLabel) + " build once no session or manual solve is open.</p></div>";
    }
    if (b.state === "idle" && updatedNotice[b.name]) {
      return '<div class="p-heal"><div class="p-heal-title">Updated</div>'
        + '<p class="p-heal-body">Updated to ' + esc(updatedNotice[b.name].version) + ".</p></div>";
    }
    return "";
  }

  function updatePanelProgress(slot, b) {
    if (!slot) return;
    if (isBusy(b.state) && typeof b.progress === "number" && !isNaN(b.progress)) {
      var existing = slot.querySelector('.p-heal[data-mode="det"]');
      if (existing) {
        var pct = Math.max(0, Math.min(100, Math.round(b.progress * 100)));
        var pText = phaseLabel(b.phase);
        var bytesText = formatBytes(b.done_bytes || 0, b.total_bytes || 0, pct);
        var phaseEl = existing.querySelector(".backend-phase");
        var bytesEl = existing.querySelector(".backend-bytes");
        var track = existing.querySelector(".p-prog-track");
        var fill = existing.querySelector(".p-prog-fill");
        var hint = existing.querySelector(".ed-hint");
        if (phaseEl && phaseEl.textContent !== pText) phaseEl.textContent = pText;
        if (bytesEl && bytesEl.textContent !== bytesText) bytesEl.textContent = bytesText;
        if (track) track.setAttribute("aria-valuenow", String(pct));
        if (fill) fill.style.width = pct + "%";
        if (hint) hint.textContent = pct + "% complete";
        slot.dataset.stateSig = "det|" + b.state + "|" + pText + "|" + pct + "|" + bytesText;
        return;
      }
    }
    var bannerVer = updatedNotice[b.name] ? updatedNotice[b.name].version : "";
    var sig = b.state + "|" + (b.phase || "") + "|" + (b.progress == null ? "null" : b.progress)
      + "|" + (b.done_bytes || 0) + "|" + (b.total_bytes || 0) + "|" + (b.error || "") + "|" + bannerVer;
    if (slot.dataset.stateSig === sig) return;
    slot.innerHTML = renderProgressBlock(b);
    slot.dataset.stateSig = sig;
  }

  function renderActions(b) {
    var busy = isBusy(b.state);
    var blocked = busy || b.state === "pending_restart";
    var parts = [];
    if (b.source === "custom") {
      parts.push('<p class="ed-hint">Managed via custom mount (<span class="num">/data/backends/' + esc(b.name) + '/custom/</span>).</p>');
    } else {
      var isMissing = b.source === "missing";
      var canAct = isMissing
        ? Boolean(b.updatable && !blocked)
        : Boolean(b.updatable && b.latest && b.latest !== b.installed && !blocked);
      parts.push('<form method="post" action="/ui/settings/backends/' + esc(b.name) + '/update">' + csrfField()
        + '<button type="submit" class="btn btn-main btn-full"' + (canAct ? "" : " disabled") + ">"
        + (isMissing ? "Install" : "Update") + "</button></form>");
    }
    if (b.can_revert) {
      parts.push('<form method="post" action="/ui/settings/backends/' + esc(b.name) + '/revert">' + csrfField()
        + '<button type="submit" class="btn btn-full"' + (busy ? " disabled" : "") + ">Revert</button></form>");
    }
    return parts.join("");
  }

  function clearUpdatedNotice(name) {
    if (updatedNotice[name]) {
      clearTimeout(updatedNotice[name].timer);
      delete updatedNotice[name];
    }
  }

  function setUpdatedNotice(name, version) {
    clearUpdatedNotice(name);
    updatedNotice[name] = {
      version: version,
      timer: setTimeout(function () {
        delete updatedNotice[name];
        var row = section.querySelector('.srow[data-backend="' + name + '"]');
        if (row && row.dataset.state === "idle") {
          var slot = panelsHost && panelsHost.querySelector('[data-backend-panel="' + name + '"] [data-bf="progress"]');
          if (slot) { slot.innerHTML = ""; slot.dataset.stateSig = ""; }
        }
      }, UPDATED_FLASH_MS)
    };
  }

  function setText(el, val) {
    if (el && el.textContent !== val) el.textContent = val;
  }

  function applyData(data) {
    var down = data.worker === "down" || data.ok === false;
    lastDown = down;
    if (notice) notice.hidden = !down;

    if (typeof data.auto_update === "boolean") {
      var autoStr = "Auto update: " + (data.auto_update ? "on" : "off")
        + (data.auto_update && data.interval_s ? " · every " + (Math.round((data.interval_s / 3600) * 10) / 10) + "h" : "");
      setText(autoRowVal, autoStr);
      if (autoFact) {
        var factStr = (data.auto_update ? "on" : "off")
          + (data.auto_update && data.interval_s ? " · every " + (Math.round((data.interval_s / 3600) * 10) / 10) + "h" : "");
        setText(autoFact, factStr);
      }
    }

    var list = Array.isArray(data.backends) ? data.backends : [];
    var anyFast = false;
    var anyPending = false;

    if (list.length > 0) {
      list.forEach(function (b) {
        if (isPollFast(b.state)) anyFast = true;
        if (b.state === "pending_restart") anyPending = true;

        var prev = prevState[b.name];
        if (b.state === "updating" || b.state === "pending_restart") {
          wasUpdating[b.name] = true;
          clearUpdatedNotice(b.name);
        } else if (b.state === "idle") {
          if ((wasUpdating[b.name] || prev === "updating" || prev === "pending_restart") && !b.error && b.installed) {
            setUpdatedNotice(b.name, b.installed);
          }
          wasUpdating[b.name] = false;
        } else if (b.state === "failed") {
          wasUpdating[b.name] = false;
          clearUpdatedNotice(b.name);
        }
        prevState[b.name] = b.state;

        var row = ensureRowPair(b);
        row.dataset.state = b.state || "";
        row.dataset.installed = b.installed || "";
        row.classList.toggle("fail", b.state === "failed");

        var valEl = row.querySelector("[data-backend-val]");
        var valText = rowValueText(b);
        if (valEl) {
          setText(valEl, valText);
          valEl.title = valText;
        }
        updateRowProgress(row, b);

        var panels = ensurePanels(b);
        if (panels.main) {
          setText(panels.main.querySelector('[data-bf="component"]'), b.component || "-");
          setText(panels.main.querySelector('[data-bf="installed"]'), (b.installed || "unknown") + " (" + sourceLabel(b.source) + ")");
          setText(panels.main.querySelector('[data-bf="latest"]'), (b.latest || "-") + (b.latest && b.latest_via === "mirror" ? " · via mirror" : ""));
          setText(panels.main.querySelector('[data-bf="state"]'), b.state || "-");
          setText(panels.main.querySelector('[data-bf="checked_at"]'), formatTs(b.checked_at));
          updatePanelProgress(panels.main.querySelector('[data-bf="progress"]'), b);
          var noteEl = panels.main.querySelector('[data-bf="note"]');
          if (noteEl) {
            noteEl.hidden = !b.note;
            setText(noteEl, b.note || "");
          }
        }
        if (panels.gear) {
          var actSlot = panels.gear.querySelector('[data-bf="actions"]');
          var actSig = [b.source, b.updatable, b.latest, b.installed, b.state, b.can_revert].join("|");
          if (actSlot && actSlot.dataset.sig !== actSig) {
            actSlot.innerHTML = renderActions(b);
            actSlot.dataset.sig = actSig;
          }
          var restartWrap = panels.gear.querySelector('[data-backend-restart="' + b.name + '"]');
          if (restartWrap) restartWrap.hidden = b.state !== "pending_restart";
        }
      });

      if (actionsVal) setText(actionsVal, anyPending ? "restart pending" : "check now");

      if (notesSlot) {
        var notesHtml = list.filter(function (b) { return b.note; }).map(function (b) {
          return '<p class="ed-hint">' + esc(label(b.name)) + ": " + esc(b.note) + "</p>";
        }).join("");
        if (notesSlot.dataset.sig !== notesHtml) {
          notesSlot.innerHTML = notesHtml;
          notesSlot.dataset.sig = notesHtml;
        }
      }
    }

    lastBusy = anyFast;
  }

  function schedule(delay) {
    clearTimeout(timer);
    if (document.hidden) return;
    timer = setTimeout(poll, delay);
  }

  function poll() {
    if (document.hidden || inFlight) return;
    inFlight = true;
    fetch(url, { headers: { Accept: "application/json" }, credentials: "same-origin" })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (data) { if (data) applyData(data); })
      .catch(function () { /* transient network error; retry on schedule */ })
      .finally(function () {
        inFlight = false;
        schedule(lastBusy || lastDown ? FAST_MS : IDLE_MS);
      });
  }

  // Seed initial state from server-rendered rows so first-paint busy rows poll fast.
  section.querySelectorAll(".srow[data-backend]").forEach(function (row) {
    var name = row.dataset.backend;
    var state = row.dataset.state || "idle";
    prevState[name] = state;
    if (state === "updating" || state === "pending_restart") wasUpdating[name] = true;
    if (isPollFast(state)) lastBusy = true;
  });

  document.addEventListener("visibilitychange", function () {
    if (document.hidden) {
      clearTimeout(timer);
    } else {
      poll();
    }
  });

  schedule(lastBusy ? FAST_MS : IDLE_MS);
})();
