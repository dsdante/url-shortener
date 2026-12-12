import assert from "node:assert/strict";
import { existsSync } from "node:fs";
import test from "node:test";

test("runs on Node 22 or newer", () => {
  const major = Number.parseInt(process.versions.node, 10);
  assert.ok(major >= 22, `expected Node >= 22, got ${process.versions.node}`);
});

test("frontend directory exists", () => {
  assert.ok(existsSync("frontend"), "frontend/ directory is missing");
});
