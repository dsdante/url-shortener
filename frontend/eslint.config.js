import eslint from "@eslint/js";

// Declared by hand to avoid an extra dependency on the `globals` package.
const browserGlobals = {
  window: "readonly",
  document: "readonly",
  navigator: "readonly",
  ClipboardItem: "readonly",
  Blob: "readonly",
  fetch: "readonly",
  AbortController: "readonly",
  DOMException: "readonly",
  setTimeout: "readonly",
  clearTimeout: "readonly",
};

// Node-only globals used by the offline test suite, declared by hand for the
// same reason as the browser globals above.
const nodeTestGlobals = {
  process: "readonly",
  setImmediate: "readonly",
};

export default [
  eslint.configs.recommended,
  {
    files: ["**/*.js"],
    languageOptions: {
      ecmaVersion: 2023,
      sourceType: "module",
      globals: browserGlobals,
    },
  },
  {
    files: ["tests/**/*.js"],
    languageOptions: {
      globals: nodeTestGlobals,
    },
  },
];
