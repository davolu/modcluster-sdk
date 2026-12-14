/** HTTP calls to the ModCluster hosted API. No Node-only imports, so the browser build can use it. */
import { AuthenticationError, ModClusterAPIError, UnknownModelError } from "./errors.js";

export const SDK_VERSION = "0.3.0";
export const USER_AGENT = "modcluster-sdk/" + SDK_VERSION;
export const DEFAULT_BASE_URL = "https://modcluster.com";

export interface RemoteFile {
  filename: string;
  url: string;
  sha256?: string;
  size_bytes?: number;
}

export interface DownloadManifest {
  model?: string;
  files: RemoteFile[];
  expires_in?: number;
}

function errorMessage(payload: any, status: number): string {
  const message = payload && typeof payload.error === "string" ? payload.error.trim() : "";
  return message || "HTTP " + status;
}

export async function apiRequest(fetchImpl: typeof fetch, url: string, apiKey: string, body: unknown): Promise<any> {
  const res = await fetchImpl(url, {
    method: "POST",
    headers: {
      Authorization: "Bearer " + apiKey,
      "Content-Type": "application/json",
      "User-Agent": USER_AGENT,
    },
    body: JSON.stringify(body),
  });
  const text = await res.text();
  let payload: any = {};
  if (text) {
    try {
      payload = JSON.parse(text);
    } catch {
      payload = { error: text };
    }
  }
  if (res.status === 401 || res.status === 403) throw new AuthenticationError(errorMessage(payload, res.status));
  if (res.status === 404) throw new UnknownModelError(errorMessage(payload, res.status));
  if (!res.ok) throw new ModClusterAPIError(errorMessage(payload, res.status), res.status);
  return payload;
}

/** POST /api/v1/run and return the output field, the same shape as a local run. */
export async function hostedRun(fetchImpl: typeof fetch, baseUrl: string, apiKey: string, model: string, input: unknown, options: Record<string, unknown>): Promise<unknown> {
  const payload = await apiRequest(fetchImpl, baseUrl.replace(/\/+$/, "") + "/api/v1/run", apiKey, { model, input, options });
  if (!payload || typeof payload !== "object" || !("output" in payload)) {
    throw new ModClusterAPIError("hosted response for " + model + " did not include output");
  }
  return payload.output;
}

/** POST /api/v1/models/download and return the file manifest. */
export async function fetchDownloadManifest(fetchImpl: typeof fetch, baseUrl: string, apiKey: string, modelId: string): Promise<DownloadManifest> {
  const payload = await apiRequest(fetchImpl, baseUrl.replace(/\/+$/, "") + "/api/v1/models/download", apiKey, { model: modelId });
  const files = Array.isArray(payload?.files) ? payload.files : [];
  if (!files.length) throw new ModClusterAPIError("download response for " + modelId + " contained no files");
  for (const file of files) {
    if (!file || typeof file.filename !== "string" || typeof file.url !== "string" || !file.filename || !file.url) {
      throw new ModClusterAPIError("download response for " + modelId + " has an invalid file entry");
    }
  }
  return payload as DownloadManifest;
}

export function safeFilename(filename: string): string {
  const name = filename.split(/[/\\]/).pop() ?? "";
  if (!filename || name !== filename || name === "." || name === "..") {
    throw new ModClusterAPIError("refusing unsafe filename " + JSON.stringify(filename));
  }
  return name;
}

export async function sha256Hex(bytes: Uint8Array): Promise<string> {
  const copy = new Uint8Array(bytes.byteLength);
  copy.set(bytes);
  const digest = await crypto.subtle.digest("SHA-256", copy);
  return [...new Uint8Array(digest)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

export async function downloadBytes(fetchImpl: typeof fetch, url: string): Promise<Uint8Array> {
  const res = await fetchImpl(url, { headers: { "User-Agent": USER_AGENT } });
  if (!res.ok) throw new ModClusterAPIError("download of " + url + " failed with HTTP " + res.status, res.status);
  return new Uint8Array(await res.arrayBuffer());
}

export async function verifiedBytes(fetchImpl: typeof fetch, file: RemoteFile): Promise<Uint8Array> {
  const bytes = await downloadBytes(fetchImpl, file.url);
  if (file.sha256 && file.sha256.trim()) {
    const got = await sha256Hex(bytes);
    if (got.toLowerCase() !== file.sha256.trim().toLowerCase()) {
      throw new ModClusterAPIError("sha256 mismatch for " + file.filename + ": expected " + file.sha256 + ", got " + got);
    }
  }
  return bytes;
}

/** Where one public weight file lives on Hugging Face. Override the host with MODCLUSTER_HF_ENDPOINT (mirrors, tests). */
export function hfFileUrl(hf: { repo: string; revision?: string; path_prefix?: string; files?: Record<string, { repo?: string; path?: string; revision?: string }> }, file: string): string {
  const entry = hf.files?.[file] ?? {};
  const path = entry.path ?? ((hf.path_prefix ?? "").replace(/^\/|\/$/g, "") + "/" + file).replace(/^\//, "");
  const env = typeof process !== "undefined" ? process.env?.MODCLUSTER_HF_ENDPOINT : undefined;
  const endpoint = (env || "https://huggingface.co").replace(/\/+$/, "");
  return endpoint + "/" + (entry.repo ?? hf.repo) + "/resolve/" + (entry.revision ?? hf.revision ?? "main") + "/" + path;
}

/** Downloads one public Apache-2.0 weight file from Hugging Face (no key, no token) and checks its sha256 when the registry has one. */
export async function publicWeightBytes(fetchImpl: typeof fetch, spec: { hf: any; sha256?: Record<string, string> }, file: string): Promise<Uint8Array> {
  const bytes = await downloadBytes(fetchImpl, hfFileUrl(spec.hf, file));
  const expected = spec.sha256?.[file];
  if (expected && expected.trim()) {
    const got = await sha256Hex(bytes);
    if (got.toLowerCase() !== expected.trim().toLowerCase()) {
      throw new ModClusterAPIError("sha256 mismatch for " + file + ": expected " + expected + ", got " + got);
    }
  }
  return bytes;
}
