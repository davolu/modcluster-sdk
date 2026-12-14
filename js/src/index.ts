/** Node.js entry point: filesystem cache, onnxruntime-node (optional peer dependency). */
import { existsSync, mkdirSync, readFileSync, renameSync, statSync, unlinkSync, writeFileSync } from "node:fs";
import { homedir } from "node:os";
import { join, resolve } from "node:path";

import { USER_AGENT, fetchDownloadManifest, safeFilename, verifiedBytes } from "./api.js";
import { ModClusterBase, type ResolvedWeights } from "./base.js";
import { parseCr4Header, type Cr4Header } from "./cr4.js";
import { defaultCredentialsPath, login, logout, readCredentials } from "./credentials.js";
import { BackendUnavailableError, ModelNotAvailableError } from "./errors.js";
import type { Registry } from "./registry.js";
import type { ModClusterOptions, ModelSpec, OrtLike, RunMode } from "./types.js";

export * from "./errors.js";
export * from "./types.js";
export { Registry } from "./registry.js";
export { LruMemory } from "./lru.js";
export { Pipeline } from "./pipeline.js";
export { SupportWorkspaces } from "./support.js";
export type { SupportWorkspace, SupportDoc } from "./support.js";
export { ModClusterHttp } from "./http.js";
export { parseCr4Header } from "./cr4.js";
export type { Cr4Header } from "./cr4.js";
export { SDK_VERSION as VERSION } from "./api.js";
export { login, logout, readCredentials, defaultCredentialsPath };

const expand = (p: string) => resolve(p.startsWith("~") ? join(homedir(), p.slice(1)) : p);

export class ModCluster extends ModClusterBase {
  readonly cacheDir: string;

  constructor(options: ModClusterOptions = {}, registry?: Registry, custom?: Map<string, any>) {
    super(options, registry, custom);
    this.cacheDir = expand(options.cacheDir ?? process.env.MODCLUSTER_CACHE ?? "~/.cache/modcluster");
    if (process.env.MODCLUSTER_OFFLINE === "1") this.options.offline = true;
  }

  protected savedApiKey(): string | undefined {
    if (this.options.credentialsPath === null) return undefined;
    return readCredentials(this.options.credentialsPath ?? defaultCredentialsPath());
  }

  protected child(maxMemoryMB: number | null): ModCluster {
    return new ModCluster({ ...this.options, maxMemoryMB }, this.registry, this.custom);
  }

  protected async loadOrt(): Promise<OrtLike> {
    const name = "onnxruntime-node";
    try {
      const mod: any = await import(name);
      return (mod.default ?? mod) as OrtLike;
    } catch {
      throw new BackendUnavailableError("ONNX models need onnxruntime-node: npm install onnxruntime-node");
    }
  }

  private pick(paths: string[]): ResolvedWeights {
    const model = paths.find((p) => p.endsWith(".onnx")) ?? paths[0];
    return { model, bytes: statSync(model).size, paths };
  }

  private localCandidates(spec: ModelSpec): string[] | null {
    const files = spec.files ?? [];
    const local = this.options.localPaths?.[spec.id];
    if (local) {
      const p = expand(local);
      if (!existsSync(p)) throw new ModelNotAvailableError("Local path " + p + " for " + spec.id + " does not exist");
      if (statSync(p).isFile()) return [p];
      const found = files.map((f) => join(p, f));
      if (!files.length || !found.every((f) => existsSync(f))) {
        throw new ModelNotAvailableError("Local path " + p + " for " + spec.id + " does not contain " + (files.join(", ") || "any listed file"));
      }
      return found;
    }
    const root = process.env.MODCLUSTER_LOCAL_MODELS;
    if (root && files.length) {
      for (const base of [join(root, spec.suite, spec.name), join(root, spec.suite), root]) {
        const found = files.map((f) => join(base, f));
        if (found.every((f) => existsSync(f))) return found;
      }
    }
    return null;
  }

  private cachedPaths(spec: ModelSpec): string[] | null {
    const files = spec.files ?? [];
    if (!files.length) return null;
    const cached = files.map((f) => join(this.cacheDir, spec.suite, spec.name, f));
    return cached.every((f) => existsSync(f)) ? cached : null;
  }

  protected async hasLocalWeights(spec: ModelSpec): Promise<boolean> {
    return this.localCandidates(spec) !== null || this.cachedPaths(spec) !== null;
  }

  private async downloadFromApi(spec: ModelSpec): Promise<string[]> {
    const key = this.resolveApiKey();
    if (!key) throw new ModelNotAvailableError(spec.id + " needs an API key to download weights");
    const manifest = await fetchDownloadManifest(this.fetchImpl(), this.resolveBaseUrl(), key, spec.id);
    const dir = join(this.cacheDir, spec.suite, spec.name);
    mkdirSync(dir, { recursive: true });
    const paths: string[] = [];
    for (const file of manifest.files) {
      const name = safeFilename(file.filename);
      const dest = join(dir, name);
      const tmp = dest + ".part";
      try {
        const bytes = await verifiedBytes(this.fetchImpl(), file);
        writeFileSync(tmp, bytes);
        renameSync(tmp, dest);
      } catch (err) {
        if (existsSync(tmp)) unlinkSync(tmp);
        throw err;
      }
      paths.push(dest);
    }
    return paths;
  }

  protected async resolveWeights(spec: ModelSpec, mode: RunMode): Promise<ResolvedWeights> {
    const local = this.localCandidates(spec);
    if (local) return this.pick(local);
    const cached = this.cachedPaths(spec);
    if (cached) return this.pick(cached);
    const dir = join(this.cacheDir, spec.suite, spec.name);
    if (this.wantsApiDownload(mode)) {
      if (this.options.offline) throw new ModelNotAvailableError(spec.id + " is not in the cache (" + dir + ") and offline is set");
      return this.pick(await this.downloadFromApi(spec));
    }
    if (spec.status !== "ready" || !spec.hf?.repo) throw this.notAvailable(spec);
    if (this.options.offline) throw new ModelNotAvailableError(spec.id + " is not in the cache (" + dir + ") and offline is set");
    mkdirSync(dir, { recursive: true });
    const files = spec.files ?? [];
    const f = this.fetchImpl();
    for (const file of files) {
      const remote = ((spec.hf.path_prefix ?? "").replace(/^\/|\/$/g, "") + "/" + file).replace(/^\//, "");
      const url = "https://huggingface.co/" + spec.hf.repo + "/resolve/" + (spec.hf.revision ?? "main") + "/" + remote;
      const headers: Record<string, string> = { "User-Agent": USER_AGENT };
      if (process.env.HF_TOKEN) headers.Authorization = "Bearer " + process.env.HF_TOKEN;
      const res = await f(url, { headers });
      if (!res.ok) throw new ModelNotAvailableError("Download of " + url + " failed with HTTP " + res.status);
      const tmp = join(dir, file + ".part");
      writeFileSync(tmp, new Uint8Array(await res.arrayBuffer()));
      renameSync(tmp, join(dir, file));
    }
    return this.pick(files.map((file) => join(dir, file)));
  }
}

/** Reads the header of a local .cr4 / .cr4g file. */
export function readCr4Header(path: string): Cr4Header {
  return parseCr4Header(new Uint8Array(readFileSync(path).subarray(0, 28)));
}

export default ModCluster;
