import type { PipelineResult, RunOptions, StopIf } from "./types.js";

export interface Runner {
  run(id: string, input: any, options?: RunOptions): Promise<any>;
  info(id: string): unknown;
}

/**
 * Runs models in order. The next input is output.text when a step returns an object with a string text
 * field, the output itself when it is a string, and otherwise the previous input (classifiers act as gates).
 */
export class Pipeline {
  constructor(readonly client: Runner, readonly modelIds: string[], readonly stopIf?: StopIf) {
    if (!modelIds.length) throw new Error("a pipeline needs at least one model id");
    for (const id of modelIds) client.info(id);
  }

  async run(input: any, options?: RunOptions): Promise<PipelineResult> {
    const steps: PipelineResult["steps"] = [];
    let current = input;
    let output: any = null;
    let stoppedAt: string | null = null;
    for (const id of this.modelIds) {
      const t0 = Date.now();
      output = await this.client.run(id, current, options);
      steps.push({ model: id, output, ms: Date.now() - t0 });
      if (this.stopIf && this.stopIf(id, output)) {
        stoppedAt = id;
        break;
      }
      if (output && typeof output === "object" && typeof output.text === "string") current = output.text;
      else if (typeof output === "string") current = output;
    }
    return { output, steps, stoppedEarly: stoppedAt !== null, stoppedAt };
  }
}
