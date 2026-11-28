/* Drag and drop reordering for the questionnaire builder. The move buttons keep working without it. */
(function () {
  "use strict";

  var list = document.querySelector("[data-reorder-url]");
  if (!list) {
    return;
  }
  var dragged = null;

  function items() {
    return Array.prototype.slice.call(list.querySelectorAll("[data-element-id]"));
  }

  function clearTargets() {
    list.querySelectorAll(".is-drop-target").forEach(function (item) {
      item.classList.remove("is-drop-target");
    });
  }

  var status = document.querySelector("[data-save-status]");
  var message = status ? status.querySelector("[data-save-message]") : null;
  var time = status ? status.querySelector("[data-save-time]") : null;
  var original = message ? message.textContent : "";

  function setStatus(text, failed) {
    if (!status || !message) {
      return;
    }
    message.textContent = text;
    status.classList.toggle("is-error", !!failed);
  }

  function renumber() {
    var all = items();
    all.forEach(function (item, index) {
      var position = item.querySelector(".element-position");
      if (position) {
        position.textContent = String(index + 1);
      }
      item.querySelectorAll("button[name=direction]").forEach(function (button) {
        button.disabled = button.value === "up" ? index === 0 : index === all.length - 1;
      });
    });
  }

  function save() {
    var body = new URLSearchParams();
    items().forEach(function (item) {
      body.append("order", item.getAttribute("data-element-id"));
    });
    var failed = function () {
      // The page may no longer match the stored order; a reload shows the stored one.
      setStatus(list.getAttribute("data-text-error") || "Error", true);
    };
    setStatus(list.getAttribute("data-text-saving") || "Saving…", false);
    fetch(list.getAttribute("data-reorder-url"), {
      method: "POST",
      headers: {
        "X-CSRF-Token": list.getAttribute("data-csrf-token") || "",
        "Accept": "application/json",
        "Content-Type": "application/x-www-form-urlencoded"
      },
      body: body,
      credentials: "same-origin"
    }).then(function (response) {
      if (!response.ok) {
        failed();
        return null;
      }
      return response.json();
    }).then(function (result) {
      if (!result) {
        return;
      }
      setStatus((list.getAttribute("data-text-saved") || "Saved.") + " " + original, false);
      if (result.saved_at && time) {
        time.textContent = (list.getAttribute("data-text-last-saved") || "").replace("__TIME__", result.saved_at);
      }
      renumber();
    }).catch(failed);
  }

  items().forEach(function (item) {
    var handle = item.querySelector("[data-drag-handle]");
    if (handle) {
      handle.hidden = false;
    }
    item.draggable = true;
    item.addEventListener("dragstart", function (event) {
      dragged = item;
      item.classList.add("is-dragging");
      if (event.dataTransfer) {
        event.dataTransfer.effectAllowed = "move";
        event.dataTransfer.setData("text/plain", item.getAttribute("data-element-id") || "");
      }
    });
    item.addEventListener("dragend", function () {
      item.classList.remove("is-dragging");
      clearTargets();
      dragged = null;
    });
    item.addEventListener("dragover", function (event) {
      if (!dragged || dragged === item) {
        return;
      }
      event.preventDefault();
      clearTargets();
      item.classList.add("is-drop-target");
    });
    item.addEventListener("drop", function (event) {
      if (!dragged || dragged === item) {
        return;
      }
      event.preventDefault();
      var all = items();
      var movesDown = all.indexOf(dragged) < all.indexOf(item);
      list.insertBefore(dragged, movesDown ? item.nextSibling : item);
      clearTargets();
      save();
    });
  });
})();
