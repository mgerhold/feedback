/* Public feedback form: anonymous duplicate prevention (best effort) and a guard against double clicks.

   Local storage keeps, per event, only a random submission id and whether the server confirmed it:
     key   "feedback-submission:<data-storage-key>"  (a hash, not the token of the link)
     value {"id": "<random id>", "submitted": true|false}
   Answers are never stored.

   - Form page: reuse the stored id, or create one with crypto.getRandomValues() and store it as not yet
     submitted. It goes into the hidden field, so a retry of the same submission carries the same id and the
     server stores it only once. If the id is marked as submitted, a notice replaces the form.
   - Thank-you page (data-confirmed-submission): the server confirmed the id, so mark it as submitted.
   - Without local storage or this script, the id that the server put into the rendered form is used; retries
     of that page are idempotent, too.

   This prevents accidental duplicates only. Another browser or device, or cleared storage, can submit again. */
(function () {
  "use strict";

  var PREFIX = "feedback-submission:";
  var ID_PATTERN = /^[A-Za-z0-9_-]{16,64}$/;

  function openStorage() {
    try {
      var storage = window.localStorage;
      var probe = PREFIX + "probe";
      storage.setItem(probe, "1");
      storage.removeItem(probe);
      return storage;
    } catch (error) {
      return null;
    }
  }

  function readEntry(storage, key) {
    try {
      var entry = JSON.parse(storage.getItem(PREFIX + key) || "null");
      if (entry && typeof entry.id === "string" && ID_PATTERN.test(entry.id)) {
        return { id: entry.id, submitted: entry.submitted === true };
      }
    } catch (error) {
      // A damaged entry is replaced below.
    }
    return null;
  }

  function writeEntry(storage, key, id, submitted) {
    try {
      storage.setItem(PREFIX + key, JSON.stringify({ id: id, submitted: submitted }));
    } catch (error) {
      // Storage full or blocked: the form still works with the id in the hidden field.
    }
  }

  function randomId() {
    var crypto = window.crypto;
    if (!crypto || typeof crypto.getRandomValues !== "function") {
      return null;
    }
    var bytes = new Uint8Array(16);
    crypto.getRandomValues(bytes);
    var hex = "";
    for (var i = 0; i < bytes.length; i += 1) {
      hex += (bytes[i] < 16 ? "0" : "") + bytes[i].toString(16);
    }
    return hex;
  }

  var storage = openStorage();

  var confirmation = document.querySelector("[data-confirmed-submission]");
  if (confirmation && storage) {
    var confirmedId = confirmation.getAttribute("data-confirmed-submission") || "";
    var confirmedKey = confirmation.getAttribute("data-storage-key");
    if (confirmedKey && ID_PATTERN.test(confirmedId)) {
      writeEntry(storage, confirmedKey, confirmedId, true);
    }
  }

  var form = document.querySelector("form[data-feedback-form]");
  if (!form) {
    return;
  }
  var key = form.getAttribute("data-storage-key");
  var idInput = form.querySelector("input[data-submission-id]");

  var notice = document.querySelector("[data-already-submitted]");

  function showSubmittedNotice() {
    if (notice) {
      notice.hidden = false;
      form.hidden = true;
    }
  }

  if (storage && key && idInput) {
    var entry = readEntry(storage, key);
    if (entry && entry.submitted) {
      showSubmittedNotice();
    } else if (entry) {
      idInput.value = entry.id;
    } else {
      var id = randomId() || idInput.value;
      idInput.value = id;
      writeEntry(storage, key, id, false);
    }
  }

  var summary = document.querySelector("[data-error-summary]");
  if (summary && !form.hidden) {
    summary.focus();
  }

  var buttons = form.querySelectorAll("[data-submit-button]");
  var submitting = false;

  function setButtonsDisabled(disabled) {
    for (var i = 0; i < buttons.length; i += 1) {
      buttons[i].disabled = disabled;
    }
  }

  form.addEventListener("submit", function (event) {
    if (submitting) {
      event.preventDefault();
      return;
    }
    submitting = true;
    // Disabled after the browser has taken the submitter, so the request is still sent once.
    window.setTimeout(function () {
      setButtonsDisabled(true);
    }, 0);
  });

  // Coming back with the back button restores the page from the cache with the buttons disabled.
  // The thank-you page may have marked the id as submitted meanwhile, so read the entry again.
  window.addEventListener("pageshow", function (event) {
    if (event.persisted && storage && key) {
      var current = readEntry(storage, key);
      if (current && current.submitted) {
        showSubmittedNotice();
        return;
      }
    }
    submitting = false;
    setButtonsDisabled(false);
  });
})();
