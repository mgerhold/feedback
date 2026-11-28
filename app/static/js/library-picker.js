/* Library picker on the "Add element" page: filters the question list while typing and keeps the selection.
   The row buttons select a question (and remove it from the selection again); "Add selected" posts all of them
   at once. Without this script the filter form reloads the page and each row button adds its question directly. */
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
  var bar = document.querySelector("[data-picker-bar]");
  var submit = bar ? bar.querySelector("[data-bulk-submit]") : null;
  var clear = bar ? bar.querySelector("[data-picker-clear]") : null;
  var keysHolder = bar ? bar.querySelector("[data-picker-keys]") : null;
  var live = document.querySelector("[data-picker-live]");
  var rows = Array.prototype.slice.call(list.querySelectorAll("[data-picker-row]"));
  var selected = {};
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

  function selectedKeys() {
    // In the order of the list, not of the clicks.
    return rows.map(function (row) {
      return row.getAttribute("data-key");
    }).filter(function (key) {
      return selected[key];
    });
  }

  function render(announce) {
    var keys = selectedKeys();
    var count = keys.length;
    rows.forEach(function (row) {
      var on = !!selected[row.getAttribute("data-key")];
      var button = row.querySelector("[data-pick]");
      row.classList.toggle("is-selected", on);
      if (button) {
        button.setAttribute("aria-pressed", on ? "true" : "false");
        button.textContent = button.getAttribute(on ? "data-label-remove" : "data-label-add") || button.textContent;
        button.setAttribute("aria-label", button.getAttribute(on ? "data-aria-remove" : "data-aria-add") || "");
      }
    });
    if (submit) {
      submit.textContent = (submit.getAttribute("data-label-template") || "").replace("__COUNT__", String(count));
      submit.disabled = count === 0;
    }
    if (clear) {
      clear.hidden = count === 0;
    }
    if (live && announce) {
      live.textContent = count === 1
        ? (list.getAttribute("data-text-count-one") || "")
        : (list.getAttribute("data-text-count-many") || "").replace("__COUNT__", String(count));
    }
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

  rows.forEach(function (row) {
    var button = row.querySelector("[data-pick]");
    if (!button) {
      return;
    }
    button.addEventListener("click", function (event) {
      event.preventDefault();
      var key = row.getAttribute("data-key");
      if (selected[key]) {
        delete selected[key];
      } else {
        selected[key] = true;
      }
      render(true);
    });
  });

  if (bar) {
    bar.hidden = false;
    bar.addEventListener("submit", function (event) {
      var keys = selectedKeys();
      if (!keys.length) {
        event.preventDefault();
        return;
      }
      if (keysHolder) {
        keysHolder.textContent = "";
        keys.forEach(function (key) {
          var input = document.createElement("input");
          input.type = "hidden";
          input.name = "key";
          input.value = key;
          keysHolder.appendChild(input);
        });
      }
    });
  }
  if (clear) {
    clear.addEventListener("click", function () {
      selected = {};
      render(true);
    });
  }
  applyFilter();
  render(false);
})();
