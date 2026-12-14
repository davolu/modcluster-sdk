export type ModelStatus = "ready" | "private" | "in-progress";
export type BackendName = "onnx" | "cr4" | "numpy" | "lightgbm" | "custom";

export interface HfLocation {
  repo: string;
  revision?: string;
  path_prefix?: string;
  /** Per-file overrides (repo, path, revision) for models whose files live in more than one Hugging Face repo. */
  files?: Record<string, { repo?: string; path?: string; revision?: string }>;
}

export interface ModelSpec {
  id: string;
  suite: string;
  name: string;
  task?: string;
  architecture?: string;
  backend: BackendName | string;
  format?: string;
  size_mb: number | null;
  status: ModelStatus;
  files: string[];
  /** Expected sha256 per file, checked after download (when present). */
  sha256?: Record<string, string>;
  /** false when the published files have no local runtime in this SDK version yet (use the hosted API or local weights). */
  local_runtime?: boolean;
  hf: HfLocation | null;
  config: Record<string, any>;
  notes?: string;
  input_format?: string;
  example_input?: unknown;
  output_format?: string;
  example_output?: unknown;
}

export interface ModelInfo extends ModelSpec {
  loaded: boolean;
}

export interface RegistryData {
  schema_version: number;
  generated?: string;
  status_legend?: Record<string, string>;
  models: ModelSpec[];
}

export type RunMode = "auto" | "hosted" | "local";

export interface ModClusterOptions {
  /** LRU memory budget for loaded models. null or undefined means no limit. */
  maxMemoryMB?: number | null;
  /** Node: weight cache directory (default ~/.cache/modcluster). Browser: IndexedDB database name. */
  cacheDir?: string;
  /** Never download; use the cache or localPaths only. */
  offline?: boolean;
  /** model id to a local file or directory (Node) or URL (browser) holding the weights. */
  localPaths?: Record<string, string>;
  /** ONNX Runtime intra-op threads. */
  threads?: number;
  /** Custom fetch implementation (defaults to globalThis.fetch). */
  fetch?: typeof fetch;
  /** Browser only: where onnxruntime-web loads its .wasm files from. */
  wasmPaths?: string;
  /**
   * auto (default): weights already on disk, else the hosted API when an API key is set, else a public download.
   * hosted: always POST /api/v1/run. local: always run on CPU, downloading the public Apache-2.0 weights from Hugging Face (no API key).
   */
  mode?: RunMode;
  /** API key. null skips the environment variable and the saved credentials file. */
  apiKey?: string | null;
  /** API origin. Defaults to MODCLUSTER_BASE_URL or https://modcluster.com. */
  baseUrl?: string;
  /** Node: credentials file. null skips ~/.modcluster/credentials.json. */
  credentialsPath?: string | null;
}

export interface RunOptions {
  /** Turns text into token ids for BPE models (the JS SDK does not bundle a tokenizer). */
  tokenize?: (text: string) => number[] | Promise<number[]>;
  /** Overrides the client mode for this call. */
  mode?: RunMode;
  [key: string]: unknown;
}

export type CustomModelFn = (input: any, options?: RunOptions) => unknown | Promise<unknown>;
export type StopIf = (step: string, output: any) => boolean;

export interface PipelineOptions {
  stopIf?: StopIf;
  maxMemoryMB?: number | null;
}

export interface PipelineStep {
  model: string;
  output: any;
  ms: number;
}

export interface PipelineResult {
  output: any;
  steps: PipelineStep[];
  stoppedEarly: boolean;
  stoppedAt: string | null;
}

export interface LoadedBackend {
  readonly memoryBytes: number;
  run(input: any, options?: RunOptions): Promise<unknown>;
  close?(): void | Promise<void>;
}

export interface Entity {
  type: string;
  value: string;
  start: number;
  end: number;
}

/** The subset of onnxruntime-node / onnxruntime-web the SDK uses. */
export interface OrtTensor {
  readonly data: ArrayLike<number | bigint>;
  readonly dims: readonly number[];
}
export interface OrtSession {
  readonly inputNames: readonly string[];
  readonly outputNames: readonly string[];
  run(feeds: Record<string, unknown>): Promise<Record<string, OrtTensor>>;
  release?(): Promise<void>;
}
export interface OrtLike {
  InferenceSession: { create(source: any, options?: any): Promise<OrtSession> };
  Tensor: new (type: string, data: any, dims: readonly number[]) => unknown;
  env?: any;
}
