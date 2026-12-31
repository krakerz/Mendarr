// Browser backends card (Settings): live progress bar and auto-refresh via GET /ui/settings/backends.json.
(function () {
  var section = document.getElementById("backends");
  if (!section) return;

  var url = section.dataset.backendsUrl || "/ui/settings/backends.json";
  var sprite = section.dataset.sprite || "/ui/static/vendor/lucide/sprite.svg";
  var notice = section.querySelector("[data-worker-notice]");
  var tableSlot = section.querySelector("[data-backends-table-slot]");
  var notesSlot = section.querySelector("[data-backends-notes]");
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

  function icon(name) {
    return '<svg class="icon" aria-hidden="true" focusable="false"><use href="' + esc(sprite) + "#" + esc(name) + '"></use></svg>';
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

  function renderInstalled(b) {
    return esc(b.installed || "unknown") + '<span class="cell-sub">' + esc(sourceLabel(b.source)) + "</span>";
  }

  function renderLatest(b) {
    var html = esc(b.latest || "-");
    if (b.latest && b.latest_via === "mirror") {
      html += '<span class="cell-sub" title="jo-inc/camofox-browser">via mirror</span>';
    }
    return html;
  }

  function renderState(b) {
    var nameLabel = label(b.name);
    if (isBusy(b.state)) {
      var pText = phaseLabel(b.phase);
      if (typeof b.progress === "number" && !isNaN(b.progress)) {
        var pct = Math.max(0, Math.min(100, Math.round(b.progress * 100)));
        var bytesText = formatBytes(b.done_bytes || 0, b.total_bytes || 0, pct);
        return '<div class="backend-progress" data-mode="det">'
          + '<div class="backend-progress-head"><span class="backend-phase">' + esc(pText) + '</span><span class="backend-bytes tnum">' + esc(bytesText) + "</span></div>"
          + '<div class="progress-track" role="progressbar" aria-valuemin="0" aria-valuemax="100" aria-valuenow="' + pct
          + '" aria-label="' + esc(nameLabel + " " + pText) + '" aria-valuetext="' + esc(pText + " " + bytesText) + '">'
          + '<div class="progress-fill" style="width: ' + pct + '%;"></div></div></div>';
      }
      return '<div class="backend-progress" data-mode="indet">'
        + '<div class="backend-progress-head"><span class="backend-phase">' + esc(pText) + "</span></div>"
        + '<div class="progress-track progress-indeterminate" role="progressbar" aria-valuemin="0" aria-valuemax="100"'
        + ' aria-label="' + esc(nameLabel + " " + pText) + '" aria-valuetext="' + esc(pText) + '">'
        + '<div class="progress-fill"></div></div></div>';
    }
    if (b.state === "failed") {
      return '<span class="backend-failed">failed: ' + esc(b.error || "") + "</span>";
    }
    if (b.state === "pending_restart") {
      return '<span class="badge badge-pending">Restarting worker to load it</span>';
    }
    if (b.state === "idle") {
      if (b.error) return '<span class="backend-failed">' + esc(b.error) + "</span>";
      if (updatedNotice[b.name]) {
        return '<span class="badge badge-ok">Updated to ' + esc(updatedNotice[b.name].version) + "</span>";
      }
      return '<span class="muted">-</span>';
    }
    return esc(b.state || "-");
  }

  function renderActions(b) {
    var busy = isBusy(b.state);
    var blocked = busy || b.state === "pending_restart";
    var parts = ['<div class="btn-row">'];
    if (b.source === "custom") {
      parts.push('<span class="muted" style="font-size: 0.8125rem;">custom mount</span>');
    } else {
      var isMissing = b.source === "missing";
      var canAct = isMissing
        ? Boolean(b.updatable && !blocked)
        : Boolean(b.updatable && b.latest && b.latest !== b.installed && !blocked);
      parts.push('<form method="post" action="/ui/settings/backends/' + esc(b.name) + '/update">' + csrfField()
        + '<button class="btn btn-sm"' + (canAct ? "" : " disabled") + ">" + icon("circle-arrow-up") + (isMissing ? " Install" : " Update") + "</button></form>");
    }
    if (b.can_revert) {
      parts.push('<form method="post" action="/ui/settings/backends/' + esc(b.name) + '/revert">' + csrfField()
        + '<button class="btn btn-sm"' + (busy ? " disabled" : "") + ">Revert</button></form>");
    }
    parts.push("</div>");
    return parts.join("");
  }

  function buildRestartRow(name) {
    var tr = document.createElement("tr");
    tr.className = "backend-restart-row";
    tr.dataset.backendRestart = name;
    tr.innerHTML = '<td colspan="7"><div class="row" style="justify-content: space-between;">'
      + '<span class="muted" style="font-size: 0.8125rem;">The worker restarts to load the new ' + esc(label(name)) + ' build; it waits until no session or manual solve is open.</span>'
      + '<form method="post" action="/ui/settings/backends/restart">' + csrfField()
      + '<button class="btn btn-sm btn-danger">' + icon("refresh-cw") + " Restart now (closes open sessions)</button></form>"
      + "</div></td>";
    var form = tr.querySelector("form");
    if (form) {
      form.addEventListener("submit", function (e) {
        if (!window.confirm("Restart the worker now? Open sessions and manual solves are closed.")) {
          e.preventDefault();
        }
      });
    }
    return tr;
  }

  function ensureTable() {
    var tbody = section.querySelector(".backends-table tbody");
    if (tbody) return tbody;
    if (!tableSlot) return null;
    tableSlot.innerHTML = '<div class="table-wrap" style="width: 100%;">'
      + '<table class="data backends-table" style="width: 100%;">'
      + '<thead><tr><th>Backend</th><th>Component</th><th>Installed</th><th>Latest</th><th>State</th><th>Last check</th><th class="num">Actions</th></tr></thead>'
      + "<tbody></tbody></table></div>";
    return tableSlot.querySelector("tbody");
  }

  function ensureRow(tbody, b) {
    var row = tbody.querySelector('tr[data-backend="' + b.name + '"]');
    if (row) return row;
    row = document.createElement("tr");
    row.dataset.backend = b.name;
    row.innerHTML = '<td class="cell-main">' + esc(label(b.name)) + "</td>"
      + '<td data-cell="component"></td>'
      + '<td data-cell="installed"></td>'
      + '<td data-cell="latest"></td>'
      + '<td class="backend-state-cell" data-cell="state"></td>'
      + '<td class="muted nowrap" data-cell="checked_at"></td>'
      + '<td class="actions-cell" data-cell="actions"></td>';
    tbody.appendChild(row);
    return row;
  }

  function updateStateCell(cell, b) {
    // Update determinate progress bar in place so CSS width transitions smoothly.
    if (isBusy(b.state) && typeof b.progress === "number" && !isNaN(b.progress)) {
      var existing = cell.querySelector('.backend-progress[data-mode="det"]');
      if (existing) {
        var pct = Math.max(0, Math.min(100, Math.round(b.progress * 100)));
        var pText = phaseLabel(b.phase);
        var bytesText = formatBytes(b.done_bytes || 0, b.total_bytes || 0, pct);
        var phaseEl = existing.querySelector(".backend-phase");
        var bytesEl = existing.querySelector(".backend-bytes");
        var track = existing.querySelector(".progress-track");
        var fill = existing.querySelector(".progress-fill");
        if (phaseEl && phaseEl.textContent !== pText) phaseEl.textContent = pText;
        if (bytesEl && bytesEl.textContent !== bytesText) bytesEl.textContent = bytesText;
        if (track) {
          track.setAttribute("aria-valuenow", String(pct));
          track.setAttribute("aria-label", label(b.name) + " " + pText);
          track.setAttribute("aria-valuetext", pText + " " + bytesText);
        }
        if (fill) fill.style.width = pct + "%";
        cell.dataset.stateSig = "det|" + b.state + "|" + pText + "|" + pct + "|" + bytesText;
        return;
      }
    }
    var bannerVer = updatedNotice[b.name] ? updatedNotice[b.name].version : "";
    var sig = b.state + "|" + (b.phase || "") + "|" + (b.progress == null ? "null" : b.progress)
      + "|" + (b.done_bytes || 0) + "|" + (b.total_bytes || 0) + "|" + (b.error || "") + "|" + bannerVer;
    if (cell.dataset.stateSig === sig) return;
    cell.innerHTML = renderState(b);
    cell.dataset.stateSig = sig;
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
        var row = section.querySelector('tr[data-backend="' + name + '"]');
        if (row && row.dataset.state === "idle") {
          var cell = row.querySelector('[data-cell="state"]');
          if (cell) {
            cell.innerHTML = '<span class="muted">-</span>';
            cell.dataset.stateSig = "idle||null|0|0||";
          }
        }
      }, UPDATED_FLASH_MS)
    };
  }

  function updateCellHtml(cell, sig, htmlFn) {
    if (!cell || cell.dataset.sig === sig) return;
    cell.innerHTML = htmlFn();
    cell.dataset.sig = sig;
  }

  function applyData(data) {
    var down = data.worker === "down" || data.ok === false;
    lastDown = down;
    if (notice) notice.hidden = !down;

    var list = Array.isArray(data.backends) ? data.backends : [];
    var anyFast = false;

    if (list.length > 0) {
      var tbody = ensureTable();
      if (tbody) {
        list.forEach(function (b) {
          if (isPollFast(b.state)) anyFast = true;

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

          var row = ensureRow(tbody, b);
          row.dataset.state = b.state || "";
          row.dataset.installed = b.installed || "";

          var compCell = row.querySelector('[data-cell="component"]');
          if (compCell) {
            var compText = b.component || "-";
            if (compCell.textContent !== compText) compCell.textContent = compText;
          }
          updateCellHtml(row.querySelector('[data-cell="installed"]'), (b.installed || "") + "|" + (b.source || ""), function () {
            return renderInstalled(b);
          });
          updateCellHtml(row.querySelector('[data-cell="latest"]'), (b.latest || "") + "|" + (b.latest_via || ""), function () {
            return renderLatest(b);
          });
          var stateCell = row.querySelector('[data-cell="state"]');
          if (stateCell) updateStateCell(stateCell, b);

          var tsCell = row.querySelector('[data-cell="checked_at"]');
          if (tsCell) {
            var tsText = formatTs(b.checked_at);
            if (tsCell.textContent !== tsText) tsCell.textContent = tsText;
          }
          var actSig = [b.source, b.updatable, b.latest, b.installed, b.state, b.can_revert].join("|");
          updateCellHtml(row.querySelector('[data-cell="actions"]'), actSig, function () {
            return renderActions(b);
          });

          var restartRow = tbody.querySelector('tr[data-backend-restart="' + b.name + '"]');
          if (b.state === "pending_restart") {
            if (!restartRow) {
              row.insertAdjacentElement("afterend", buildRestartRow(b.name));
            }
          } else if (restartRow) {
            restartRow.remove();
          }
        });
      }

      if (notesSlot) {
        var notesHtml = list.filter(function (b) { return b.note; }).map(function (b) {
          return '<p class="table-note">' + esc(label(b.name)) + ": " + esc(b.note) + "</p>";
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

  // Seed initial state from server-rendered rows so first-paint busy rows poll fast
  // and show "Updated to X" once they finish.
  section.querySelectorAll("tr[data-backend]").forEach(function (row) {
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
