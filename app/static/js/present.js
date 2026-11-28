/* Presentation view: the Escape key leads back to the event, like the "Back to event" link. */
(function () {
  "use strict";

  var link = document.querySelector("[data-present-back]");
  if (!link) {
    return;
  }
  document.addEventListener("keydown", function (event) {
    if (event.key === "Escape") {
      window.location.href = link.getAttribute("href");
    }
  });
})();
