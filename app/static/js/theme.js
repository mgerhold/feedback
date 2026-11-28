/* Theme switcher. Loaded in <head> without defer, so the stored theme is applied before the first paint. */
(function () {
  "use strict";
  var KEY = "theme";
  var MODES = ["auto", "light", "dark"];
  var root = document.documentElement;

  function read() {
    try {
      var value = window.localStorage.getItem(KEY);
      return value === "light" || value === "dark" ? value : "auto";
    } catch (error) {
      return "auto";
    }
  }

  function write(mode) {
    try {
      if (mode === "auto") {
        window.localStorage.removeItem(KEY);
      } else {
        window.localStorage.setItem(KEY, mode);
      }
    } catch (error) {
      /* Storage is unavailable: the choice only lasts for this page view. */
    }
  }

  function apply(mode) {
    if (mode === "auto") {
      root.removeAttribute("data-theme");
    } else {
      root.setAttribute("data-theme", mode);
    }
  }

  function update(button, mode) {
    button.setAttribute("data-mode", mode);
    var label = button.getAttribute("data-label-" + mode) || mode;
    button.setAttribute("aria-label", label);
    button.setAttribute("title", label);
  }

  var mode = read();
  apply(mode);

  document.addEventListener("DOMContentLoaded", function () {
    var buttons = document.querySelectorAll("[data-theme-toggle]");
    Array.prototype.forEach.call(buttons, function (button) {
      update(button, mode);
      button.hidden = false;
      button.addEventListener("click", function () {
        mode = MODES[(MODES.indexOf(mode) + 1) % MODES.length];
        apply(mode);
        write(mode);
        Array.prototype.forEach.call(buttons, function (other) {
          update(other, mode);
        });
      });
    });
  });
})();
