import { BackendUnavailableError } from "./errors.js";
import { argmaxRows, bioSpans, charId, chars, redact, round4, softmax, viterbi } from "./text.js";
import type { Entity, LoadedBackend, ModelSpec, OrtLike, OrtSession, RunOptions } from "./types.js";

/** One int8 ONNX specialist running on ONNX Runtime (Node native or browser WASM). */
export class OnnxBackend implements LoadedBackend {
  private constructor(private ort: OrtLike, private session: OrtSession, private spec: ModelSpec, readonly memoryBytes: number) {}

  static async create(ort: OrtLike, spec: ModelSpec, source: string | Uint8Array, memoryBytes: number, threads = 1): Promise<OnnxBackend> {
    const session = await ort.InferenceSession.create(source, { executionProviders: ["cpu"], intraOpNumThreads: threads, interOpNumThreads: 1 });
    return new OnnxBackend(ort, session, spec, memoryBytes);
  }

  private get config(): Record<string, any> {
    return this.spec.config ?? {};
  }

  async run(input: any, options: RunOptions = {}): Promise<unknown> {
    const pre = this.config.preprocess ?? "raw";
    if (pre === "char-ids" && typeof input === "string") return this.tagChars(input);
    if (typeof input === "string") {
      if (!options.tokenize) {
        throw new BackendUnavailableError(this.spec.id + " is a BPE model: pass { tokenize } in run options or token ids (the JS SDK does not bundle a tokenizer)");
      }
      return this.classify(await options.tokenize(input));
    }
    if (Array.isArray(input) && input.every((x) => typeof x === "number")) return this.classify(input);
    return this.raw(input);
  }

  private int64(ids: number[]): unknown {
    return new this.ort.Tensor("int64", BigInt64Array.from(ids.map((x) => BigInt(x))), [1, ids.length]);
  }

  private async classify(ids: number[]): Promise<Record<string, unknown>> {
    const maxt = Number(this.config.max_tokens ?? 0);
    if (maxt && ids.length > maxt) {
      const head = Math.floor((maxt * 3) / 4);
      ids = ids.slice(0, head).concat(ids.slice(ids.length - (maxt - head)));
    }
    while (ids.length < 8) ids = ids.concat([0]);
    const outs = await this.session.run({ [this.session.inputNames[0]]: this.int64(ids) });
    const p = softmax(outs[this.session.outputNames[0]].data as ArrayLike<number>);
    const labels: string[] = this.config.labels ?? p.map((_, i) => String(i));
    const k = p.indexOf(Math.max(...p));
    const out: Record<string, unknown> = { label: labels[k], confidence: round4(p[k]), probs: Object.fromEntries(labels.map((l, i) => [l, round4(p[i])])) };
    if (Array.isArray(this.config.block_labels)) out.blocked = this.config.block_labels.includes(labels[k]);
    return out;
  }

  private async raw(feeds: Record<string, { data: ArrayLike<number>; dims: number[]; type?: string }>): Promise<Record<string, unknown>> {
    const tensors: Record<string, unknown> = {};
    for (const name of this.session.inputNames) {
      const f = feeds[name];
      if (!f) throw new Error(this.spec.id + " needs input " + name);
      tensors[name] = f.type === "float32"
        ? new this.ort.Tensor("float32", Float32Array.from(f.data), f.dims)
        : new this.ort.Tensor("int64", BigInt64Array.from(Array.from(f.data, (x) => BigInt(x))), f.dims);
    }
    const outs = await this.session.run(tensors);
    return Object.fromEntries(Object.entries(outs).map(([k, t]) => [k, { data: Array.from(t.data, Number), dims: [...t.dims] }]));
  }

  private async tagChars(text: string): Promise<Record<string, unknown>> {
    const labels: string[] = this.config.labels;
    const maxc = Number(this.config.max_chars ?? 1024);
    const overlap = 128;
    const cs = chars(text);
    const starts: number[] = [];
    if (cs.length > maxc) for (let s = 0; s < Math.max(1, cs.length - overlap); s += maxc - overlap) starts.push(s);
    else starts.push(0);
    const ents: Entity[] = [];
    for (const off of starts) {
      const chunk = cs.slice(off, off + maxc);
      const ids = chunk.map(charId);
      while (ids.length < 8) ids.push(0);
      const outs = await this.session.run({ [this.session.inputNames[0]]: this.int64(ids) });
      const names = this.session.outputNames;
      const emT = outs[names[0]];
      const T = emT.dims[2];
      const data = emT.data as ArrayLike<number>;
      const em: number[][] = [];
      for (let i = 0; i < chunk.length; i++) em.push(Array.from({ length: T }, (_, j) => Number(data[i * T + j])));
      const path = names.length === 4
        ? viterbi(em, outs[names[1]].data as ArrayLike<number>, outs[names[2]].data as ArrayLike<number>, outs[names[3]].data as ArrayLike<number>, T)
        : argmaxRows(em);
      for (const e of bioSpans(chunk, path, labels)) {
        e.start += off;
        e.end += off;
        if (!ents.some((x) => x.start <= e.start && e.start < x.end)) ents.push(e);
      }
    }
    ents.sort((a, b) => a.start - b.start);
    const red = redact(cs, ents);
    const out: Record<string, unknown> = { entities: ents, redacted_text: red.redacted_text, mapping: red.mapping };
    if (this.config.emit === "redacted") out.text = red.redacted_text;
    return out;
  }

  async close(): Promise<void> {
    await this.session.release?.();
  }
}
