import { UnknownModelError } from "./errors.js";
import { REGISTRY_DATA } from "./registry-data.js";
import type { ModelSpec, ModelStatus, RegistryData } from "./types.js";

function distance(a: string, b: string): number {
  const dp = Array.from({ length: b.length + 1 }, (_, i) => i);
  for (let i = 1; i <= a.length; i++) {
    let prev = dp[0];
    dp[0] = i;
    for (let j = 1; j <= b.length; j++) {
      const tmp = dp[j];
      dp[j] = Math.min(dp[j] + 1, dp[j - 1] + 1, prev + (a[i - 1] === b[j - 1] ? 0 : 1));
      prev = tmp;
    }
  }
  return dp[b.length];
}

const clone = <T>(x: T): T => JSON.parse(JSON.stringify(x));

export class Registry {
  private models = new Map<string, ModelSpec>();

  constructor(data: RegistryData = REGISTRY_DATA) {
    for (const m of data.models) this.add(m);
  }

  add(spec: ModelSpec): void {
    if (!spec.id.includes("/")) throw new Error("model ids look like suite/model-name, got " + spec.id);
    this.models.set(spec.id, { ...spec, files: spec.files ?? [], config: spec.config ?? {}, hf: spec.hf ?? null });
  }

  has(id: string): boolean {
    return this.models.has(id);
  }

  get size(): number {
    return this.models.size;
  }

  ids(): string[] {
    return [...this.models.keys()].sort();
  }

  suites(): string[] {
    return [...new Set([...this.models.values()].map((m) => m.suite))].sort();
  }

  get(id: string): ModelSpec {
    const m = this.models.get(id);
    if (m) return clone(m);
    const close = this.ids().filter((x) => distance(x, id) <= Math.max(3, Math.floor(id.length / 4))).slice(0, 3);
    const hint = close.length ? " Did you mean: " + close.join(", ") + "?" : "";
    throw new UnknownModelError("Unknown model '" + id + "'." + hint);
  }

  list(filter: { suite?: string; status?: ModelStatus } = {}): ModelSpec[] {
    return this.ids()
      .map((id) => this.models.get(id)!)
      .filter((m) => (!filter.suite || m.suite === filter.suite) && (!filter.status || m.status === filter.status))
      .map(clone);
  }
}
