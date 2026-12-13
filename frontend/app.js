// URL shortener frontend logic.
//
// Everything the browser needs lives in `createShortener`, which takes all of
// its dependencies (elements, fetch, clipboard, timers) as arguments so the
// offline Node test suite can drive it with mocks. The bootstrap at the bottom
// wires it to the real DOM and only runs in a browser.

/** Short codes are exactly 8 ASCII letters and digits (matches the API). */
const CODE_PATTERN = /^[A-Za-z0-9]{8}$/;

/** Upper bound on how long to wait for the API before giving up. */
const DEFAULT_TIMEOUT_MS = 10000;

/**
 * Derive the API origin from the frontend's location. The API is served from
 * the `api.` subdomain of the same hostname; nothing is hardcoded. Creation
 * goes to that API origin; public short links live on the page's own origin
 * (the proxy routes `/{code}` there to the backend).
 *
 * @param {{ hostname: string }} location
 * @returns {string}
 */
export function deriveApiOrigin(location) {
  return `https://api.${location.hostname}`;
}

/**
 * @typedef {Object} ShortenFailure
 * @property {'empty'|'invalid'|'timeout'|'network'|'http'|'malformed'} kind
 * @property {string} message
 */

class ShortenError extends Error {
  /**
   * @param {'empty'|'invalid'|'timeout'|'network'|'http'|'malformed'} kind
   * @param {string} message
   */
  constructor(kind, message) {
    super(message);
    this.kind = kind;
  }
}

/**
 * @typedef {Object} ShortenerDeps
 * @property {HTMLFormElement} form
 * @property {HTMLInputElement} input
 * @property {HTMLButtonElement} submitButton
 * @property {HTMLElement} statusEl polite live region for progress/result text
 * @property {HTMLElement} errorEl alert region for failure text
 * @property {HTMLElement} resultEl wrapper shown after a successful creation
 * @property {HTMLAnchorElement} linkEl clickable short link inside resultEl
 * @property {HTMLButtonElement} copyButton manual copy fallback
 * @property {string} apiOrigin origin the creation POST goes to
 * @property {string} pageOrigin origin of the page itself; public short
 *   links are rendered and copied as `${pageOrigin}/{code}`
 * @property {typeof globalThis.fetch} fetch
 * @property {(callback: () => void, ms: number) => number} setTimeout
 * @property {(handle?: number) => void} clearTimeout
 * @property {{ write?: (items: any[]) => Promise<void>, writeText?: (text: string) => Promise<void> }} [clipboard]
 * @property {new (items: any) => any} [ClipboardItem]
 * @property {number} [timeoutMs]
 */

/**
 * @typedef {Object} AutoCopy
 * @property {'write'|'fallback'} mode
 * @property {(blob: Blob) => void} [resolveBlob]
 * @property {() => void} [fail]
 * @property {Promise<boolean>} [settled] true when `clipboard.write` succeeded
 */

/**
 * @param {ShortenerDeps} deps
 * @returns {{ submit: (event: { preventDefault: () => void }) => Promise<void>, copy: () => Promise<void> }}
 */
export function createShortener(deps) {
  let pending = false;
  /** Incremented per accepted submission; clipboard results from older versions are ignored. */
  let submitVersion = 0;
  /** @type {string} */
  let lastShortUrl = "";

  /**
   * Start the automatic copy attempt. When the promise-backed ClipboardItem
   * form is available, `clipboard.write` must be called synchronously inside
   * the submit event so the browser sees the transient user gesture; the
   * payload resolves later, once the short URL is known. Every rejection is
   * captured here so nothing becomes an unhandled promise.
   *
   * @returns {AutoCopy}
   */
  function startAutoCopy() {
    const clipboard = deps.clipboard;
    if (
      clipboard == null ||
      typeof clipboard.write !== "function" ||
      typeof deps.ClipboardItem !== "function"
    ) {
      return { mode: "fallback" };
    }
    /** @type {(blob: Blob) => void} */
    let resolveBlob = () => {};
    /** @type {(reason: Error) => void} */
    let rejectBlob = () => {};
    const blobPromise = new Promise((resolve, reject) => {
      resolveBlob = resolve;
      rejectBlob = reject;
    });
    // Keep the payload promise handled even if the request fails before
    // anything resolves it.
    blobPromise.catch(() => {});
    /** @type {Promise<boolean>} */
    let settled;
    try {
      // Convert the write's settlement to a boolean immediately, so its
      // rejection can never exist without a handler while the request is
      // still running.
      settled = Promise.resolve(
        clipboard.write([
          new deps.ClipboardItem({ "text/plain": blobPromise }),
        ]),
      ).then(
        () => true,
        () => false,
      );
    } catch {
      // Release the payload the browser never got a chance to consume.
      rejectBlob(new Error("clipboard write unavailable"));
      return { mode: "fallback" };
    }
    return {
      mode: "write",
      resolveBlob,
      fail: () => {
        rejectBlob(new Error("copy cancelled"));
      },
      settled,
    };
  }

  /**
   * Copy via `writeText`, used when the promise-backed write is unavailable or
   * failed. Returns whether the clipboard now holds the text.
   *
   * @param {string} text
   * @returns {Promise<boolean>}
   */
  async function fallbackCopy(text) {
    const clipboard = deps.clipboard;
    if (clipboard != null && typeof clipboard.writeText === "function") {
      try {
        await clipboard.writeText(text);
        return true;
      } catch {
        return false;
      }
    }
    return false;
  }

  /**
   * Finish the automatic copy started at submit time. Never blocks the
   * submit handler: the form is released as soon as the outcome is
   * rendered, and the ready state already announces the manual option
   * while the copy is still in flight. Status updates are skipped once a
   * newer submission owns the UI.
   *
   * @param {AutoCopy} auto
   * @param {string} shortUrl
   * @param {number} version
   */
  function finishAutoCopy(auto, shortUrl, version) {
    /** @returns {boolean} whether this submission is still the latest. */
    const current = () => version === submitVersion;
    /**
     * @param {string} message
     */
    const setStatus = (message) => {
      if (current()) {
        deps.statusEl.textContent = message;
      }
    };
    setStatus("Short link ready. Use the Copy button if it was not copied.");

    /** Retry with `writeText`, then report the outcome. */
    const viaWriteText = () => {
      fallbackCopy(shortUrl).then((copied) => {
        setStatus(
          copied
            ? "Short link ready and copied to the clipboard."
            : "Copying failed. Select the link text and copy it manually.",
        );
      });
    };

    if (auto.mode === "write" && auto.settled != null) {
      auto.resolveBlob?.(new Blob([shortUrl], { type: "text/plain" }));
      auto.settled.then((copied) => {
        if (!current()) {
          return;
        }
        if (copied) {
          setStatus("Short link ready and copied to the clipboard.");
          return;
        }
        viaWriteText();
      });
      return;
    }
    viaWriteText();
  }

  /**
   * POST the URL to the API and validate the response.
   *
   * @param {string} url
   * @returns {Promise<{ code: string, shortUrl: string }>}
   */
  async function shorten(url) {
    const controller = new AbortController();
    let timedOut = false;
    const timer = deps.setTimeout(() => {
      timedOut = true;
      controller.abort();
    }, deps.timeoutMs ?? DEFAULT_TIMEOUT_MS);
    try {
      const response = await deps.fetch(`${deps.apiOrigin}/`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ url }),
        signal: controller.signal,
      });
      if (!response.ok) {
        if (response.status === 422) {
          throw new ShortenError("invalid", "Enter a valid HTTP or HTTPS URL.");
        }
        throw new ShortenError(
          "http",
          `The service responded with status ${response.status}.`,
        );
      }
      let data;
      try {
        data = await response.json();
      } catch {
        throw new ShortenError(
          "malformed",
          "The service sent an unexpected response.",
        );
      }
      const code =
        data != null && typeof data.code === "string" ? data.code : "";
      if (!CODE_PATTERN.test(code)) {
        throw new ShortenError(
          "malformed",
          "The service sent an unexpected response.",
        );
      }
      return { code, shortUrl: `${deps.pageOrigin}/${code}` };
    } catch (error) {
      if (timedOut) {
        throw new ShortenError(
          "timeout",
          "The request timed out. Please try again.",
        );
      }
      if (error instanceof ShortenError) {
        throw error;
      }
      throw new ShortenError(
        "network",
        "Could not reach the service. Check your connection and try again.",
      );
    } finally {
      deps.clearTimeout(timer);
    }
  }

  /**
   * @param {{ preventDefault: () => void }} event
   */
  async function submit(event) {
    event.preventDefault();
    if (pending) {
      return;
    }
    const url = deps.input.value.trim();
    if (!url) {
      deps.statusEl.textContent = "";
      deps.errorEl.textContent = "Enter a URL to shorten.";
      deps.errorEl.hidden = false;
      return;
    }
    pending = true;
    // Every accepted submission starts a new version; clipboard results
    // from older submissions are ignored once this one is current.
    const version = ++submitVersion;
    deps.submitButton.disabled = true;
    deps.errorEl.hidden = true;
    deps.resultEl.hidden = true;
    deps.statusEl.textContent = "Shortening…";

    const auto = startAutoCopy();
    try {
      const { shortUrl } = await shorten(url);
      lastShortUrl = shortUrl;
      deps.linkEl.href = shortUrl;
      deps.linkEl.textContent = shortUrl;
      deps.resultEl.hidden = false;
      finishAutoCopy(auto, shortUrl, version);
    } catch (error) {
      auto.fail?.();
      const message =
        error instanceof ShortenError
          ? error.message
          : "Something went wrong. Please try again.";
      deps.statusEl.textContent = "";
      deps.errorEl.textContent = message;
      deps.errorEl.hidden = false;
    } finally {
      // Release the form as soon as the outcome is rendered; pending
      // clipboard work must never block a new submission.
      pending = false;
      deps.submitButton.disabled = false;
    }
  }

  async function copy() {
    if (!lastShortUrl) {
      return;
    }
    const copied = await fallbackCopy(lastShortUrl);
    deps.statusEl.textContent = copied
      ? "Copied to the clipboard."
      : "Copying failed. Select the link text and copy it manually.";
  }

  deps.form.addEventListener("submit", submit);
  deps.copyButton.addEventListener("click", copy);
  return { submit, copy };
}

// Browser bootstrap: wire the form to the real DOM. Skipped under Node so the
// module can be imported by the offline test suite.
if (typeof window !== "undefined" && typeof document !== "undefined") {
  const apiOrigin = deriveApiOrigin(window.location);
  /**
   * @param {string} id
   * @returns {HTMLElement | null}
   */
  const el = (id) => document.getElementById(id);
  createShortener({
    form: /** @type {HTMLFormElement} */ (el("shorten-form")),
    input: /** @type {HTMLInputElement} */ (el("url")),
    submitButton: /** @type {HTMLButtonElement} */ (el("submit")),
    statusEl: /** @type {HTMLElement} */ (el("status")),
    errorEl: /** @type {HTMLElement} */ (el("error")),
    resultEl: /** @type {HTMLElement} */ (el("result")),
    linkEl: /** @type {HTMLAnchorElement} */ (el("result-link")),
    copyButton: /** @type {HTMLButtonElement} */ (el("copy")),
    apiOrigin,
    pageOrigin: window.location.origin,
    // Native WebIDL methods throw "Illegal invocation" unless they run with
    // the window object as receiver, so bind them to the global before
    // handing them to createShortener.
    fetch: globalThis.fetch.bind(globalThis),
    setTimeout: globalThis.setTimeout.bind(globalThis),
    clearTimeout: globalThis.clearTimeout.bind(globalThis),
    clipboard: navigator.clipboard,
    ClipboardItem: window.ClipboardItem,
  });
}
