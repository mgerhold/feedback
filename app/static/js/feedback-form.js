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

   - "Submit another response" (shared devices): clears the stored state of this event, creates a new id, and
     shows the empty form again.
   - Validation errors that the server rendered are removed from a question as soon as it is answered; the
     error summary follows. Without this script they stay until the form is sent again.

   - Leaving guard: once the participant has changed an answer (or the server re-rendered the form with the
     answers, data-initially-dirty), a beforeunload handler makes the browser ask before the page is left, so
     entered answers are not lost by accident (the page is sent with no-store, so Back would show an empty
     form). It is removed when the form is sent and by "Submit another response". Nothing is stored.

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
  var anotherButton = document.querySelector("[data-submit-another]");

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

  if (anotherButton) {
    anotherButton.addEventListener("click", function () {
      var freshId = randomId() || (idInput ? idInput.value : "");
      if (storage && key) {
        try {
          storage.removeItem(PREFIX + key);
        } catch (error) {
          // Ignored: the new entry below replaces it anyway.
        }
        if (freshId) {
          writeEntry(storage, key, freshId, false);
        }
      }
      form.reset();
      setDirty(false);
      if (idInput && freshId) {
        idInput.value = freshId;
      }
      setButtonsDisabled(false);
      if (notice) {
        notice.hidden = true;
      }
      form.hidden = false;
      var first = form.querySelector("input, textarea");
      if (first) {
        first.focus();
      }
    });
  }

  var summary = document.querySelector("[data-error-summary]");
  if (summary && !form.hidden) {
    summary.focus();
  }

  // Remove the error state of a question once it is answered.
  function removeToken(element, token) {
    var tokens = (element.getAttribute("aria-describedby") || "").split(/\s+/).filter(function (entry) {
      return entry && entry !== token;
    });
    if (tokens.length) {
      element.setAttribute("aria-describedby", tokens.join(" "));
    } else {
      element.removeAttribute("aria-describedby");
    }
  }

  function clearInvalid(container, target) {
    container.classList.remove("q-invalid", "field-invalid");
    var messages = container.querySelectorAll(":scope > .q-error, :scope > .field-error");
    for (var i = 0; i < messages.length; i += 1) {
      var messageId = messages[i].id;
      if (messageId) {
        removeToken(container, messageId);
        removeToken(target, messageId);
      }
      messages[i].parentNode.removeChild(messages[i]);
    }
    var flagged = container.querySelectorAll("[aria-invalid]");
    for (var j = 0; j < flagged.length; j += 1) {
      flagged[j].removeAttribute("aria-invalid");
    }
    container.removeAttribute("aria-invalid");
  }

  function isStillInvalid(anchor) {
    var element = document.getElementById(anchor);
    if (!element) {
      return true;
    }
    if (anchor.indexOf("comment-") === 0) {
      return element.hasAttribute("aria-invalid");
    }
    return element.classList.contains("q-invalid") || element.querySelector(".q-invalid") !== null;
  }

  function updateSummary() {
    var list = document.querySelector(".feedback-error-summary ul");
    if (!list) {
      return;
    }
    var items = list.querySelectorAll("li");
    for (var i = 0; i < items.length; i += 1) {
      var link = items[i].querySelector("a[href^='#']");
      if (link && !isStillInvalid((link.getAttribute("href") || "").slice(1))) {
        list.removeChild(items[i]);
      }
    }
    if (!list.querySelector("li")) {
      var wrapper = list.closest(".feedback-error-summary");
      if (wrapper) {
        wrapper.hidden = true;
      }
    }
  }

  function onAnswer(event) {
    var target = event.target;
    if (!target || !target.closest) {
      return;
    }
    var container = target.closest(".q-invalid, .field-invalid");
    if (container && form.contains(container)) {
      clearInvalid(container, target);
      updateSummary();
    }
  }

  form.addEventListener("change", onAnswer);
  form.addEventListener("input", onAnswer);

  var dirty = false;

  function warnBeforeLeaving(event) {
    event.preventDefault();
    event.returnValue = "";
  }

  function setDirty(value) {
    if (value === dirty) {
      return;
    }
    dirty = value;
    if (value) {
      window.addEventListener("beforeunload", warnBeforeLeaving);
    } else {
      window.removeEventListener("beforeunload", warnBeforeLeaving);
    }
  }

  function markDirty(event) {
    // The submission id field is set by this script, not by the participant.
    if (event.target && event.target.hasAttribute && event.target.hasAttribute("data-submission-id")) {
      return;
    }
    setDirty(true);
  }

  form.addEventListener("input", markDirty);
  form.addEventListener("change", markDirty);
  if (form.hasAttribute("data-initially-dirty") && !form.hidden) {
    setDirty(true);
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
    setDirty(false);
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
    // Restored from the cache after a submit: the answers are still in the form, so guard them again.
    if (event.persisted && submitting) {
      setDirty(true);
    }
    submitting = false;
    setButtonsDisabled(false);
  });
})();
