import type { ModelSpec, PipelineResult } from "./types.js";

/** Client for a local 'modcluster serve' server; works in Node 18+ and browsers. */
export class ModClusterHttp {
  constructor(readonly baseUrl = "http://127.0.0.1:8080", private fetchImpl: typeof fetch = globalThis.fetch) {}

  private async call(path: string, body?: unknown): Promise<any> {
    const res = await this.fetchImpl(this.baseUrl.replace(/\/$/, "") + path, body === undefined ? undefined : {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const data = await res.json();
    if (!res.ok) throw new Error("modcluster server " + res.status + ": " + (data?.error ?? res.statusText));
    return data;
  }

  health(): Promise<{ status: string; version: string; loaded: string[]; memory_used_mb: number }> {
    return this.call("/health");
  }
  async listModels(): Promise<ModelSpec[]> {
    return (await this.call("/v1/models")).models;
  }
  async run(model: string, input: unknown, params: Record<string, unknown> = {}): Promise<any> {
    return (await this.call("/v1/run", { model, input, params })).output;
  }
  async runMany(models: string[], input: unknown, params: Record<string, unknown> = {}): Promise<Record<string, any>> {
    return (await this.call("/v1/run_many", { models, input, params })).outputs;
  }
  /** stopIf is declarative over HTTP: stop after model when output[field] === equals. */
  pipeline(models: string[], input: unknown, stopIf?: { model?: string; field: string; equals?: unknown }): Promise<PipelineResult & Record<string, any>> {
    return this.call("/v1/pipeline", { models, input, stop_if: stopIf });
  }
}
