/** Browser entry point (modcluster/web): IndexedDB weight cache, onnxruntime-web WASM SIMD (optional peer dependency). */
import { ModClusterBase, type ResolvedWeights } from "./base.js";
import { ModelNotAvailableError, BackendUnavailableError } from "./errors.js";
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

const STORE = "weights";

/** Tiny IndexedDB key-value store; falls back to memory where IndexedDB is missing (SSR, tests, workers without it). */
export class WeightStore {
  private memory = new Map<string, Uint8Array>();
  private db: Promise<IDBDatabase> | null = null;

  constructor(readonly dbName = "modcluster") {}

  get persistent(): boolean {
    return typeof indexedDB !== "undefined";
  }

  private open(): Promise<IDBDatabase> {
    if (!this.db) {
      this.db = new Promise((resolve, reject) => {
        const req = indexedDB.open(this.dbName, 1);
        req.onupgradeneeded = () => req.result.createObjectStore(STORE);
        req.onsuccess = () => resolve(req.result);
        req.onerror = () => reject(req.error);
      });
    }
    return this.db;
  }

  async get(key: string): Promise<Uint8Array | undefined> {
    if (!this.persistent) return this.memory.get(key);
    const db = await this.open();
    return new Promise((resolve, reject) => {
      const req = db.transaction(STORE, "readonly").objectStore(STORE).get(key);
      req.onsuccess = () => resolve(req.result ? new Uint8Array(req.result) : undefined);
      req.onerror = () => reject(req.error);
    });
  }

  async set(key: string, value: Uint8Array): Promise<void> {
    if (!this.persistent) {
      this.memory.set(key, value);
      return;
    }
    const db = await this.open();
    await new Promise<void>((resolve, reject) => {
      const tx = db.transaction(STORE, "readwrite");
      tx.objectStore(STORE).put(value, key);
      tx.oncomplete = () => resolve();
      tx.onerror = () => reject(tx.error);
    });
  }

  async clear(): Promise<void> {
    this.memory.clear();
    if (!this.persistent) return;
    const db = await this.open();
    await new Promise<void>((resolve, reject) => {
      const tx = db.transaction(STORE, "readwrite");
      tx.objectStore(STORE).clear();
      tx.oncomplete = () => resolve();
      tx.onerror = () => reject(tx.error);
    });
  }
}

export class ModCluster extends ModClusterBase {
  readonly store: WeightStore;
  private ort: Promise<OrtLike> | null = null;

  constructor(options: ModClusterOptions = {}, registry?: Registry, custom?: Map<string, any>, store?: WeightStore) {
    super(options, registry, custom);
    this.store = store ?? new WeightStore(options.cacheDir ?? "modcluster");
  }

  protected child(maxMemoryMB: number | null): ModCluster {
    return new ModCluster({ ...this.options, maxMemoryMB }, this.registry, this.custom, this.store);
  }

  /** Loads onnxruntime-web with WASM SIMD; multi-threaded only when the page is cross-origin isolated (COOP/COEP). */
  protected loadOrt(): Promise<OrtLike> {
    if (!this.ort) {
      this.ort = (async () => {
        const name = "onnxruntime-web";
        let mod: any;
        try {
          mod = await import(/* @vite-ignore */ name);
        } catch {
          throw new BackendUnavailableError("Browser ONNX models need onnxruntime-web: npm install onnxruntime-web");
        }
        const ort = (mod.default ?? mod) as OrtLike;
        if (ort.env?.wasm) {
          ort.env.wasm.simd = true;
          const isolated = typeof (globalThis as any).crossOriginIsolated === "boolean" && (globalThis as any).crossOriginIsolated;
          const cores = (globalThis as any).navigator?.hardwareConcurrency ?? 1;
          ort.env.wasm.numThreads = isolated ? Math.min(4, cores) : 1;
          if (this.options.wasmPaths) ort.env.wasm.wasmPaths = this.options.wasmPaths;
        }
        return ort;
      })();
    }
    return this.ort;
  }

  private async fetchBytes(url: string): Promise<Uint8Array> {
    const f = this.options.fetch ?? globalThis.fetch;
    const res = await f(url);
    if (!res.ok) throw new ModelNotAvailableError("Download of " + url + " failed with HTTP " + res.status);
    return new Uint8Array(await res.arrayBuffer());
  }

  protected async resolveWeights(spec: ModelSpec): Promise<ResolvedWeights> {
    const file = spec.files.find((f) => f.endsWith(".onnx")) ?? spec.files[0];
    const local = this.options.localPaths?.[spec.id];
    if (local) {
      const url = local.endsWith("/") ? local + file : local;
      const bytes = await this.fetchBytes(url);
      return { model: bytes, bytes: bytes.byteLength };
    }
    if (!file) throw this.notAvailable(spec);
    const key = spec.id + "/" + file;
    const cached = await this.store.get(key);
    if (cached) return { model: cached, bytes: cached.byteLength };
    if (spec.status !== "ready" || !spec.hf?.repo) throw this.notAvailable(spec);
    if (this.options.offline) throw new ModelNotAvailableError(spec.id + " is not in the browser cache and offline is set");
    const remote = ((spec.hf.path_prefix ?? "").replace(/^\/|\/$/g, "") + "/" + file).replace(/^\//, "");
    const bytes = await this.fetchBytes("https://huggingface.co/" + spec.hf.repo + "/resolve/" + (spec.hf.revision ?? "main") + "/" + remote);
    await this.store.set(key, bytes);
    return { model: bytes, bytes: bytes.byteLength };
  }

  async clearCache(): Promise<void> {
    await this.close();
    await this.store.clear();
  }
}

/** Loads the Emscripten build of the shared C core (core/build_wasm.sh) from a URL. */
export async function loadCoreWasm(moduleUrl: string): Promise<any> {
  const mod: any = await import(/* @vite-ignore */ moduleUrl);
  return (mod.default ?? mod)();
}

export default ModCluster;
