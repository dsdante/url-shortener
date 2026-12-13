// Regression test for the browser bootstrap at the bottom of app.js. In a
// real browser the native timer and fetch APIs are WebIDL methods that throw
// "Illegal invocation" unless they run with the window object as their
// receiver. The bootstrap must therefore bind them before handing them to
// `createShortener`. This file installs Window-like test doubles that enforce
// the receiver, imports app.js so the real bootstrap runs, and dispatches a
// form submission. No network, no wall-clock timing.

import { test } from "node:test";
import assert from "node:assert/strict";
import {
  makeDom,
  makeClipboard,
  submitEvent,
  tick,
  FakeClipboardItem,
} from "./helpers.js";

const API_ORIGIN = "https://api.example.com";
const PAGE_ORIGIN = "https://example.com";

/**
 * Window-like timer doubles. Like the native APIs they throw when called
 * without the global (window) as receiver, and they are fully deterministic:
 * scheduled callbacks never run on their own.
 */
function windowLikeTimers() {
  /** @type {Array<() => void>} */
  const scheduled = [];
  /** @type {Array<number>} */
  const cleared = [];
  /**
   * @param {unknown} received
   */
  function requireWindowReceiver(received) {
    if (received !== globalThis) {
      throw new TypeError(
        "Illegal invocation: the native timer requires window as receiver",
      );
    }
  }
  const setTimeout = function (/** @type {() => void} */ callback) {
    requireWindowReceiver(this);
    scheduled.push(callback);
    return scheduled.length;
  };
  const clearTimeout = function (/** @type {number} */ handle) {
    requireWindowReceiver(this);
    cleared.push(handle);
  };
  return { setTimeout, clearTimeout, scheduled, cleared };
}

const dom = makeDom();
/** Element ids as wired by index.html and read by the bootstrap. */
const byId = {
  "shorten-form": dom.form,
  url: dom.input,
  submit: dom.submitButton,
  status: dom.statusEl,
  error: dom.errorEl,
  result: dom.resultEl,
  "result-link": dom.linkEl,
  copy: dom.copyButton,
};

/** @type {Array<{ url: string, init: Record<string, any> }>} */
const fetchCalls = [];
const timers = windowLikeTimers();
const clip = makeClipboard({ withWriteText: true });

// Install the Window-like globals, then import app.js so its browser
// bootstrap runs against these doubles. The test runner gives each test file
// its own process, so mutating the globals here cannot affect other suites.
globalThis.window = globalThis;
Object.defineProperty(globalThis, "location", {
  value: { hostname: "example.com", origin: PAGE_ORIGIN },
  configurable: true,
});
Object.defineProperty(globalThis, "document", {
  value: {
    getElementById: (/** @type {string} */ id) => byId[id] ?? null,
  },
  configurable: true,
});
Object.defineProperty(globalThis, "navigator", {
  value: { clipboard: clip.clipboard },
  configurable: true,
});
globalThis.ClipboardItem = FakeClipboardItem;
const fetchDouble = function (
  /** @type {string} */ url,
  /** @type {Record<string, any>} */ init,
) {
  if (this !== globalThis) {
    throw new TypeError(
      "Illegal invocation: the native fetch requires window as receiver",
    );
  }
  fetchCalls.push({ url, init });
  return Promise.resolve({
    ok: true,
    status: 201,
    json: async () => ({ code: "AbCd1234" }),
  });
};
globalThis.fetch = fetchDouble;
globalThis.setTimeout = timers.setTimeout;
globalThis.clearTimeout = timers.clearTimeout;

await import("../app.js");

test("bootstrap wires the real form and submits with bound Window APIs", async () => {
  dom.input.value = "example.com";
  await Promise.all(dom.form.dispatch("submit", submitEvent()));
  await tick();

  // The POST must have gone out: an unbound native API would have thrown
  // before fetch and rendered the generic error instead.
  // The POST goes to the API origin, while the rendered link and the copied
  // text use the page origin: public short links live on the main domain.
  assert.equal(fetchCalls.length, 1);
  assert.equal(fetchCalls[0].url, `${API_ORIGIN}/`);
  assert.equal(fetchCalls[0].init.method, "POST");
  assert.deepEqual(JSON.parse(fetchCalls[0].init.body), {
    url: "example.com",
  });

  // The result is rendered, and neither error nor generic failure text.
  assert.equal(dom.errorEl.hidden, true);
  assert.equal(dom.errorEl.textContent, "");
  assert.equal(dom.resultEl.hidden, false);
  assert.equal(dom.linkEl.href, `${PAGE_ORIGIN}/AbCd1234`);
  assert.equal(dom.submitButton.disabled, false);

  // Both timers ran with the correct receiver and the request timer was
  // cleared after the response.
  assert.equal(timers.scheduled.length, 1);
  assert.deepEqual(timers.cleared, [1]);

  // The clipboard fallback copied the short URL on the page origin.
  assert.deepEqual(clip.writeTextCalls, [`${PAGE_ORIGIN}/AbCd1234`]);
  assert.match(dom.statusEl.textContent, /copied/i);
});
