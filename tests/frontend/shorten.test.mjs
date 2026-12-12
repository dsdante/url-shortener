import assert from "node:assert/strict";
import test from "node:test";

import {
  apiOriginFromSite,
  COPY_COPIED,
  COPY_DENIED,
  COPY_UNAVAILABLE,
  copyToClipboard,
  createShortLink,
  isValidCode,
  MIN_TIMEOUT_MS,
  ShortenError,
  submitAndCopy,
} from "../../frontend/shorten.js";

/** @typedef {import("../../frontend/shorten.js").FetchLike} FetchLike */
/** @typedef {import("../../frontend/shorten.js").ShortenResponse} ShortenResponse */

const SITE_ORIGIN = "https://example.com";
const API_ORIGIN = "https://api.example.com";

/**
 * @param {number} status
 * @param {unknown} body
 */
function jsonResponse(status, body) {
  return {
    ok: status >= 200 && status < 300,
    status,
    async json() {
      return body;
    },
  };
}

/**
 * Records every call and resolves with `result`, or rejects when `result` is
 * an Error.
 * @param {unknown} result
 * @returns {{ fetchImpl: FetchLike, calls: Array<{ url: string, init: Parameters<FetchLike>[1] }> }}
 */
function fakeFetch(result) {
  /** @type {Array<{ url: string, init: Parameters<FetchLike>[1] }>} */
  const calls = [];
  /** @type {FetchLike} */
  const fetchImpl = async (url, init) => {
    calls.push({ url, init });
    if (result instanceof Error) {
      throw result;
    }
    return /** @type {ShortenResponse} */ (result);
  };
  return { fetchImpl, calls };
}

/**
 * @returns {{ calls: Array<string>, clipboard: { writeText: (text: string) => Promise<void> } }}
 */
function fakeClipboard() {
  /** @type {string[]} */
  const calls = [];
  return {
    calls,
    clipboard: {
      writeText: async (text) => {
        calls.push(text);
      },
    },
  };
}

test("apiOriginFromSite prefixes the hostname with api.", () => {
  assert.equal(
    apiOriginFromSite("https://example.com"),
    "https://api.example.com",
  );
  assert.equal(
    apiOriginFromSite("https://example.com/some/path?q=1"),
    "https://api.example.com",
  );
});

test("apiOriginFromSite preserves the protocol and port", () => {
  assert.equal(
    apiOriginFromSite("http://localhost:8000"),
    "http://api.localhost:8000",
  );
  assert.equal(
    apiOriginFromSite("https://example.com:8443/page"),
    "https://api.example.com:8443",
  );
});

test("isValidCode accepts exactly 8 ASCII alphanumerics", () => {
  assert.ok(isValidCode("AbCd1234"));
  assert.ok(isValidCode("aaaaaaaa"));
  assert.ok(isValidCode("12345678"));
});

test("isValidCode rejects wrong length, non-ASCII, and symbols", () => {
  assert.ok(!isValidCode("AbCd123"));
  assert.ok(!isValidCode("AbCd12345"));
  assert.ok(!isValidCode("AbCd-234"));
  assert.ok(!isValidCode("AbCd_234"));
  assert.ok(!isValidCode("AbCdÉ234"));
  assert.ok(!isValidCode(""));
  assert.ok(!isValidCode(12345678));
  assert.ok(!isValidCode(undefined));
});

test("createShortLink POSTs {url} as JSON to the API root with a timeout signal", async () => {
  const { fetchImpl, calls } = fakeFetch(
    jsonResponse(201, { code: "AbCd1234" }),
  );
  const controller = new AbortController();
  /** @type {number[]} */
  const requestedTimeouts = [];
  const result = await createShortLink("https://example.com/x", {
    fetchImpl,
    siteOrigin: SITE_ORIGIN,
    makeTimeoutSignal: (ms) => {
      requestedTimeouts.push(ms);
      return controller.signal;
    },
  });
  assert.deepEqual(result, {
    code: "AbCd1234",
    link: `${SITE_ORIGIN}/AbCd1234`,
  });
  assert.equal(calls.length, 1);
  const [{ url, init }] = calls;
  assert.equal(url, `${API_ORIGIN}/`);
  assert.equal(init.method, "POST");
  assert.equal(init.body, JSON.stringify({ url: "https://example.com/x" }));
  assert.deepEqual(init.headers, { "Content-Type": "application/json" });
  assert.ok(init.signal instanceof AbortSignal);
  assert.equal(init.signal, controller.signal);
  assert.deepEqual(requestedTimeouts, [MIN_TIMEOUT_MS]);
});

test("the default timeout is at least 15 seconds", () => {
  assert.ok(MIN_TIMEOUT_MS >= 15_000);
});

test("createShortLink surfaces 422 as a readable invalid-URL error", async () => {
  const { fetchImpl } = fakeFetch(
    jsonResponse(422, { detail: "invalid request" }),
  );
  await assert.rejects(
    createShortLink("not a url", { fetchImpl, siteOrigin: SITE_ORIGIN }),
    (/** @type {unknown} */ error) =>
      error instanceof ShortenError &&
      error.status === 422 &&
      /valid/i.test(error.message),
  );
});

test("createShortLink turns other HTTP failures into generic errors", async () => {
  for (const status of [500, 503, 404]) {
    const { fetchImpl } = fakeFetch(jsonResponse(status, { detail: "oops" }));
    await assert.rejects(
      createShortLink("https://example.com", {
        fetchImpl,
        siteOrigin: SITE_ORIGIN,
      }),
      (/** @type {unknown} */ error) =>
        error instanceof ShortenError && error.status === status,
    );
  }
});

test("createShortLink rejects network failures", async () => {
  const { fetchImpl } = fakeFetch(new TypeError("fetch failed"));
  await assert.rejects(
    createShortLink("https://example.com", {
      fetchImpl,
      siteOrigin: SITE_ORIGIN,
    }),
    /could not reach/i,
  );
});

test("createShortLink reports timeouts when the abort signal fires", async () => {
  const abortError = new Error("This operation was aborted");
  abortError.name = "AbortError";
  const { fetchImpl } = fakeFetch(abortError);
  const controller = new AbortController();
  controller.abort();
  await assert.rejects(
    createShortLink("https://example.com", {
      fetchImpl,
      siteOrigin: SITE_ORIGIN,
      makeTimeoutSignal: () => controller.signal,
    }),
    /timed out/i,
  );
});

test("createShortLink rejects untrusted codes before building a link", async () => {
  for (const code of [
    "AbCd123",
    "AbCd12345",
    "AbCd-234",
    "AbCdÉ234",
    "",
    42,
    null,
  ]) {
    const { fetchImpl } = fakeFetch(jsonResponse(201, { code }));
    await assert.rejects(
      createShortLink("https://example.com", {
        fetchImpl,
        siteOrigin: SITE_ORIGIN,
      }),
      ShortenError,
    );
  }
});

test("createShortLink rejects malformed JSON bodies", async () => {
  const fetchImpl = async () => ({
    ok: true,
    status: 201,
    async json() {
      throw new SyntaxError("Unexpected token");
    },
  });
  await assert.rejects(
    createShortLink("https://example.com", {
      fetchImpl,
      siteOrigin: SITE_ORIGIN,
    }),
    /unexpected response/i,
  );
});

test("submitAndCopy copies the generated link exactly once on success", async () => {
  const { fetchImpl, calls } = fakeFetch(
    jsonResponse(201, { code: "AbCd1234" }),
  );
  const { calls: copied, clipboard } = fakeClipboard();
  const result = await submitAndCopy("https://example.com", {
    fetchImpl,
    siteOrigin: SITE_ORIGIN,
    clipboard,
  });
  assert.equal(result.link, `${SITE_ORIGIN}/AbCd1234`);
  assert.equal(await result.copy, COPY_COPIED);
  assert.deepEqual(copied, [`${SITE_ORIGIN}/AbCd1234`]);
  // The submission still goes to the API subdomain, never the site hostname.
  assert.equal(calls[0].url, `${API_ORIGIN}/`);
});

test("custom ports survive on both the API request and the site link", async () => {
  const { fetchImpl, calls } = fakeFetch(
    jsonResponse(201, { code: "AbCd1234" }),
  );
  const { calls: copied, clipboard } = fakeClipboard();
  const result = await submitAndCopy("https://example.com", {
    fetchImpl,
    siteOrigin: "https://example.com:8443",
    clipboard,
  });
  assert.equal(calls[0].url, "https://api.example.com:8443/");
  assert.equal(result.link, "https://example.com:8443/AbCd1234");
  assert.deepEqual(copied, ["https://example.com:8443/AbCd1234"]);
});

test("a pending clipboard prompt does not delay the generated result", async () => {
  const { fetchImpl } = fakeFetch(jsonResponse(201, { code: "AbCd1234" }));
  /** @type {() => void} */
  let releaseGate = () => {};
  const gate = new Promise((resolve) => {
    releaseGate = () => {
      resolve(undefined);
    };
  });
  const clipboard = {
    writeText: () => gate,
  };
  const pending = submitAndCopy("https://example.com", {
    fetchImpl,
    siteOrigin: SITE_ORIGIN,
    clipboard,
  });
  let settled = false;
  const result = pending.then((value) => {
    settled = true;
    return value;
  });
  // Drain microtasks; the result must already be in hand while the clipboard
  // promise is still pending. If submitAndCopy awaited the clipboard, this
  // would hang instead of failing.
  for (let i = 0; i < 20; i++) {
    await Promise.resolve();
  }
  assert.ok(settled, "result resolved before the clipboard settled");
  releaseGate();
  const outcome = await result;
  assert.equal(await outcome.copy, COPY_COPIED);
});

test("clipboard rejection keeps the link usable and reports denial", async () => {
  const { fetchImpl } = fakeFetch(jsonResponse(201, { code: "AbCd1234" }));
  const clipboard = {
    writeText: async () => {
      throw new Error("Permission denied");
    },
  };
  const result = await submitAndCopy("https://example.com", {
    fetchImpl,
    siteOrigin: SITE_ORIGIN,
    clipboard,
  });
  assert.equal(result.link, `${SITE_ORIGIN}/AbCd1234`);
  assert.equal(await result.copy, COPY_DENIED);
});

test("a missing clipboard leaves the link usable and reports unavailability", async () => {
  const { fetchImpl } = fakeFetch(jsonResponse(201, { code: "AbCd1234" }));
  for (const clipboard of [undefined, null, {}]) {
    const result = await submitAndCopy("https://example.com", {
      fetchImpl,
      siteOrigin: SITE_ORIGIN,
      clipboard,
    });
    assert.equal(result.link, `${SITE_ORIGIN}/AbCd1234`);
    assert.equal(await result.copy, COPY_UNAVAILABLE);
  }
});

test("HTTP failures cause no copy attempt", async () => {
  for (const status of [422, 500]) {
    const { fetchImpl } = fakeFetch(jsonResponse(status, {}));
    const { calls, clipboard } = fakeClipboard();
    await assert.rejects(
      submitAndCopy("https://example.com", {
        fetchImpl,
        siteOrigin: SITE_ORIGIN,
        clipboard,
      }),
      ShortenError,
    );
    assert.deepEqual(calls, []);
  }
});

test("network failures cause no copy attempt", async () => {
  const { fetchImpl } = fakeFetch(new TypeError("fetch failed"));
  const { calls, clipboard } = fakeClipboard();
  await assert.rejects(
    submitAndCopy("https://example.com", {
      fetchImpl,
      siteOrigin: SITE_ORIGIN,
      clipboard,
    }),
    ShortenError,
  );
  assert.deepEqual(calls, []);
});

test("copyToClipboard reports outcomes without throwing", async () => {
  assert.equal(
    await copyToClipboard("text", { writeText: async () => {} }),
    "copied",
  );
  assert.equal(
    await copyToClipboard("text", {
      writeText: async () => {
        throw new Error("nope");
      },
    }),
    "denied",
  );
  assert.equal(await copyToClipboard("text", undefined), "unavailable");
});
