/**
 * Browser-independent submission logic for the shortening form, shared by
 * `app.js` in the browser and the node:test suite offline. Nothing here
 * touches the DOM.
 */

/** Requests time out after this long by default (probes may take seconds). */
export const MIN_TIMEOUT_MS = 15_000;

/** The API accepts URL strings of at most this many characters. */
export const MAX_URL_LENGTH = 4096;

/** Short codes are exactly 8 ASCII alphanumerics, per the spec. */
const CODE_RE = /^[A-Za-z0-9]{8}$/;

/** Outcome of a clipboard write attempt. */
export const COPY_COPIED = "copied";
export const COPY_DENIED = "denied";
export const COPY_UNAVAILABLE = "unavailable";

/**
 * @param {unknown} code
 * @returns {code is string}
 */
export function isValidCode(code) {
  return typeof code === "string" && CODE_RE.test(code);
}

/**
 * Derives the API origin from the site's public origin by prefixing the
 * hostname with `api.`, keeping the protocol and any explicit port.
 * @param {string} siteOrigin
 * @returns {string}
 */
export function apiOriginFromSite(siteOrigin) {
  const url = new URL(siteOrigin);
  url.hostname = `api.${url.hostname}`;
  return url.origin;
}

/** Error carrying the HTTP status (when there was a response) for callers. */
export class ShortenError extends Error {
  /**
   * @param {string} message
   * @param {{ status?: number, cause?: unknown }} [options]
   */
  constructor(message, options) {
    super(message, options);
    this.name = "ShortenError";
    this.status = options?.status;
  }
}

/** Minimal response shape the submission logic needs. */
/** @typedef {{ ok: boolean, status: number, json: () => Promise<unknown> }} ShortenResponse */
/**
 * @typedef {(url: string, init: {
 *   method: string,
 *   headers: Record<string, string>,
 *   body: string,
 *   signal: AbortSignal,
 * }) => Promise<ShortenResponse>} FetchLike
 */
/**
 * @typedef {object} CreateShortLinkDeps
 * @property {FetchLike} fetchImpl
 * @property {string} siteOrigin Public origin short links are shared on; the
 *   API request goes to its `api.`-prefixed origin.
 * @property {number} [timeoutMs]
 * @property {(timeoutMs: number) => AbortSignal} [makeTimeoutSignal]
 */
/**
 * POSTs `{"url": ...}` to the API root and validates the returned code. The
 * short link is built on the public site origin, not the API origin.
 * @param {string} url
 * @param {CreateShortLinkDeps} deps
 * @returns {Promise<{ code: string, link: string }>}
 */
export async function createShortLink(url, deps) {
  const {
    fetchImpl,
    siteOrigin,
    timeoutMs = MIN_TIMEOUT_MS,
    makeTimeoutSignal = (ms) => AbortSignal.timeout(ms),
  } = deps;
  const site = new URL(siteOrigin);
  const apiOrigin = apiOriginFromSite(siteOrigin);
  const signal = makeTimeoutSignal(timeoutMs);
  let response;
  try {
    response = await fetchImpl(`${apiOrigin}/`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ url }),
      signal,
    });
  } catch (cause) {
    if (signal.aborted) {
      throw new ShortenError("The request timed out. Please try again.", {
        cause,
      });
    }
    throw new ShortenError(
      "Could not reach the shortening service. Check your connection and try again.",
      { cause },
    );
  }
  if (response.status === 422) {
    throw new ShortenError(
      "That URL was rejected. Enter a valid http(s) URL or site address.",
      { status: response.status },
    );
  }
  if (!response.ok) {
    throw new ShortenError(
      `Unexpected error from the service (${response.status}). Please try again.`,
      { status: response.status },
    );
  }
  let data;
  try {
    data = await response.json();
  } catch (cause) {
    throw new ShortenError("The service returned an unexpected response.", {
      cause,
    });
  }
  const record =
    data !== null && typeof data === "object"
      ? /** @type {{ code?: unknown }} */ (data)
      : {};
  const code = record.code;
  if (!isValidCode(code)) {
    throw new ShortenError("The service returned an unexpected response.");
  }
  return { code, link: `${site.origin}/${code}` };
}

/**
 * Copies `text` via the given Clipboard API object, if there is one.
 * @param {string} text
 * @param {{ writeText?: (text: string) => Promise<void> } | null | undefined} clipboard
 * @returns {Promise<"copied" | "denied" | "unavailable">}
 */
export async function copyToClipboard(text, clipboard) {
  if (!clipboard || typeof clipboard.writeText !== "function") {
    return COPY_UNAVAILABLE;
  }
  try {
    await clipboard.writeText(text);
    return COPY_COPIED;
  } catch {
    return COPY_DENIED;
  }
}

/**
 * @typedef {object} SubmitAndCopyDeps
 * @property {FetchLike} fetchImpl
 * @property {string} siteOrigin
 * @property {{ writeText?: (text: string) => Promise<void> } | null | undefined} [clipboard]
 * @property {number} [timeoutMs]
 * @property {(timeoutMs: number) => AbortSignal} [makeTimeoutSignal]
 */
/**
 * @typedef {object} SubmitAndCopyResult
 * @property {string} code
 * @property {string} link
 * @property {Promise<"copied" | "denied" | "unavailable">} copy Resolves with
 *   the outcome of the single automatic copy attempt, started here but not
 *   awaited: a pending clipboard prompt must never delay the result.
 */
/**
 * Creates a short link and starts exactly one automatic copy attempt. Resolves
 * as soon as the link exists; the copy outcome arrives later on the promise.
 * Clipboard failure never discards the link.
 * @param {string} url
 * @param {SubmitAndCopyDeps} deps
 * @returns {Promise<SubmitAndCopyResult>}
 */
export async function submitAndCopy(url, deps) {
  const { code, link } = await createShortLink(url, deps);
  return { code, link, copy: copyToClipboard(link, deps.clipboard) };
}
