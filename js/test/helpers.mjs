import { existsSync } from "node:fs";
const P = "/var/tmp/modcluster-products/privacy-firewall-pii/app/models_v2/";
export const PII_ONNX = process.env.MODCLUSTER_TEST_PII_ONNX ?? P + "privacy-pii-secret-detector.int8.onnx";
export const REDACTOR_ONNX = process.env.MODCLUSTER_TEST_REDACTOR_ONNX ?? P + "privacy-auto-redactor.int8.onnx";
export const CR4G = process.env.MODCLUSTER_TEST_CR4 ?? "/var/tmp/modcluster-products/legal-contract-reviewer/models/legal-redline-suggester/legal-redline-suggester_int4g64.cr4g";
export let HAS_ORT = false;
try {
  await import("onnxruntime-node");
  HAS_ORT = true;
} catch {}
export const has = (p) => existsSync(p);
export const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
