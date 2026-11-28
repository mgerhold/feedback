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
  list.addEventListener("change", updateCount);
  applyFilter();
  updateCount();
})();
