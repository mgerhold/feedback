/* Library picker on the "Add element" page: filters the question list while typing and counts the selection.
   Without this script the filter form reloads the page and the checkboxes still work. */
(function () {
  "use strict";

  var form = document.querySelector("[data-picker-filter]");
  var list = document.querySelector("[data-picker-list]");
  if (!form || !list) {
    return;
  }
  var search = form.querySelector("input[name=q]");
  var type = form.querySelector("select[name=type]");
  var empty = document.querySelector("[data-picker-empty]");
  var button = document.querySelector("[data-bulk-submit]");
  var rows = Array.prototype.slice.call(list.querySelectorAll("[data-picker-row]"));
  var timer = null;

  var filterButton = form.querySelector("[data-picker-filter-button]");
  if (filterButton) {
    filterButton.hidden = true;
  }

  function applyFilter() {
    var needle = (search ? search.value : "").trim().toLowerCase();
    var wanted = type ? type.value : "";
    var visible = 0;
    rows.forEach(function (row) {
      var matches = (!wanted || row.getAttribute("data-type") === wanted) &&
        (!needle || (row.getAttribute("data-search") || "").indexOf(needle) !== -1);
      row.hidden = !matches;
      if (matches) {
        visible += 1;
      }
    });
    if (empty) {
      empty.hidden = visible > 0;
    }
  }

  function updateCount() {
    if (!button) {
      return;
    }
    var count = list.querySelectorAll("input[type=checkbox]:checked").length;
    button.textContent = (button.getAttribute("data-label-template") || "").replace("__COUNT__", String(count));
    button.disabled = count === 0;
  }

  function schedule() {
    window.clearTimeout(timer);
    timer = window.setTimeout(applyFilter, 120);
  }

  if (search) {
    search.addEventListener("input", schedule);
  }
  if (type) {
    type.addEventListener("change", applyFilter);
  }
  form.addEventListener("submit", function (event) {
    event.preventDefault();
    applyFilter();
  });
  var live = document.querySelector("[data-picker-live]");
  var savedTime = document.querySelector("[data-save-time]");
  var pending = false;

  function showStatus(form, text, failed) {
    var scope = form.closest("[data-picker-row]") || form;
    var holder = scope.querySelector("[data-row-status]");
    if (holder) {
      holder.textContent = text;
      holder.classList.toggle("is-error", !!failed);
      holder.hidden = !text;
    }
    if (live) {
      live.textContent = text;
    }
  }

  function markAdded(keys) {
    rows.forEach(function (row) {
      var box = row.querySelector("input[type=checkbox]");
      if (!box || keys.indexOf(box.value) === -1) {
        return;
      }
      var kind = row.querySelector(".element-kind");
      if (kind && !kind.querySelector(".added-mark")) {
        kind.appendChild(document.createTextNode(" \u00b7 "));
        var mark = document.createElement("strong");
        mark.className = "added-mark";
        mark.textContent = list.getAttribute("data-text-added") || "";
        kind.appendChild(mark);
      }
      var add = row.querySelector("form[data-picker-add] button");
      if (add) {
        add.textContent = list.getAttribute("data-text-add-again") || add.textContent;
      }
    });
  }

  function submitInPlace(event) {
    var addForm = event.target;
    event.preventDefault();
    if (pending) {
      return;
    }
    var bulk = addForm.hasAttribute("id");
    var body = new URLSearchParams();
    new FormData(addForm).forEach(function (value, name) {
      body.append(name, String(value));
    });
    if (bulk) {
      // The checkboxes sit outside the form and belong to it through the form attribute.
      list.querySelectorAll("input[type=checkbox]:checked").forEach(function (box) {
        if (!body.has("key", box.value)) {
          body.append("key", box.value);
        }
      });
    }
    var token = body.get("csrf_token") || "";
    var failed = function (text) {
      showStatus(addForm, text || list.getAttribute("data-text-error") || "Error", true);
    };
    pending = true;
    showStatus(addForm, list.getAttribute("data-text-saving") || "", false);
    fetch(addForm.getAttribute("action"), {
      method: "POST",
      headers: {
        "Accept": "application/json",
        "Content-Type": "application/x-www-form-urlencoded",
        "X-CSRF-Token": token
      },
      body: body.toString(),
      credentials: "same-origin"
    }).then(function (response) {
      var type = response.headers.get("content-type") || "";
      if (type.indexOf("application/json") === -1) {
        throw new Error("unexpected response");
      }
      return response.json().then(function (data) {
        return { ok: response.ok && data.ok, data: data };
      });
    }).then(function (result) {
      pending = false;
      if (!result.ok) {
        failed(result.data && result.data.message);
        return;
      }
      markAdded(result.data.keys || []);
      list.querySelectorAll("input[type=checkbox]:checked").forEach(function (box) {
        box.checked = false;
      });
      updateCount();
      showStatus(addForm, result.data.message || "", false);
      if (bulk) {
        // The form is at the top of the page: say it where the administrator is looking, too.
        var last = list.querySelector("#lib-" + CSS.escape(String(body.getAll("key").pop() || "")));
        if (last) {
          showStatus(last, result.data.message || "", false);
        }
      }
      if (savedTime && result.data.saved_at) {
        savedTime.textContent = (list.getAttribute("data-text-last-saved") || "").replace("__TIME__", result.data.saved_at);
      }
    }).catch(function () {
      pending = false;
      failed();
    });
  }

  document.querySelectorAll("form[data-picker-add]").forEach(function (addForm) {
    addForm.addEventListener("submit", submitInPlace);
  });
  list.addEventListener("change", updateCount);
  applyFilter();
  updateCount();
})();
