import { test } from "node:test";
import assert from "node:assert/strict";
import { statSync } from "node:fs";
import { ModCluster, readCr4Header } from "../dist/esm/index.js";
import { PII_ONNX, REDACTOR_ONNX, CR4G, HAS_ORT, has } from "./helpers.mjs";

test("real int8 PII detector on CPU (onnxruntime-node)", { skip: !(HAS_ORT && has(PII_ONNX)) && "weights or onnxruntime-node missing" }, async () => {
  const mc = new ModCluster({ localPaths: { "privacy/pii-detector": PII_ONNX } });
  const text = "Hi, I am John Smith. My SSN is 123-45-6789, call 415-555-0192.";
  const out = await mc.run("privacy/pii-detector", text);
  const found = out.entities.map((e) => e.type + ":" + e.value);
  assert.ok(found.includes("SSN:123-45-6789"), JSON.stringify(out));
  assert.ok(found.includes("PHONE:415-555-0192"), JSON.stringify(out));
  assert.ok(out.redacted_text.includes("[SSN_1]") && !out.redacted_text.includes("123-45-6789"));
  assert.equal(mc.memoryUsedMB, statSync(PII_ONNX).size / 2 ** 20);
  // Same output as the Python SDK, recorded in the registry as example_output
  const info = mc.info("privacy/pii-detector");
  assert.deepEqual(await mc.run("privacy/pii-detector", info.example_input), info.example_output);
  const long = "lorem ipsum ".repeat(120) + "my SSN is 123-45-6789";
  assert.ok((await mc.run("privacy/pii-detector", long)).entities.some((e) => e.type === "SSN" && e.start > 1024));
});

test("real pipeline: detector + redactor with runMany", { skip: !(HAS_ORT && has(PII_ONNX) && has(REDACTOR_ONNX)) && "weights missing" }, async () => {
  const mc = new ModCluster({ localPaths: { "privacy/pii-detector": PII_ONNX, "privacy/pii-redactor": REDACTOR_ONNX }, maxMemoryMB: 64 });
  const info = mc.info("privacy/pii-redactor");
  const out = await mc.run("privacy/pii-redactor", info.example_input);
  assert.deepEqual(out, info.example_output);
  const many = await mc.runMany(["privacy/pii-detector", "privacy/pii-redactor"], "My SSN is 123-45-6789.");
  assert.deepEqual(Object.keys(many).sort(), ["privacy/pii-detector", "privacy/pii-redactor"]);
});

test("cr4 header of a real native 4-bit model", { skip: !has(CR4G) && "weights missing" }, () => {
  const h = readCr4Header(CR4G);
  assert.deepEqual([h.grouped, h.vocab_size, h.d_model, h.n_layers], [true, 32768, 768, 24]);
});
