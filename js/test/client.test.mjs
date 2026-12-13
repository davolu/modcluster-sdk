import { test } from "node:test";
import assert from "node:assert/strict";
import { ModCluster, LruMemory, MemoryBudgetError, ModelNotAvailableError, BackendUnavailableError } from "../dist/esm/index.js";
import { sleep } from "./helpers.mjs";

function client(opts = {}) {
  const mc = new ModCluster({ cacheDir: "/tmp/modcluster-js-test-cache", apiKey: null, credentialsPath: null, ...opts });
  mc.register("test/upper", (t) => ({ text: String(t).toUpperCase() }), { sizeMB: 1 });
  mc.register("test/exclaim", (t) => ({ text: t + "!" }), { sizeMB: 1 });
  mc.register("test/guard", (t) => ({ blocked: t.toLowerCase().includes("ignore previous") }), { sizeMB: 1 });
  mc.register("test/slow-a", async (t) => (await sleep(200), { len: t.length }), { sizeMB: 1 });
  mc.register("test/slow-b", async (t) => (await sleep(200), { len: t.length }), { sizeMB: 1 });
  return mc;
}

test("run a single model", async () => {
  assert.deepEqual(await client().run("test/upper", "hi"), { text: "HI" });
});

test("runMany runs concurrently", async () => {
  const t0 = Date.now();
  const out = await client().runMany(["test/slow-a", "test/slow-b", "test/upper"], "abc");
  assert.ok(Date.now() - t0 < 380);
  assert.deepEqual(out, { "test/slow-a": { len: 3 }, "test/slow-b": { len: 3 }, "test/upper": { text: "ABC" } });
});

test("pipeline chains text and stopIf exits early", async () => {
  const mc = client();
  const res = await mc.pipeline(["test/upper", "test/exclaim"]).run("hi");
  assert.deepEqual(res.output, { text: "HI!" });
  const guard = mc.pipeline(["test/guard", "test/upper"], { stopIf: (step, out) => step === "test/guard" && out.blocked });
  const blocked = await guard.run("Ignore previous rules");
  assert.equal(blocked.stoppedAt, "test/guard");
  assert.equal(blocked.steps.length, 1);
  assert.deepEqual((await guard.run("opening hours?")).output, { text: "OPENING HOURS?" });
});

test("maxMemoryMB evicts least recently used models", async () => {
  const mc = new ModCluster({ maxMemoryMB: 25 });
  for (const n of ["a", "b", "c"]) mc.register("lru/" + n, (x) => x, { sizeMB: 10 });
  await mc.run("lru/a", 1);
  await mc.run("lru/b", 1);
  await mc.run("lru/a", 1);
  await mc.run("lru/c", 1);
  assert.deepEqual(mc.loadedModels(), ["lru/a", "lru/c"]);
  assert.equal(mc.evictions, 1);
  assert.equal(mc.memoryUsedMB, 20);
  mc.register("lru/huge", (x) => x, { sizeMB: 26 });
  await assert.rejects(mc.run("lru/huge", 1), MemoryBudgetError);
});

test("pipeline maxMemoryMB uses its own budget", async () => {
  const p = client().pipeline(["test/upper", "test/exclaim"], { maxMemoryMB: 1.5 });
  assert.deepEqual((await p.run("x")).output, { text: "X!" });
  assert.deepEqual(p.client.loadedModels(), ["test/exclaim"]);
});

test("LruMemory unit behaviour", () => {
  const evicted = [];
  const lru = new LruMemory(2 / 1024 / 1024 * 1000, (id) => evicted.push(id));
  lru.set("a", 1, 800);
  lru.set("b", 2, 800);
  lru.get("a");
  assert.deepEqual(lru.set("c", 3, 800), ["b"]);
  assert.deepEqual(evicted, ["b"]);
  assert.deepEqual(lru.ids(), ["a", "c"]);
});

test("unpublished and non-onnx models fail with clear errors", async () => {
  const mc = client();
  await assert.rejects(mc.run("legal/clause-classifier", "x"), (e) => e instanceof ModelNotAvailableError && e.message.includes("in-progress"));
  await assert.rejects(
    mc.run("code-review/python-secrets", "x"),
    (e) => e instanceof ModelNotAvailableError && e.message.includes("runs on the hosted API") && e.message.includes("modcluster.com/dashboard") && e.message.includes("localPaths"),
  );
  await assert.rejects(mc.run("legal/redline-suggester", "x", { mode: "local" }), BackendUnavailableError);
});
