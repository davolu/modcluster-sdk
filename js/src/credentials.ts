/** Saved API key written by `modcluster login` (and login() below). Node only. */
import { chmodSync, closeSync, existsSync, mkdirSync, openSync, readFileSync, unlinkSync, writeFileSync } from "node:fs";
import { homedir } from "node:os";
import { dirname, join } from "node:path";

import { ModClusterError } from "./errors.js";

export function defaultCredentialsPath(): string {
  return join(homedir(), ".modcluster", "credentials.json");
}

export function readCredentials(path = defaultCredentialsPath()): string | undefined {
  if (!existsSync(path)) return undefined;
  let data: unknown;
  try {
    data = JSON.parse(readFileSync(path, "utf8"));
  } catch (e) {
    throw new ModClusterError("Could not read " + path + ": " + (e instanceof Error ? e.message : String(e)));
  }
  const key = data && typeof data === "object" && "api_key" in data ? (data as { api_key?: unknown }).api_key : undefined;
  return typeof key === "string" && key.trim() ? key.trim() : undefined;
}

/** Write the API key as JSON with mode 0600. Returns the file path. */
export function login(apiKey: string, path = defaultCredentialsPath()): string {
  const key = apiKey.trim();
  if (!key) throw new ModClusterError("an API key is required");
  const directory = dirname(path);
  mkdirSync(directory, { recursive: true, mode: 0o700 });
  chmodSync(directory, 0o700);
  const fd = openSync(path, "w", 0o600);
  try {
    writeFileSync(fd, JSON.stringify({ api_key: key }) + "\n");
  } finally {
    closeSync(fd);
  }
  chmodSync(path, 0o600);
  return path;
}

/** Remove the saved API key. Returns true when a file was deleted. */
export function logout(path = defaultCredentialsPath()): boolean {
  if (!existsSync(path)) return false;
  unlinkSync(path);
  return true;
}
