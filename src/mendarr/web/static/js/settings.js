// Settings row selection, gear options, on/off & check choice sync, dirty status, and mobile detail view.
(function () {
  var split = document.getElementById("settings-split");
  var list = document.getElementById("settings-list");
  var panel = document.getElementById("settings-panel");
  if (!split || !list || !panel) return;

  var PICK_KEY = "mendarr.settings.pick";
  var PENDING_KEY = "mendarr.settings.pending";
  var small = window.matchMedia && window.matchMedia("(max-width:1000px)");
  var titleEl = document.getElementById("panel-title");
  var subEl = document.getElementById("panel-sub");
  var bodyEl = document.getElementById("panel-body");
  var actionsEl = document.getElementById("panel-actions");
  var statusEl = document.getElementById("save-status");
  var saveBtn = document.getElementById("panel-save");

  var flashOk = split.dataset.flashOk || "";
  var flashErr = split.dataset.flashErr || "";
  var serverAnchor = split.dataset.anchor || "";

  var currentRow = "";
  var currentGear = false;
  var dirtyForms = {};

  function readPick() {
    try { return sessionStorage.getItem(PICK_KEY) || ""; } catch (e) { return ""; }
  }

  function writePick(rowId, isGear) {
    try { sessionStorage.setItem(PICK_KEY, (isGear ? "gear:" : "row:") + rowId); } catch (e) {}
  }

  function syncDetail() {
    var detail = Boolean(small && small.matches && location.hash === "#detail");
    document.body.classList.toggle("detail", detail);
    if (detail) { window.scrollTo(0, 0); }
  }

  function setStatus(text, kind) {
    if (!statusEl) return;
    statusEl.textContent = text;
    statusEl.classList.remove("dirty", "ok", "fail");
    if (kind) statusEl.classList.add(kind);
  }

  function updateFooter(btn, isGear) {
    var formId = btn.dataset.form || "";
    var isReadonly = btn.dataset.readonly === "1";
    var noSave = btn.dataset.noSave === "1";
    var showSave = Boolean(formId && !isReadonly && !noSave);
    var isDirty = Boolean(formId && dirtyForms[formId]);

    if (saveBtn) {
      saveBtn.hidden = !showSave;
      saveBtn.setAttribute("form", showSave ? formId : "");
      saveBtn.textContent = btn.dataset.saveLabel || "Save";
      saveBtn.disabled = !isDirty;
      saveBtn.setAttribute("aria-disabled", isDirty ? "false" : "true");
    }

    var hasInlineErr = Boolean(flashErr && panel.querySelector(".pfield:not([hidden]) .ed-error"));
    if (flashErr && hasInlineErr) {
      setStatus("Fix the error above", "fail");
    } else if (isDirty) {
      setStatus("Unsaved changes", "dirty");
    } else if (flashErr) {
      setStatus(flashErr, "fail");
    } else if (flashOk) {
      setStatus(flashOk, "ok");
    } else {
      setStatus("No unsaved changes", "");
    }

    if (statusEl) {
      statusEl.hidden = !showSave && !flashErr && !flashOk;
    }
    if (actionsEl) {
      actionsEl.hidden = !showSave && !flashErr && !flashOk;
    }
  }

  function selectTarget(rowId, isGear, opts) {
    var selector = isGear
      ? '.more[data-gear="' + CSS.escape(rowId) + '"]'
      : '.srow[data-row="' + CSS.escape(rowId) + '"]';
    var btn = list.querySelector(selector);
    if (!btn) return false;

    currentRow = rowId;
    currentGear = Boolean(isGear);

    list.querySelectorAll(".srow[aria-selected]").forEach(function (el) {
      el.setAttribute("aria-selected", !isGear && el === btn ? "true" : "false");
    });
    list.querySelectorAll(".more[aria-pressed]").forEach(function (el) {
      el.setAttribute("aria-pressed", isGear && el === btn ? "true" : "false");
    });

    if (titleEl) {
      titleEl.textContent = btn.dataset.title || "";
      titleEl.title = btn.dataset.title || "";
    }
    if (subEl) {
      var sec = btn.dataset.sec || "";
      subEl.textContent = isGear ? sec + " · More options" : sec;
      subEl.classList.toggle("fail", !isGear && btn.classList.contains("fail"));
    }

    var allFields = panel.querySelectorAll(".pfield");
    allFields.forEach(function (f) {
      var match = isGear ? f.dataset.gear === rowId : f.dataset.row === rowId;
      f.hidden = !match;
    });

    panel.querySelectorAll("form.panel-form").forEach(function (form) {
      var hasVisible = Boolean(form.querySelector(".pfield:not([hidden])"));
      form.hidden = !hasVisible;
    });

    if (bodyEl) bodyEl.scrollTop = 0;
    updateFooter(btn, isGear);
    writePick(rowId, isGear);

    if (opts && opts.openMobile && small && small.matches) {
      if (location.hash !== "#detail") location.hash = "#detail";
      syncDetail();
    }
    return true;
  }

  function markDirty(form) {
    if (!form || !form.id) return;
    dirtyForms[form.id] = true;
    flashOk = "";
    flashErr = "";
    setStatus("Unsaved changes", "dirty");
    if (saveBtn && saveBtn.getAttribute("form") === form.id) {
      saveBtn.disabled = false;
      saveBtn.setAttribute("aria-disabled", "false");
    }
  }

  function savePending(form) {
    if (!form || !form.id) return;
    var values = {};
    form.querySelectorAll("input, select, textarea").forEach(function (el) {
      if (!el.name || el.type === "hidden" || el.type === "password" || el.type === "checkbox" || el.type === "radio") return;
      values[el.name] = el.value;
    });
    try {
      sessionStorage.setItem(PENDING_KEY, JSON.stringify({
        formId: form.id,
        row: currentRow,
        gear: currentGear,
        values: values
      }));
    } catch (e) {}
  }

  function readPending() {
    try {
      var raw = sessionStorage.getItem(PENDING_KEY);
      return raw ? JSON.parse(raw) : null;
    } catch (e) { return null; }
  }

  function clearPending() {
    try { sessionStorage.removeItem(PENDING_KEY); } catch (e) {}
  }

  function clearFieldError(el) {
    if (!el) return;
    el.classList.remove("is-invalid");
    el.removeAttribute("aria-invalid");
    var grp = el.closest(".ed-group") || el.parentElement;
    if (grp) {
      var errEl = grp.querySelector(".ed-error");
      if (errEl) errEl.remove();
    }
  }

  function applyValidationError() {
    if (!flashErr) {
      clearPending();
      return;
    }
    var pending = readPending();
    if (pending && pending.row) {
      selectTarget(pending.row, Boolean(pending.gear), { openMobile: false });
    }
    var visibleField = panel.querySelector(".pfield:not([hidden])");
    if (!visibleField) return;
    var form = visibleField.closest("form.panel-form");
    var firstInput = null;
    if (pending && form && pending.formId === form.id && pending.values) {
      visibleField.querySelectorAll("input, select, textarea").forEach(function (el) {
        if (!el.name || el.type === "hidden" || el.type === "password" || el.type === "checkbox" || el.type === "radio") return;
        if (Object.prototype.hasOwnProperty.call(pending.values, el.name)) {
          el.value = pending.values[el.name];
          updateRowPreview(el);
        }
        if (!firstInput) firstInput = el;
      });
    } else {
      firstInput = visibleField.querySelector(".ed-input, .ed-select, .ed-textarea");
    }
    if (firstInput) {
      firstInput.classList.add("is-invalid");
      firstInput.setAttribute("aria-invalid", "true");
      var grp = firstInput.closest(".ed-group") || firstInput.parentElement;
      if (grp) {
        var existing = grp.querySelector(".ed-error");
        if (existing) existing.remove();
        var msg = document.createElement("p");
        msg.className = "ed-error";
        msg.setAttribute("role", "alert");
        msg.textContent = flashErr;
        firstInput.insertAdjacentElement("afterend", msg);
      }
    }
    if (form && form.id) {
      dirtyForms[form.id] = true;
    }
    var activeBtn = currentGear
      ? list.querySelector('.more[data-gear="' + CSS.escape(currentRow) + '"]')
      : list.querySelector('.srow[data-row="' + CSS.escape(currentRow) + '"]');
    if (activeBtn) updateFooter(activeBtn, currentGear);
    clearPending();
  }

  function updateRowPreview(input) {
    var rowId = input.dataset.syncRow;
    if (rowId) {
      var row = list.querySelector('.srow[data-row="' + CSS.escape(rowId) + '"] .srow-val');
      if (row) {
        var val;
        if (input.type === "checkbox") {
          val = input.checked ? "on" : "off";
        } else if (input.tagName === "SELECT") {
          val = input.value ? input.options[input.selectedIndex].textContent : (input.dataset.syncFallback || "");
        } else {
          val = input.value.trim() || input.dataset.syncFallback || "";
          if (rowId === "hide_unused_days") {
            val = (val === "0" || val === "") ? "off" : val + " days";
          }
        }
        row.textContent = val;
        row.title = val;
      }
    }
    var listRowId = input.dataset.syncList;
    if (listRowId) {
      var form = input.closest("form");
      if (form) {
        var checked = Array.prototype.slice.call(
          form.querySelectorAll('input[type="checkbox"][name="' + CSS.escape(input.name) + '"]:checked')
        ).map(function (cb) { return cb.value; });
        var lrow = list.querySelector('.srow[data-row="' + CSS.escape(listRowId) + '"] .srow-val');
        if (lrow) {
          var text = checked.length ? checked.join(", ") : "none";
          lrow.textContent = text;
          lrow.title = text;
        }
      }
    }
    var countRowId = input.dataset.syncCount;
    if (countRowId) {
      var cform = input.closest("form");
      if (cform) {
        var n = cform.querySelectorAll('input[type="checkbox"][name="' + CSS.escape(input.name) + '"]:checked').length;
        var crow = list.querySelector('.srow[data-row="' + CSS.escape(countRowId) + '"] .srow-val');
        if (crow) crow.textContent = n + " enabled";
      }
    }
  }

  document.addEventListener("click", function (e) {
    if (!e.target || !e.target.closest) return;

    if (e.target.closest(".back")) {
      if (location.hash === "#detail") {
        history.replaceState(null, "", location.pathname + location.search);
      }
      syncDetail();
      return;
    }

    var gearBtn = e.target.closest("#settings-list .more[data-gear]");
    if (gearBtn) {
      selectTarget(gearBtn.dataset.gear, true, { openMobile: true });
      return;
    }

    var rowBtn = e.target.closest("#settings-list .srow[data-row]");
    if (rowBtn) {
      selectTarget(rowBtn.dataset.row, false, { openMobile: true });
      return;
    }

    // Boolean On/Off choice group
    var choiceBtn = e.target.closest("#settings-panel [data-bool-for] button[data-choice]");
    if (choiceBtn) {
      var grp = choiceBtn.closest("[data-bool-for]");
      var fieldName = grp.dataset.boolFor;
      var form = grp.closest("form");
      var cb = form && form.querySelector('input[type="checkbox"][name="' + CSS.escape(fieldName) + '"]');
      if (cb) {
        var isOn = choiceBtn.dataset.choice === "on";
        cb.checked = isOn;
        grp.querySelectorAll("button[data-choice]").forEach(function (b) {
          b.setAttribute("aria-pressed", b === choiceBtn ? "true" : "false");
        });
        updateRowPreview(cb);
        markDirty(form);
      }
      return;
    }

    // Single checkbox toggle (e.g. clear_api_key, prerelease_*)
    var toggleBtn = e.target.closest("#settings-panel [data-toggle-for]");
    if (toggleBtn) {
      var btnEl = toggleBtn.tagName === "BUTTON" ? toggleBtn : toggleBtn.querySelector("button");
      var name = toggleBtn.dataset.toggleFor;
      var tform = toggleBtn.closest("form");
      var tcb = tform && tform.querySelector('input[type="checkbox"][name="' + CSS.escape(name) + '"]');
      if (tcb && btnEl) {
        tcb.checked = !tcb.checked;
        btnEl.setAttribute("aria-pressed", tcb.checked ? "true" : "false");
        updateRowPreview(tcb);
        markDirty(tform);
      }
      return;
    }

    // Multi-checkbox toggle (name:value, e.g. manual_notify:discord, events:healed)
    var multiBtn = e.target.closest("#settings-panel button[data-check-toggle]");
    if (multiBtn) {
      var parts = multiBtn.dataset.checkToggle.split(":");
      var mName = parts[0];
      var mVal = parts.slice(1).join(":");
      var mform = multiBtn.closest("form");
      var mcb = mform && mform.querySelector(
        'input[type="checkbox"][name="' + CSS.escape(mName) + '"][value="' + CSS.escape(mVal) + '"]'
      );
      if (mcb) {
        mcb.checked = !mcb.checked;
        multiBtn.setAttribute("aria-pressed", mcb.checked ? "true" : "false");
        updateRowPreview(mcb);
        markDirty(mform);
      }
      return;
    }
  });

  panel.addEventListener("input", function (e) {
    var form = e.target && e.target.closest && e.target.closest("form.panel-form");
    if (!form) return;
    clearFieldError(e.target);
    markDirty(form);
    if (e.target.matches("input, select")) updateRowPreview(e.target);
  });

  panel.addEventListener("submit", function (e) {
    var form = e.target && e.target.closest && e.target.closest("form.panel-form");
    if (form) savePending(form);
  });

  panel.addEventListener("change", function (e) {
    var form = e.target && e.target.closest && e.target.closest("form.panel-form");
    if (!form) return;
    markDirty(form);
    if (e.target.matches("input, select")) {
      updateRowPreview(e.target);
    } else if (e.target && e.target.id === "order-pills") {
      var vals = [];
      for (var n = 1; n <= 3; n++) {
        var inp = form.querySelector('input[name="order_' + n + '"]');
        if (inp && inp.value) vals.push(inp.value === "camoufox" ? "camoucat" : inp.value);
      }
      var boRow = list.querySelector('.srow[data-row="backend_order"] .srow-val');
      if (boRow) {
        var text = vals.join(", ");
        boRow.textContent = text;
        boRow.title = text;
      }
    }
  });

  // Sync LLM connection check result into the row's fail state and panel box
  document.addEventListener("htmx:afterSwap", function (e) {
    var target = e.target;
    if (!target || !target.dataset || !target.dataset.llmCheck) return;
    var name = target.dataset.llmCheck;
    var chip = target.querySelector("[data-check-state]");
    if (!chip) return;
    var state = chip.dataset.checkState || "";
    var code = chip.dataset.checkCode || "";
    var isFail = state !== "ok" && state !== "on" && state !== "active";
    var box = panel.querySelector('[data-llm-check-box="' + CSS.escape(name) + '"]');
    if (box) box.classList.toggle("fail", isFail);
    var row = list.querySelector('[data-llm-row="' + CSS.escape(name) + '"]');
    if (row) {
      row.classList.toggle("fail", isFail);
      var valEl = row.querySelector(".srow-val");
      if (valEl) {
        var parts = valEl.textContent.split(" · ");
        var modelPart = parts[0] || "auto";
        valEl.textContent = modelPart + " · " + (isFail ? code : "ok");
        valEl.title = valEl.textContent;
      }
    }
    if (currentRow === "llm_" + name && !currentGear && subEl) {
      subEl.classList.toggle("fail", isFail);
    }
  });

  // Re-expose selection helper for backends.js if a new backend row is dynamically inserted
  window.mendarrSettings = {
    getCurrent: function () { return { row: currentRow, gear: currentGear }; },
    select: selectTarget
  };

  function pickFirstInSection(secId) {
    if (!secId || secId === "detail") return false;
    var sec = document.getElementById(secId);
    if (!sec) return false;
    var stored = readPick();
    if (stored) {
      var isGear = stored.indexOf("gear:") === 0;
      var id = stored.replace(/^(gear|row):/, "");
      var sel = isGear
        ? '.more[data-gear="' + CSS.escape(id) + '"]'
        : '.srow[data-row="' + CSS.escape(id) + '"]';
      if (sec.querySelector(sel) && selectTarget(id, isGear, { openMobile: false })) return true;
    }
    var first = sec.querySelector(".srow[data-row]");
    return first ? selectTarget(first.dataset.row, false, { openMobile: false }) : false;
  }

  function initPick() {
    if (serverAnchor && pickFirstInSection(serverAnchor)) return;
    var hash = location.hash ? location.hash.slice(1) : "";
    if (hash && hash !== "detail" && pickFirstInSection(hash)) return;
    var stored = readPick();
    if (stored) {
      var isGear = stored.indexOf("gear:") === 0;
      var id = stored.replace(/^(gear|row):/, "");
      if (selectTarget(id, isGear, { openMobile: false })) return;
    }
    // Default: Mended window if present, else first row
    if (!selectTarget("mended_window", false, { openMobile: false })) {
      var first = list.querySelector(".srow[data-row]");
      if (first) selectTarget(first.dataset.row, false, { openMobile: false });
    }
  }

  window.addEventListener("hashchange", function () {
    syncDetail();
    var h = location.hash ? location.hash.slice(1) : "";
    if (h && h !== "detail") pickFirstInSection(h);
  });
  if (small && small.addEventListener) small.addEventListener("change", syncDetail);

  initPick();
  applyValidationError();
  syncDetail();
})();
