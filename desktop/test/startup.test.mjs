// First-launch and saved-profile startup rules, run under plain Node (no Electron needed): npm test in desktop/.
import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { test } from "node:test";

const require = createRequire(import.meta.url);
const { parseSavedConfig, resolveStartup } = require("../dist/startup.js");

test("fresh profile shows the first-launch chooser once", () => {
  const saved = parseSavedConfig(null);
  assert.equal(saved, null);
  assert.deepEqual(resolveStartup(saved, {}), { action: "choose" });
});

test("corrupt or incomplete config.json is treated as a fresh profile", () => {
  for (const raw of ["", "{not json", "{}", JSON.stringify({ mode: "remote", serverUrl: "http://plain.example.com" }),
                     JSON.stringify({ mode: "remote" }), JSON.stringify({ mode: "unknown" })]) {
    assert.equal(parseSavedConfig(raw), null, raw);
    assert.deepEqual(resolveStartup(parseSavedConfig(raw), {}), { action: "choose" }, raw);
  }
});

test("saved local profile skips the chooser and starts local mode", () => {
  const saved = parseSavedConfig(JSON.stringify({ mode: "local" }));
  assert.deepEqual(saved, { mode: "local" });
  assert.deepEqual(resolveStartup(saved, {}), {
    action: "local",
    config: { mode: "local", serverOnly: false },
  });
});

test("saved remote profile skips the chooser and opens the saved https Team Server", () => {
  const saved = parseSavedConfig(JSON.stringify({ mode: "remote", serverUrl: "https://desk.example.com///" }));
  assert.deepEqual(saved, { mode: "remote", serverUrl: "https://desk.example.com" });
  assert.deepEqual(resolveStartup(saved, {}), {
    action: "remote",
    config: { mode: "remote", serverUrl: "https://desk.example.com", serverOnly: false },
  });
});

test("server-only and defaultServer editions keep skipping the chooser", () => {
  const cloudEdition = { defaultServer: "https://desk.ofintech.ai", serverOnly: true };
  assert.deepEqual(resolveStartup(null, cloudEdition), {
    action: "remote",
    config: { mode: "remote", serverUrl: "https://desk.ofintech.ai", serverOnly: true },
  });
  // Even if a local config somehow existed, a server-only build never enters local mode.
  assert.deepEqual(resolveStartup({ mode: "local" }, cloudEdition), {
    action: "remote",
    config: { mode: "remote", serverUrl: "https://desk.ofintech.ai", serverOnly: true },
  });
  // A custom remote server saved in a server-only build is respected.
  assert.deepEqual(resolveStartup({ mode: "remote", serverUrl: "https://finance.example.com" }, cloudEdition), {
    action: "remote",
    config: { mode: "remote", serverUrl: "https://finance.example.com", serverOnly: true },
  });
  // defaultServer without serverOnly also skips the chooser on a fresh profile.
  assert.deepEqual(resolveStartup(null, { defaultServer: "https://desk.ofintech.ai" }), {
    action: "remote",
    config: { mode: "remote", serverUrl: "https://desk.ofintech.ai", serverOnly: false },
  });
});

test("skipWelcome (CI smoke mode) starts local mode on a fresh standalone profile", () => {
  assert.deepEqual(resolveStartup(null, {}, { skipWelcome: true }), {
    action: "local",
    config: { mode: "local", serverOnly: false },
  });
});

test("upgrading local profile with existing data directory skips the chooser", () => {
  assert.deepEqual(resolveStartup(null, {}, { hasExistingLocalData: true }), {
    action: "local",
    config: { mode: "local", serverOnly: false },
  });
  // Server-only edition still ignores local data.
  assert.deepEqual(
    resolveStartup(null, { defaultServer: "https://desk.ofintech.ai", serverOnly: true }, { hasExistingLocalData: true }),
    { action: "remote", config: { mode: "remote", serverUrl: "https://desk.ofintech.ai", serverOnly: true } },
  );
});
