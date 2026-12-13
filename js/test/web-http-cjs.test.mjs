import { test } from "node:test";
import assert from "node:assert/strict";
import { createServer } from "node:http";
import { createRequire } from "node:module";
import { ModCluster as WebModCluster, WeightStore, parseCr4Header, ModelNotAvailableError } from "../dist/esm/web.js";
import { ModClusterHttp } from "../dist/esm/index.js";

test("modcluster/web shares the API and falls back to an in-memory store", async () => {
  const mc = new WebModCluster({ maxMemoryMB: 8, apiKey: null });
  assert.equal(mc.store.persistent, false);
  mc.register("test/upper", (t) => ({ text: t.toUpperCase() }), { sizeMB: 1 });
  assert.deepEqual(await mc.run("test/upper", "web"), { text: "WEB" });
  assert.equal(mc.info("privacy/pii-detector").architecture, "char CNN + 2-layer BiLSTM + CRF");
  await assert.rejects(mc.run("privacy/dlp-classifier", "x"), ModelNotAvailableError);
  const s = new WeightStore("t");
  await s.set("k", new Uint8Array([1, 2]));
  assert.deepEqual([...(await s.get("k"))], [1, 2]);
});

test("parseCr4Header validates magic", () => {
  const b = new Uint8Array(28);
  b.set([67, 82, 52, 71]);
  new DataView(b.buffer).setUint32(4, 32768, true);
  new DataView(b.buffer).setUint32(8, 768, true);
  new DataView(b.buffer).setUint32(12, 24, true);
  assert.equal(parseCr4Header(b).d_model, 768);
  b[3] = 88;
  assert.throws(() => parseCr4Header(b));
});

test("ModClusterHttp talks to a modcluster serve compatible server", async () => {
  const srv = createServer((req, res) => {
    let body = "";
    req.on("data", (c) => (body += c));
    req.on("end", () => {
      res.setHeader("Content-Type", "application/json");
      const b = body ? JSON.parse(body) : {};
      if (req.url === "/health") return res.end(JSON.stringify({ status: "ok", version: "0.2.0", loaded: [], memory_used_mb: 0 }));
      if (req.url === "/v1/run") return res.end(JSON.stringify({ model: b.model, output: { echo: b.input } }));
      if (req.url === "/v1/run_many") return res.end(JSON.stringify({ outputs: Object.fromEntries(b.models.map((m) => [m, b.input])) }));
      res.statusCode = 404;
      res.end(JSON.stringify({ error: "not found" }));
    });
  });
  await new Promise((r) => srv.listen(0, "127.0.0.1", r));
  const api = new ModClusterHttp("http://127.0.0.1:" + srv.address().port);
  try {
    assert.equal((await api.health()).status, "ok");
    assert.deepEqual(await api.run("privacy/pii-detector", "x"), { echo: "x" });
    assert.deepEqual(await api.runMany(["a/b", "c/d"], 1), { "a/b": 1, "c/d": 1 });
    await assert.rejects(api.pipeline(["a/b"], "x"), /404/);
  } finally {
    srv.close();
  }
});

test("CommonJS require works for both entry points", () => {
  const require = createRequire(import.meta.url);
  const node = require("../dist/cjs/index.js");
  const web = require("../dist/cjs/web.js");
  assert.equal(typeof node.ModCluster, "function");
  assert.equal(typeof web.ModCluster, "function");
  assert.equal(new node.ModCluster().info("invoice/json-formatter").backend, "numpy");
});
