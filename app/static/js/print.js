/* Print button of the print view: a button with data-print opens the browser's print dialog,
   where the page can also be saved as a PDF. Without this script the button stays hidden. */
(function () {
  "use strict";

  document.querySelectorAll("[data-print]").forEach(function (button) {
    button.hidden = false;
    button.addEventListener("click", function () {
      window.print();
    });
  });
})();
