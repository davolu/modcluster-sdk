import { DEFAULT_BASE_URL, hostedRun } from "./api.js";
import { AuthenticationError, BackendUnavailableError, ModelNotAvailableError, UnknownModelError } from "./errors.js";
import { LruMemory } from "./lru.js";
import { OnnxBackend } from "./onnx.js";
import { Pipeline } from "./pipeline.js";
import { Registry } from "./registry.js";
import type { CustomModelFn, LoadedBackend, ModClusterOptions, ModelInfo, ModelSpec, ModelStatus, OrtLike, PipelineOptions, RunMode, RunOptions } from "./types.js";

const MB = 1024 * 1024;

export interface ResolvedWeights {
  /** The .onnx model as a file path (Node) or bytes (browser). */
  model: string | Uint8Array;
  bytes: number;
  /** Every weight file, when the runtime stored them as paths or names. */
  paths?: string[];
}

interface Custom {
  fn: CustomModelFn;
  spec: ModelSpec;
  bytes: number;
}

/** Shared logic for the Node and browser clients: catalog, lazy loading, LRU budget, run / runMany / pipeline. */
export abstract class ModClusterBase {
  readonly registry: Registry;
  readonly options: ModClusterOptions;
  protected lru: LruMemory<LoadedBackend>;
  protected custom: Map<string, Custom>;
  protected pending = new Map<string, Promise<LoadedBackend>>();

  constructor(options: ModClusterOptions = {}, registry?: Registry, custom?: Map<string, Custom>) {
    this.options = { ...options, localPaths: { ...(options.localPaths ?? {}) } };
    this.registry = registry ?? new Registry();
    this.custom = custom ?? new Map();
    this.lru = new LruMemory<LoadedBackend>(options.maxMemoryMB ?? null, (_id, b) => void b.close?.());
  }

  protected abstract resolveWeights(spec: ModelSpec, mode: RunMode): Promise<ResolvedWeights>;
  protected abstract hasLocalWeights(spec: ModelSpec): Promise<boolean>;
  protected abstract loadOrt(): Promise<OrtLike>;
  protected abstract child(maxMemoryMB: number | null): ModClusterBase;

  protected savedApiKey(): string | undefined {
    return undefined;
  }

  protected envValue(name: string): string | undefined {
    if (typeof process === "undefined" || !process.env) return undefined;
    const value = process.env[name];
    return value && value.trim() ? value.trim() : undefined;
  }

  /** explicit apiKey, then MODCLUSTER_API_KEY, then the saved credentials file. null disables lookup. */
  resolveApiKey(): string | undefined {
    if (this.options.apiKey === null || this.options.apiKey === "") return undefined;
    if (this.options.apiKey) return this.options.apiKey;
    return this.envValue("MODCLUSTER_API_KEY") ?? this.savedApiKey();
  }

  resolveBaseUrl(): string {
    return (this.options.baseUrl || this.envValue("MODCLUSTER_BASE_URL") || DEFAULT_BASE_URL).replace(/\/+$/, "");
  }

  protected fetchImpl(): typeof fetch {
    return this.options.fetch ?? globalThis.fetch;
  }

  /** True when the weights are public on Hugging Face (Apache-2.0): they download with no sign-in and no API key. */
  protected hasPublicWeights(spec: ModelSpec): boolean {
    return spec.status === "ready" && Boolean(spec.hf?.repo) && (spec.files?.length ?? 0) > 0;
  }

  /** The signed API download is only a fallback for a model with no public weights, and needs an API key. */
  protected wantsApiDownload(spec: ModelSpec, mode: RunMode): boolean {
    if (this.options.offline || this.hasPublicWeights(spec)) return false;
    return mode === "local" && Boolean(this.resolveApiKey());
  }

  /** Published files this SDK cannot run locally yet, and no weights of the caller's own. */
  protected async noLocalRuntime(spec: ModelSpec): Promise<boolean> {
    if (spec.local_runtime !== false) return false;
    return !(await this.hasLocalWeights(spec));
  }

  get maxMemoryMB(): number | null {
    return this.lru.maxMemoryMB;
  }
  get memoryUsedMB(): number {
    return this.lru.usedBytes / MB;
  }
  get evictions(): number {
    return this.lru.evictions;
  }
  loadedModels(): string[] {
    return this.lru.ids();
  }

  listModels(filter: { suite?: string; status?: ModelStatus } = {}): ModelSpec[] {
    const out = this.registry.list(filter);
    for (const c of [...this.custom.values()].sort((a, b) => a.spec.id.localeCompare(b.spec.id))) {
      if ((!filter.suite || c.spec.suite === filter.suite) && (!filter.status || c.spec.status === filter.status)) out.push({ ...c.spec });
    }
    return out;
  }

  /** Architecture, size, status, input format, example input and example output for one model. */
  info(id: string): ModelInfo {
    const c = this.custom.get(id);
    const spec = c ? { ...c.spec } : this.registry.get(id);
    return { ...spec, loaded: this.lru.has(id) };
  }

  /** Registers an in-process model (any function) under a suite/model-name id. */
  register(id: string, fn: CustomModelFn, meta: { sizeMB?: number } & Partial<ModelSpec> = {}): void {
    if (!id.includes("/")) throw new Error("model ids look like suite/model-name");
    const [suite, name] = id.split("/");
    const { sizeMB = 0, ...rest } = meta;
    const spec: ModelSpec = { id, suite, name, backend: "custom", status: "ready", size_mb: sizeMB, files: [], hf: null, config: {}, ...rest };
    this.unload(id);
    this.custom.set(id, { fn, spec, bytes: Math.floor(sizeMB * MB) });
  }

  setLocalPath(id: string, path: string): void {
    this.info(id);
    this.options.localPaths![id] = path;
  }

  protected notAvailable(spec: ModelSpec): ModelNotAvailableError {
    if (spec.status === "in-progress") {
      return new ModelNotAvailableError(spec.id + " is still in training (status in-progress) and is not runnable yet.");
    }
    const repo = spec.hf?.repo;
    const published = spec.status === "ready" && repo
      ? spec.id + " has public Apache-2.0 weights at https://huggingface.co/" + repo + " (get them with: modcluster pull " + spec.id + "), but this SDK version has no local runtime for those files yet, so it runs on the hosted API. "
      : spec.id + " has no public weights yet, so it runs on the hosted API. ";
    return new ModelNotAvailableError(
      published +
        "Set MODCLUSTER_API_KEY (get one free at modcluster.com/dashboard), for example " +
        'process.env.MODCLUSTER_API_KEY = "mc_live_..." or new ModCluster({ apiKey: "mc_live_..." }). ' +
        "To run it offline with weights you already have, pass localPaths: { \"" + spec.id + "\": \"/path/to/file\" }.",
    );
  }

  private async shouldHost(id: string, mode: RunMode): Promise<boolean> {
    if (this.custom.has(id)) return false;
    if (mode === "hosted") return true;
    if (mode === "local") return false;
    if (!this.registry.has(id)) return false;
    if (await this.hasLocalWeights(this.registry.get(id)) && !(await this.noLocalRuntime(this.registry.get(id)))) return false;
    return Boolean(this.resolveApiKey());
  }

  async load(id: string): Promise<LoadedBackend> {
    return this.loadInMode(id, this.options.mode ?? "auto");
  }

  private async loadInMode(id: string, mode: RunMode): Promise<LoadedBackend> {
    const hit = this.lru.get(id);
    if (hit) return hit;
    const inflight = this.pending.get(id);
    if (inflight) return inflight;
    const p = (async () => {
      const backend = await this.build(id, mode);
      try {
        this.lru.set(id, backend, backend.memoryBytes);
      } catch (e) {
        await backend.close?.();
        throw e;
      }
      return backend;
    })();
    this.pending.set(id, p);
    try {
      return await p;
    } finally {
      this.pending.delete(id);
    }
  }

  private async build(id: string, mode: RunMode): Promise<LoadedBackend> {
    const c = this.custom.get(id);
    if (c) return { memoryBytes: c.bytes, run: async (input, opts) => c.fn(input, opts) };
    const spec = this.registry.get(id);
    if (spec.backend !== "onnx") {
      throw new BackendUnavailableError(
        id + " uses the " + spec.backend + " backend. The JS SDK runs ONNX and custom models; use the Python SDK for this backend, or run 'modcluster serve' and call it with ModClusterHttp.",
      );
    }
    if (await this.noLocalRuntime(spec)) throw this.notAvailable(spec);
    const weights = await this.resolveWeights(spec, mode);
    return this.openBackend(spec, weights);
  }

  /** Turns resolved weight files into a runnable backend. */
  protected async openBackend(spec: ModelSpec, weights: ResolvedWeights): Promise<LoadedBackend> {
    const ort = await this.loadOrt();
    return OnnxBackend.create(ort, spec, weights.model, weights.bytes, this.options.threads ?? 1);
  }

  /** Download weights into the local cache. Public weights come from Hugging Face with no key; the API is only a fallback for unpublished models. */
  async pull(id: string): Promise<string[]> {
    if (this.custom.has(id)) return [];
    this.info(id);
    const mode: RunMode = this.resolveApiKey() ? "local" : "auto";
    const weights = await this.resolveWeights(this.registry.get(id), mode);
    if (weights.paths?.length) return weights.paths;
    return typeof weights.model === "string" ? [weights.model] : [];
  }

  async run(id: string, input: any, options?: RunOptions): Promise<any> {
    const mode = options?.mode ?? this.options.mode ?? "auto";
    if (mode !== "auto" && mode !== "hosted" && mode !== "local") throw new Error("mode must be auto, hosted, or local");
    if (await this.shouldHost(id, mode)) {
      const key = this.resolveApiKey();
      if (!key) {
        throw new AuthenticationError(
          "hosted mode needs an API key. Set MODCLUSTER_API_KEY, pass apiKey, or run 'modcluster login'. Get a key at https://modcluster.com/dashboard.",
        );
      }
      const rest: Record<string, unknown> = { ...(options ?? {}) };
      delete rest.mode;
      return hostedRun(this.fetchImpl(), this.resolveBaseUrl(), key, id, input, rest);
    }
    if (mode === "auto" && !this.custom.has(id) && this.registry.has(id)) {
      const spec = this.registry.get(id);
      if (!this.resolveApiKey() && ((spec.status !== "ready" && !(await this.hasLocalWeights(spec))) || (await this.noLocalRuntime(spec)))) throw this.notAvailable(spec);
    }
    const backend = await this.loadInMode(id, mode);
    return backend.run(input, options);
  }

  /** Runs several models on the same input concurrently; resolves to { modelId: output }. */
  async runMany(ids: string[], input: any, options?: RunOptions): Promise<Record<string, any>> {
    const unique = [...new Set(ids)];
    for (const id of unique) this.info(id);
    const outs = await Promise.all(unique.map((id) => this.run(id, input, options)));
    return Object.fromEntries(unique.map((id, i) => [id, outs[i]]));
  }

  pipeline(ids: string[], options: PipelineOptions = {}): Pipeline {
    const client = options.maxMemoryMB !== undefined && options.maxMemoryMB !== this.maxMemoryMB ? this.child(options.maxMemoryMB) : this;
    return new Pipeline(client, ids, options.stopIf);
  }

  async unload(id: string): Promise<boolean> {
    const b = this.lru.delete(id);
    if (b) await b.close?.();
    return !!b;
  }

  async close(): Promise<void> {
    for (const id of this.loadedModels()) await this.unload(id);
  }

  protected assertId(id: string): void {
    if (!this.custom.has(id) && !this.registry.has(id)) throw new UnknownModelError("Unknown model '" + id + "'");
  }
}
