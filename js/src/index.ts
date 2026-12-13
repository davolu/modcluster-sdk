/** Node.js entry point: filesystem cache, onnxruntime-node (optional peer dependency). */
import { existsSync, mkdirSync, readFileSync, renameSync, statSync, writeFileSync } from "node:fs";
import { homedir } from "node:os";
import { join, resolve } from "node:path";

import { ModClusterBase, type ResolvedWeights } from "./base.js";
import { parseCr4Header, type Cr4Header } from "./cr4.js";
import { BackendUnavailableError, ModelNotAvailableError } from "./errors.js";
import type { Registry } from "./registry.js";
import type { ModClusterOptions, ModelSpec, OrtLike } from "./types.js";

export * from "./errors.js";
export * from "./types.js";
export { Registry } from "./registry.js";
export { LruMemory } from "./lru.js";
export { Pipeline } from "./pipeline.js";
export { ModClusterHttp } from "./http.js";
export { parseCr4Header } from "./cr4.js";
export type { Cr4Header } from "./cr4.js";
export const VERSION = "0.1.0";

const expand = (p: string) => resolve(p.startsWith("~") ? join(homedir(), p.slice(1)) : p);

export class ModCluster extends ModClusterBase {
  readonly cacheDir: string;

  constructor(options: ModClusterOptions = {}, registry?: Registry, custom?: Map<string, any>) {
    super(options, registry, custom);
    this.cacheDir = expand(options.cacheDir ?? process.env.MODCLUSTER_CACHE ?? "~/.cache/modcluster");
    if (process.env.MODCLUSTER_OFFLINE === "1") this.options.offline = true;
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

  private pick(spec: ModelSpec, paths: string[]): ResolvedWeights {
    const model = paths.find((p) => p.endsWith(".onnx")) ?? paths[0];
    return { model, bytes: statSync(model).size };
  }

  protected async resolveWeights(spec: ModelSpec): Promise<ResolvedWeights> {
    const files = spec.files ?? [];
    const local = this.options.localPaths?.[spec.id];
    if (local) {
      const p = expand(local);
      if (!existsSync(p)) throw new ModelNotAvailableError("Local path " + p + " for " + spec.id + " does not exist");
      if (statSync(p).isFile()) return this.pick(spec, [p]);
      const found = files.map((f) => join(p, f)).filter((f) => existsSync(f));
      if (!found.length) throw new ModelNotAvailableError("Local path " + p + " for " + spec.id + " does not contain " + files.join(", "));
      return this.pick(spec, found);
    }
    const root = process.env.MODCLUSTER_LOCAL_MODELS;
    if (root && files.length) {
      for (const base of [join(root, spec.suite, spec.name), join(root, spec.suite), root]) {
        const found = files.map((f) => join(base, f));
        if (found.every((f) => existsSync(f))) return this.pick(spec, found);
      }
    }
    const dir = join(this.cacheDir, spec.suite, spec.name);
    const cached = files.map((f) => join(dir, f));
    if (files.length && cached.every((f) => existsSync(f))) return this.pick(spec, cached);
    if (spec.status !== "ready" || !spec.hf?.repo) throw this.notAvailable(spec);
    if (this.options.offline) throw new ModelNotAvailableError(spec.id + " is not in the cache (" + dir + ") and offline is set");
    mkdirSync(dir, { recursive: true });
    const f = this.options.fetch ?? globalThis.fetch;
    for (const file of files) {
      const remote = ((spec.hf.path_prefix ?? "").replace(/^\/|\/$/g, "") + "/" + file).replace(/^\//, "");
      const url = "https://huggingface.co/" + spec.hf.repo + "/resolve/" + (spec.hf.revision ?? "main") + "/" + remote;
      const headers: Record<string, string> = { "User-Agent": "modcluster-js/0.1.0" };
      if (process.env.HF_TOKEN) headers.Authorization = "Bearer " + process.env.HF_TOKEN;
      const res = await f(url, { headers });
      if (!res.ok) throw new ModelNotAvailableError("Download of " + url + " failed with HTTP " + res.status);
      const tmp = join(dir, file + ".part");
      writeFileSync(tmp, new Uint8Array(await res.arrayBuffer()));
      renameSync(tmp, join(dir, file));
    }
    return this.pick(spec, cached);
  }
}

/** Reads the header of a local .cr4 / .cr4g file. */
export function readCr4Header(path: string): Cr4Header {
  return parseCr4Header(new Uint8Array(readFileSync(path).subarray(0, 28)));
}

export default ModCluster;
