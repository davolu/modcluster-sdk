import { MemoryBudgetError } from "./errors.js";

const MB = 1024 * 1024;

/** Byte-budgeted least-recently-used map. Mirrors mc_model_acquire in the C core. */
export class LruMemory<T> {
  private entries = new Map<string, { value: T; bytes: number }>();
  evictions = 0;

  constructor(public maxMemoryMB: number | null = null, private onEvict?: (id: string, value: T) => void) {}

  get budgetBytes(): number | null {
    return this.maxMemoryMB ? Math.floor(this.maxMemoryMB * MB) : null;
  }

  get usedBytes(): number {
    let n = 0;
    for (const e of this.entries.values()) n += e.bytes;
    return n;
  }

  get(id: string): T | undefined {
    const e = this.entries.get(id);
    if (!e) return undefined;
    this.entries.delete(id);
    this.entries.set(id, e);
    return e.value;
  }

  has(id: string): boolean {
    return this.entries.has(id);
  }

  /** Inserts as most recently used, evicting LRU entries to fit. Returns evicted ids. */
  set(id: string, value: T, bytes: number): string[] {
    const budget = this.budgetBytes;
    if (budget !== null && bytes > budget) {
      throw new MemoryBudgetError(id + " needs " + (bytes / MB).toFixed(1) + " MB but maxMemoryMB is " + this.maxMemoryMB);
    }
    this.delete(id);
    const evicted: string[] = [];
    if (budget !== null) {
      let used = this.usedBytes;
      for (const [vid, e] of this.entries) {
        if (used + bytes <= budget) break;
        this.entries.delete(vid);
        used -= e.bytes;
        this.evictions++;
        evicted.push(vid);
        this.onEvict?.(vid, e.value);
      }
    }
    this.entries.set(id, { value, bytes });
    return evicted;
  }

  delete(id: string): T | undefined {
    const e = this.entries.get(id);
    if (!e) return undefined;
    this.entries.delete(id);
    return e.value;
  }

  /** Ids from least to most recently used. */
  ids(): string[] {
    return [...this.entries.keys()];
  }
}
