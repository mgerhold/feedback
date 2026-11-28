/* Adds and removes the rows of repeatable groups in question forms. The forms also work without this script. */
(function () {
  "use strict";

  function rowCount(group) {
    return group.querySelectorAll("[data-repeat-row]").length;
  }

  function update(group) {
    var max = parseInt(group.getAttribute("data-max-rows"), 10) || 30;
    var add = group.querySelector("[data-repeat-add]");
    if (add) {
      add.hidden = false;
      add.disabled = rowCount(group) >= max;
    }
    group.querySelectorAll("[data-repeat-remove]").forEach(function (button) {
      button.hidden = false;
    });
  }

  function addRow(group) {
    var template = group.querySelector("template[data-repeat-template]");
    var list = group.querySelector("[data-repeat-rows]");
    if (!template || !list) {
      return;
    }
    list.appendChild(template.content.cloneNode(true));
    update(group);
    var inputs = list.querySelectorAll("[data-repeat-row]:last-child input:not([type=hidden])");
    if (inputs.length > 0) {
      inputs[0].focus();
    }
  }

  document.querySelectorAll("[data-repeat-group]").forEach(function (group) {
    update(group);
    group.addEventListener("click", function (event) {
      var target = event.target;
      if (!(target instanceof Element)) {
        return;
      }
      if (target.closest("[data-repeat-add]")) {
        addRow(group);
      } else if (target.closest("[data-repeat-remove]")) {
        var row = target.closest("[data-repeat-row]");
        if (row) {
          row.remove();
          update(group);
        }
      }
    });
  });
})();
