import {
  apiOriginFromLocation,
  copyToClipboard,
  COPY_COPIED,
  COPY_DENIED,
  MAX_URL_LENGTH,
  submitAndCopy,
} from "./shorten.js";

const form = element("shorten-form");
const input = /** @type {HTMLInputElement} */ (element("url-input"));
const submitButton = /** @type {HTMLButtonElement} */ (
  element("submit-button")
);
const statusRegion = element("status");
const resultSection = element("result");
const linkOutput = /** @type {HTMLInputElement} */ (element("link-output"));
const copyButton = /** @type {HTMLButtonElement} */ (element("copy-button"));
const copyStatus = element("copy-status");

/**
 * @template {HTMLElement} T
 * @param {string} id
 * @returns {T}
 */
function element(id) {
  const found = document.getElementById(id);
  if (found === null) {
    throw new Error(`Missing required element #${id}`);
  }
  return /** @type {T} */ (found);
}

/** Bumped per submission so late async results from older runs are dropped. */
let generation = 0;
/** Bumped per copy attempt; only the newest attempt may write a message. */
let copySeq = 0;
let currentLink = "";
let submitting = false;

form.addEventListener("submit", (event) => {
  event.preventDefault();
  void submit();
});

copyButton.addEventListener("click", () => {
  applyCopyOutcome(
    generation,
    copyToClipboard(currentLink, navigator.clipboard),
  );
});

/**
 * Starts showing the outcome of one copy attempt once it settles, but only if
 * the submission and the attempt are both still the newest ones. This keeps a
 * late automatic outcome from overriding a manual Copy for the same link.
 * @param {number} run Submission generation this attempt belongs to.
 * @param {Promise<"copied" | "denied" | "unavailable">} copyAttempt
 */
function applyCopyOutcome(run, copyAttempt) {
  const seq = ++copySeq;
  void copyAttempt.then((outcome) => {
    if (run === generation && seq === copySeq) {
      setCopyMessage(outcome);
    }
  });
}

/**
 * @returns {Promise<void>}
 */
async function submit() {
  if (submitting) {
    return;
  }
  const url = input.value.trim();
  if (url.length === 0) {
    showError("Enter a URL to shorten.");
    input.focus();
    return;
  }
  if (url.length > MAX_URL_LENGTH) {
    showError(`URLs must be ${MAX_URL_LENGTH} characters or fewer.`);
    input.focus();
    return;
  }
  const run = ++generation;
  currentLink = "";
  submitting = true;
  submitButton.disabled = true;
  input.setAttribute("aria-invalid", "false");
  resultSection.hidden = true;
  statusRegion.textContent = "Shortening…";
  statusRegion.classList.remove("status-error");
  try {
    const outcome = await submitAndCopy(url, {
      fetchImpl: fetch,
      apiOrigin: apiOriginFromLocation(window.location),
      clipboard: navigator.clipboard,
    });
    if (run !== generation) {
      return;
    }
    currentLink = outcome.link;
    statusRegion.textContent = "";
    showResult();
    // Reveal happened without waiting for the clipboard; its outcome lands
    // separately and may itself be superseded by a manual Copy press.
    applyCopyOutcome(run, outcome.copy);
  } catch (error) {
    if (run !== generation) {
      return;
    }
    showError(
      error instanceof Error && error.message.length > 0
        ? error.message
        : "Something went wrong. Please try again.",
    );
  } finally {
    if (run === generation) {
      submitting = false;
      submitButton.disabled = false;
    }
  }
}

/**
 * @param {string} message
 */
function showError(message) {
  statusRegion.textContent = message;
  statusRegion.classList.add("status-error");
  input.setAttribute("aria-invalid", "true");
}

function showResult() {
  linkOutput.value = currentLink;
  resultSection.hidden = false;
  copyStatus.textContent = "";
  linkOutput.focus();
  linkOutput.select();
}

/**
 * @param {"copied" | "denied" | "unavailable"} outcome
 */
function setCopyMessage(outcome) {
  if (outcome === COPY_COPIED) {
    copyStatus.textContent = "Copied to clipboard.";
  } else if (outcome === COPY_DENIED) {
    copyStatus.textContent =
      "Couldn't copy automatically. Select the link or press Copy to retry.";
  } else {
    copyStatus.textContent =
      "Clipboard is unavailable. Select the link or press Copy to retry.";
  }
}
