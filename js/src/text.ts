import type { Entity } from "./types.js";

export function charId(c: string): number {
  const o = c.codePointAt(0)!;
  return o < 256 ? o : 256 + (o % 255);
}

/** Splits a string into code points (matches Python indexing for non-BMP characters). */
export function chars(text: string): string[] {
  return Array.from(text);
}

export function viterbi(em: number[][], trans: ArrayLike<number>, start: ArrayLike<number>, end: ArrayLike<number>, T: number): number[] {
  const L = em.length;
  let score = em[0].map((v, j) => v + Number(start[j]));
  const bp: number[][] = [];
  for (let t = 1; t < L; t++) {
    const next = new Array<number>(T);
    const back = new Array<number>(T);
    for (let j = 0; j < T; j++) {
      let best = -Infinity;
      let arg = 0;
      for (let i = 0; i < T; i++) {
        const s = score[i] + Number(trans[i * T + j]);
        if (s > best) {
          best = s;
          arg = i;
        }
      }
      next[j] = best + em[t][j];
      back[j] = arg;
    }
    bp[t] = back;
    score = next;
  }
  let last = 0;
  let bestEnd = -Infinity;
  for (let j = 0; j < T; j++) {
    const s = score[j] + Number(end[j]);
    if (s > bestEnd) {
      bestEnd = s;
      last = j;
    }
  }
  const path = [last];
  for (let t = L - 1; t > 0; t--) path.push(bp[t][path[path.length - 1]]);
  return path.reverse();
}

export function argmaxRows(em: number[][]): number[] {
  return em.map((row) => row.reduce((bi, v, i, a) => (v > a[bi] ? i : bi), 0));
}

const isSpace = (c: string) => /\s/.test(c);

export function bioSpans(cs: string[], tags: number[], labels: string[]): Entity[] {
  const spans: [number, number, string][] = [];
  let cur: [number, number, string] | null = null;
  tags.forEach((t, i) => {
    const lab = labels[t];
    if (lab === "O") {
      if (cur) spans.push(cur);
      cur = null;
      return;
    }
    const dash = lab.indexOf("-");
    const prefix = lab.slice(0, dash);
    const typ = lab.slice(dash + 1);
    if (cur && typ === cur[2] && prefix === "I") cur[1] = i + 1;
    else {
      if (cur) spans.push(cur);
      cur = [i, i + 1, typ];
    }
  });
  if (cur) spans.push(cur);
  const out: Entity[] = [];
  for (let [s, e, typ] of spans) {
    while (s < e && isSpace(cs[s])) s++;
    while (e > s && isSpace(cs[e - 1])) e--;
    if (e > s) out.push({ type: typ, value: cs.slice(s, e).join(""), start: s, end: e });
  }
  return out;
}

export function redact(cs: string[], entities: Entity[]): { redacted_text: string; mapping: Record<string, string> } {
  const counters: Record<string, number> = {};
  const mapping: Record<string, string> = {};
  const parts: string[] = [];
  let last = 0;
  for (const e of [...entities].sort((a, b) => a.start - b.start)) {
    if (e.start < last) continue;
    counters[e.type] = (counters[e.type] ?? 0) + 1;
    const tag = "[" + e.type + "_" + counters[e.type] + "]";
    mapping[tag] = e.value;
    parts.push(cs.slice(last, e.start).join(""), tag);
    last = e.end;
  }
  parts.push(cs.slice(last).join(""));
  return { redacted_text: parts.join(""), mapping };
}

export function softmax(logits: ArrayLike<number>): number[] {
  const xs = Array.from(logits, Number);
  const m = Math.max(...xs);
  const ex = xs.map((x) => Math.exp(x - m));
  const s = ex.reduce((a, b) => a + b, 0);
  return ex.map((x) => x / s);
}

export const round4 = (x: number) => Math.round(x * 1e4) / 1e4;
