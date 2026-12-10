// Pure startup mode resolution for the Electron main process. Kept free of Electron so that
// desktop/test/startup.test.mjs can run it under plain Node (npm test).

import { isAcceptableServerUrl } from "./guards";

export type Config = { mode: "local" | "remote"; serverUrl?: string; serverOnly?: boolean };

export type Edition = { defaultServer?: string; serverOnly?: boolean };

export type StartupDecision =
  | { action: "choose" }
  | { action: "local"; config: Config }
  | { action: "remote"; config: Config };

/** Parse the raw contents of config.json (or null when the file does not exist). */
export function parseSavedConfig(raw: string | null): Config | null {
  if (raw === null) return null;
  try {
    const parsed = JSON.parse(raw);
    if (!parsed || typeof parsed !== "object") return null;
    if (parsed.mode === "remote" && isAcceptableServerUrl(parsed.serverUrl)) {
      return { mode: "remote", serverUrl: parsed.serverUrl.replace(/\/+$/, "") };
    }
    if (parsed.mode === "local") {
      return { mode: "local" };
    }
  } catch {
    /* corrupt or unreadable config is treated as a fresh profile */
  }
  return null;
}

/** Decide what the desktop shell should open on launch.
 *
 *  - Server-only / defaultServer editions skip the first-launch chooser and open the Team Server.
 *  - Existing profiles with a saved choice open directly into that choice.
 *  - Fresh standalone profiles show the first-launch chooser once (unless skipWelcome is set, e.g. CI smoke). */
export function resolveStartup(
  saved: Config | null,
  edition: Edition,
  options?: { skipWelcome?: boolean; hasExistingLocalData?: boolean },
): StartupDecision {
  const serverOnly = !!edition.serverOnly;

  if (serverOnly) {
    if (saved?.mode === "remote" && saved.serverUrl) {
      return { action: "remote", config: { mode: "remote", serverUrl: saved.serverUrl, serverOnly: true } };
    }
    if (edition.defaultServer) {
      return { action: "remote", config: { mode: "remote", serverUrl: edition.defaultServer, serverOnly: true } };
    }
    return { action: "remote", config: { mode: "remote", serverOnly: true } };
  }

  if (saved?.mode === "remote" && saved.serverUrl) {
    return { action: "remote", config: { mode: "remote", serverUrl: saved.serverUrl, serverOnly: false } };
  }
  if (saved?.mode === "local") {
    return { action: "local", config: { mode: "local", serverOnly: false } };
  }

  if (edition.defaultServer) {
    return { action: "remote", config: { mode: "remote", serverUrl: edition.defaultServer, serverOnly: false } };
  }

  if (options?.skipWelcome || options?.hasExistingLocalData) {
    return { action: "local", config: { mode: "local", serverOnly: false } };
  }

  return { action: "choose" };
}
