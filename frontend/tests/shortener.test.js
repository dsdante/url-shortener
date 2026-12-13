import { test } from "node:test";
import assert from "node:assert/strict";
import { createShortener, deriveApiOrigin } from "../app.js";
import {
  makeDom,
  submitEvent,
  okFetch,
  hangingFetch,
  fakeTimers,
  tick,
  FakeClipboardItem,
  makeClipboard,
} from "./helpers.js";

const API_ORIGIN = "https://api.example.com";
const PAGE_ORIGIN = "https://example.com";

/**
 * @param {Parameters<typeof createShortener>[0]} overrides
 */
function setup(overrides = {}) {
  const { fetch: fetchImpl, ...rest } = overrides;
  const dom = makeDom();
  /** @type {Array<{ url: string, init: Record<string, any> }>} */
  const calls = [];
  const deps = {
    ...dom,
    apiOrigin: API_ORIGIN,
    pageOrigin: PAGE_ORIGIN,
    fetch: (url, init) => {
      calls.push({ url, init });
      return (
        fetchImpl ??
        (async () => ({
          ok: true,
          status: 201,
          json: async () => ({ code: "AbCd1234" }),
        }))
      )(url, init);
    },
    setTimeout: globalThis.setTimeout,
    clearTimeout: globalThis.clearTimeout,
    ClipboardItem: FakeClipboardItem,
    ...rest,
  };
  const app = createShortener(deps);
  return { dom, calls, deps, app };
}

test("deriveApiOrigin puts the API on the api. subdomain of the same host", () => {
  const apiOrigin = deriveApiOrigin({
    hostname: "example.com",
    origin: "https://example.com",
  });
  assert.equal(apiOrigin, "https://api.example.com");
});

test("schemeless input is POSTed as typed and the result link is shown", async () => {
  const { dom, calls, app } = setup({ fetch: okFetch("Xy9Zk2Pq") });
  dom.input.value = "  example.com/path?x=1  ";
  await app.submit(submitEvent());

  assert.equal(calls.length, 1);
  assert.equal(calls[0].url, `${API_ORIGIN}/`);
  assert.equal(calls[0].init.method, "POST");
  assert.equal(calls[0].init.headers["Content-Type"], "application/json");
  assert.deepEqual(JSON.parse(calls[0].init.body), {
    url: "example.com/path?x=1",
  });
  assert.equal(dom.resultEl.hidden, false);
  assert.equal(dom.linkEl.href, `${PAGE_ORIGIN}/Xy9Zk2Pq`);
  assert.equal(dom.linkEl.textContent, `${PAGE_ORIGIN}/Xy9Zk2Pq`);
  assert.equal(dom.errorEl.hidden, true);
  assert.equal(dom.submitButton.disabled, false);
});

test("empty input is rejected without any request", async () => {
  const { dom, calls, app } = setup();
  dom.input.value = "   ";
  await app.submit(submitEvent());
  assert.equal(calls.length, 0);
  assert.equal(dom.errorEl.hidden, false);
  assert.match(dom.errorEl.textContent, /enter a url/i);
});

test("pending state disables submit and announces progress", async () => {
  let release;
  const gate = new Promise((resolve) => {
    release = resolve;
  });
  const { dom, app } = setup({
    fetch: async () => {
      await gate;
      return {
        ok: true,
        status: 201,
        json: async () => ({ code: "AbCd1234" }),
      };
    },
  });
  dom.input.value = "example.com";
  const submitting = app.submit(submitEvent());
  assert.equal(dom.submitButton.disabled, true);
  assert.match(dom.statusEl.textContent, /shortening/i);
  release();
  await submitting;
  assert.equal(dom.submitButton.disabled, false);
});

test("duplicate submissions are blocked while a request is pending", async () => {
  let release;
  const gate = new Promise((resolve) => {
    release = resolve;
  });
  const { dom, calls, app } = setup({
    fetch: async () => {
      await gate;
      return {
        ok: true,
        status: 201,
        json: async () => ({ code: "AbCd1234" }),
      };
    },
  });
  dom.input.value = "example.com";
  const first = app.submit(submitEvent());
  const second = app.submit(submitEvent());
  release();
  await Promise.all([first, second]);
  assert.equal(calls.length, 1);
});

test("automatic copy resolves the clipboard payload with the short URL", async () => {
  const clip = makeClipboard({ withWrite: true });
  const { dom, app } = setup({
    fetch: okFetch("AbCd1234"),
    clipboard: clip.clipboard,
  });
  dom.input.value = "example.com";
  await app.submit(submitEvent());
  await tick();
  assert.equal(clip.copiedText(), `${PAGE_ORIGIN}/AbCd1234`);
  assert.match(dom.statusEl.textContent, /copied/i);
});

test("clipboard.write is called synchronously during submit, before the result exists", async () => {
  const clip = makeClipboard({ withWrite: true });
  let release;
  const gate = new Promise((resolve) => {
    release = resolve;
  });
  const { dom, app } = setup({
    fetch: async () => {
      await gate;
      return {
        ok: true,
        status: 201,
        json: async () => ({ code: "AbCd1234" }),
      };
    },
    clipboard: clip.clipboard,
  });
  dom.input.value = "example.com";
  const submitting = app.submit(submitEvent());
  // The write call must already be recorded while the request is still open.
  assert.equal(clip.writeCalls.length, 1);
  assert.equal(clip.copiedText(), "");
  release();
  await submitting;
  await tick();
  assert.equal(clip.copiedText(), `${PAGE_ORIGIN}/AbCd1234`);
});

test("falls back to writeText when promise-backed write is unavailable", async () => {
  const clip = makeClipboard({ withWriteText: true });
  const { dom, app } = setup({
    fetch: okFetch("AbCd1234"),
    clipboard: clip.clipboard,
  });
  dom.input.value = "example.com";
  await app.submit(submitEvent());
  await tick();
  assert.deepEqual(clip.writeTextCalls, [`${PAGE_ORIGIN}/AbCd1234`]);
  assert.match(dom.statusEl.textContent, /copied/i);
});

test("rejected clipboard.write falls back to writeText", async () => {
  const clip = makeClipboard({
    withWrite: true,
    withWriteText: true,
    writeRejects: true,
  });
  const { dom, app } = setup({
    fetch: okFetch("AbCd1234"),
    clipboard: clip.clipboard,
  });
  dom.input.value = "example.com";
  await app.submit(submitEvent());
  await tick();
  assert.deepEqual(clip.writeTextCalls, [`${PAGE_ORIGIN}/AbCd1234`]);
  assert.match(dom.statusEl.textContent, /copied/i);
});

test("rejected clipboard writes leave a usable manual fallback message", async () => {
  const clip = makeClipboard({
    withWrite: true,
    withWriteText: true,
    writeRejects: true,
    writeTextRejects: true,
  });
  const { dom, app } = setup({
    fetch: okFetch("AbCd1234"),
    clipboard: clip.clipboard,
  });
  dom.input.value = "example.com";
  await app.submit(submitEvent());
  await tick();
  // The link and Copy button stay visible as the manual fallback.
  assert.equal(dom.resultEl.hidden, false);
  assert.equal(dom.linkEl.href, `${PAGE_ORIGIN}/AbCd1234`);
  assert.match(dom.statusEl.textContent, /copy it manually/i);
  assert.equal(dom.errorEl.hidden, true);
});

test("missing clipboard support leaves a usable manual fallback message", async () => {
  const { dom, app } = setup({ fetch: okFetch("AbCd1234"), clipboard: {} });
  dom.input.value = "example.com";
  await app.submit(submitEvent());
  await tick();
  assert.equal(dom.resultEl.hidden, false);
  assert.match(dom.statusEl.textContent, /copy it manually/i);
});

test("Copy button copies the last short URL via writeText", async () => {
  const clip = makeClipboard({ withWriteText: true });
  const { dom, app } = setup({
    fetch: okFetch("AbCd1234"),
    clipboard: clip.clipboard,
  });
  dom.input.value = "example.com";
  await app.submit(submitEvent());
  clip.writeTextCalls.length = 0;
  await Promise.all(dom.copyButton.dispatch("click"));
  assert.deepEqual(clip.writeTextCalls, [`${PAGE_ORIGIN}/AbCd1234`]);
});

test("HTTP failure shows an error and re-enables submission", async () => {
  const { dom, calls, app } = setup({ fetch: okFetch(undefined, 500) });
  dom.input.value = "example.com";
  await app.submit(submitEvent());
  assert.equal(dom.errorEl.hidden, false);
  assert.match(dom.errorEl.textContent, /500/);
  assert.equal(dom.resultEl.hidden, true);
  assert.equal(dom.submitButton.disabled, false);
  // A second attempt is allowed and succeeds.
  const second = setup({ fetch: okFetch("AbCd1234") });
  second.dom.input.value = "example.com";
  await second.app.submit(submitEvent());
  assert.equal(calls.length, 1);
  assert.equal(second.calls.length, 1);
});

test("malformed response codes are rejected", async () => {
  for (const body of [{ code: "nope" }, { code: "TOOLONGCODE1" }, {}, null]) {
    const { dom, app } = setup({
      fetch: async () => ({
        ok: true,
        status: 201,
        json: async () => body,
      }),
    });
    dom.input.value = "example.com";
    await app.submit(submitEvent());
    assert.equal(
      dom.errorEl.hidden,
      false,
      `expected error for ${JSON.stringify(body)}`,
    );
    assert.match(dom.errorEl.textContent, /unexpected response/i);
    assert.equal(dom.resultEl.hidden, true);
  }
});

test("timeout aborts the request and reports it", async () => {
  const timers = fakeTimers();
  const { dom, app } = setup({
    fetch: hangingFetch(),
    setTimeout: timers.setTimeout,
    clearTimeout: timers.clearTimeout,
    timeoutMs: 10000,
  });
  dom.input.value = "example.com";
  const submitting = app.submit(submitEvent());
  timers.run();
  await submitting;
  assert.equal(dom.errorEl.hidden, false);
  assert.match(dom.errorEl.textContent, /timed out/i);
  assert.equal(dom.submitButton.disabled, false);
});

test("lost network reports a connection error", async () => {
  const { dom, app } = setup({
    fetch: async () => {
      throw new TypeError("fetch failed");
    },
  });
  dom.input.value = "example.com";
  await app.submit(submitEvent());
  assert.equal(dom.errorEl.hidden, false);
  assert.match(dom.errorEl.textContent, /connection/i);
  assert.equal(dom.submitButton.disabled, false);
});

test("422 responses get the static invalid-URL message", async () => {
  const { dom, app } = setup({ fetch: okFetch(undefined, 422) });
  dom.input.value = "example.com";
  await app.submit(submitEvent());
  assert.equal(dom.errorEl.hidden, false);
  assert.equal(dom.errorEl.textContent, "Enter a valid HTTP or HTTPS URL.");
  assert.equal(dom.resultEl.hidden, true);
  assert.equal(dom.submitButton.disabled, false);
});

test("a response that is not valid JSON is malformed, not a network error", async () => {
  const { dom, app } = setup({
    fetch: async () => ({
      ok: true,
      status: 201,
      json: async () => {
        throw new SyntaxError("Unexpected token < in JSON at position 0");
      },
    }),
  });
  dom.input.value = "example.com";
  await app.submit(submitEvent());
  assert.equal(dom.errorEl.hidden, false);
  assert.match(dom.errorEl.textContent, /unexpected response/i);
  assert.doesNotMatch(dom.errorEl.textContent, /connection/i);
});

test("an early clipboard.write rejection plus a failed request leaves no unhandled rejections", async () => {
  /** @type {unknown[]} */
  const seen = [];
  const onUnhandled = (reason) => seen.push(reason);
  process.on("unhandledRejection", onUnhandled);
  try {
    const clip = makeClipboard({ withWrite: true, writeRejects: true });
    const { dom, app } = setup({
      fetch: async () => {
        throw new TypeError("fetch failed");
      },
      clipboard: clip.clipboard,
    });
    dom.input.value = "example.com";
    await app.submit(submitEvent());
    // Let every queued microtask and rejection event run.
    await tick();
    await tick();
    assert.deepEqual(seen, []);
    assert.equal(dom.errorEl.hidden, false);
    assert.match(dom.errorEl.textContent, /connection/i);
  } finally {
    process.off("unhandledRejection", onUnhandled);
  }
});

test("a pending clipboard write never blocks the form", async () => {
  /** @type {Array<() => void>} */
  const releases = [];
  const clipboard = {
    write: () =>
      new Promise((resolve) => {
        releases.push(resolve);
      }),
    writeText: async () => {},
  };
  const { dom, app } = setup({ fetch: okFetch("AbCd1234"), clipboard });
  dom.input.value = "example.com";
  await app.submit(submitEvent());
  // The outcome is rendered even though the clipboard write is still open.
  assert.equal(dom.submitButton.disabled, false);
  assert.equal(dom.resultEl.hidden, false);
  assert.match(dom.statusEl.textContent, /copy button/i);
  // A second submission is accepted while the first write is still pending.
  dom.input.value = "example.org";
  await app.submit(submitEvent());
  assert.equal(dom.submitButton.disabled, false);
  for (const release of releases) {
    release();
  }
  await tick();
});

test("a stale clipboard result cannot clobber a newer submission's status", async () => {
  /** @type {Array<() => void>} */
  const releases = [];
  const clipboard = {
    write: () =>
      new Promise((resolve) => {
        releases.push(resolve);
      }),
  };
  const { dom, app } = setup({ fetch: okFetch("AbCd1234"), clipboard });
  dom.input.value = "example.com";
  await app.submit(submitEvent());
  // Submit again while the first write is still pending.
  dom.input.value = "example.org";
  await app.submit(submitEvent());
  // Resolve the stale first write; its result must be ignored.
  releases[0]();
  await tick();
  assert.match(dom.statusEl.textContent, /copy button/i);
  // Resolve the current write; its result updates the status.
  releases[1]();
  await tick();
  assert.equal(
    dom.statusEl.textContent,
    "Short link ready and copied to the clipboard.",
  );
});

test("submit handler is wired to the form and cancels navigation", async () => {
  const { dom } = setup();
  dom.input.value = "example.com";
  const event = submitEvent();
  await Promise.all(dom.form.dispatch("submit", event));
  assert.equal(event.prevented, true);
});
