// Minimal DOM stand-ins for the offline Node test suite. No real DOM, no
// network, no timers: tests drive `createShortener` through these stubs.

/**
 * @returns {{
 *   form: any,
 *   input: any,
 *   submitButton: any,
 *   statusEl: any,
 *   errorEl: any,
 *   resultEl: any,
 *   linkEl: any,
 *   copyButton: any,
 * }}
 */
export function makeDom() {
  const element = () => ({
    hidden: true,
    textContent: "",
    value: "",
    href: "",
    disabled: false,
    /** @type {Map<string, Array<(event: any) => void>>} */
    listeners: new Map(),
    addEventListener(type, handler) {
      const handlers = this.listeners.get(type) ?? [];
      handlers.push(handler);
      this.listeners.set(type, handlers);
    },
    /**
     * @param {string} type
     * @param {{ preventDefault?: () => void }} [event]
     * @returns {Array<unknown>} whatever the handlers returned (promises included)
     */
    dispatch(type, event = {}) {
      return (this.listeners.get(type) ?? []).map((handler) => handler(event));
    },
  });
  return {
    form: element(),
    input: element(),
    submitButton: element(),
    statusEl: element(),
    errorEl: element(),
    resultEl: element(),
    linkEl: element(),
    copyButton: element(),
  };
}

/** Event stub carrying only what the submit handler uses. */
export function submitEvent() {
  return {
    prevented: false,
    preventDefault() {
      this.prevented = true;
    },
  };
}

/**
 * @param {string} [code]
 * @param {number} [status]
 * @returns {() => Promise<{ ok: boolean, status: number, json: () => Promise<{ code?: string }> }>}
 */
export function okFetch(code = "AbCd1234", status = 201) {
  return async () => ({
    ok: status >= 200 && status < 300,
    status,
    json: async () => ({ code }),
  });
}

/**
 * Fetch stub that never settles until its AbortSignal is aborted.
 * @returns {(url: string, init: { signal: AbortSignal }) => Promise<never>}
 */
export function hangingFetch() {
  return (_url, init) =>
    new Promise((_resolve, reject) => {
      init.signal.addEventListener("abort", () => {
        reject(new DOMException("The operation was aborted.", "AbortError"));
      });
    });
}

/**
 * Yield to the event loop once (a macrotask boundary) so every queued
 * microtask — including clipboard settlements — has run. Deterministic; no
 * wall-clock sleeps.
 *
 * @returns {Promise<void>}
 */
export function tick() {
  return new Promise((resolve) => {
    setImmediate(resolve);
  });
}

/**
 * Deterministic replacement for setTimeout/clearTimeout: callbacks are queued
 * and only run when the test calls `run()`.
 */
export function fakeTimers() {
  /** @type {Array<() => void>} */
  const queued = [];
  return {
    setTimeout(callback) {
      queued.push(callback);
      return queued.length;
    },
    clearTimeout() {},
    run() {
      for (const callback of queued.splice(0)) {
        callback();
      }
    },
  };
}

/** Stand-in for the browser's ClipboardItem. */
export class FakeClipboardItem {
  /** @param {Record<string, unknown>} items */
  constructor(items) {
    this.items = items;
  }
}

/**
 * Clipboard stub recording every call. `write` resolves after the payload
 * promise settles, like the real API.
 *
 * @param {object} [options]
 * @param {boolean} [options.withWrite]
 * @param {boolean} [options.withWriteText]
 * @param {boolean} [options.writeRejects]
 * @param {boolean} [options.writeTextRejects]
 */
export function makeClipboard(options = {}) {
  const {
    withWrite = false,
    withWriteText = false,
    writeRejects = false,
    writeTextRejects = false,
  } = options;
  /** @type {Array<{ items: Array<FakeClipboardItem> }>} */
  const writeCalls = [];
  /** @type {string[]} */
  const writeTextCalls = [];
  /** @type {string[]} */
  const callOrder = [];
  /** @type {string} */
  let copiedText = "";
  const clipboard = {};
  if (withWrite) {
    clipboard.write = async (items) => {
      callOrder.push("write");
      writeCalls.push({ items });
      if (writeRejects) {
        throw new DOMException("Write was blocked.", "NotAllowedError");
      }
      const blob = /** @type {Promise<Blob>} */ (items[0].items["text/plain"]);
      copiedText = await (await blob).text();
      callOrder.push("written");
    };
  }
  if (withWriteText) {
    clipboard.writeText = async (text) => {
      callOrder.push("writeText");
      writeTextCalls.push(text);
      if (writeTextRejects) {
        throw new DOMException("Write was blocked.", "NotAllowedError");
      }
      copiedText = text;
    };
  }
  return {
    clipboard,
    writeCalls,
    writeTextCalls,
    callOrder,
    /** @returns {string} */
    copiedText() {
      return copiedText;
    },
  };
}
