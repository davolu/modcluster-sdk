import { describe, test } from "node:test";
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { createServer } from "node:http";
import { mkdtempSync, readFileSync, statSync, existsSync, readdirSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { ModCluster, AuthenticationError, ModClusterAPIError, UnknownModelError, login, logout } from "../dist/esm/index.js";
import { ModCluster as WebModCluster } from "../dist/esm/web.js";

const WEIGHTS = Buffer.from("modcluster-weights-v1");
const SHA = createHash("sha256").update(WEIGHTS).digest("hex");
const FILE = "privacy-pii-secret-detector.int8.onnx";

function startApi(mutate = (state) => state) {
  const state = {
    calls: [],
    runStatus: 200,
    runError: "nope",
    downloadStatus: 200,
    downloadError: "nope",
    files: { [FILE]: { body: WEIGHTS, sha256: SHA } },
    base: "",
  };
  mutate(state);
  const server = createServer((req, res) => {
    const chunks = [];
    req.on("data", (c) => chunks.push(c));
    req.on("end", () => {
      const raw = Buffer.concat(chunks);
      const body = raw.length ? JSON.parse(raw.toString()) : {};
      state.calls.push({
        method: req.method,
        path: req.url,
        body,
        authorization: req.headers.authorization ?? null,
        userAgent: req.headers["user-agent"] ?? null,
        contentType: req.headers["content-type"] ?? null,
      });
      if (req.method === "GET") {
        const name = req.url.split("/").pop();
        const item = state.files[name];
        if (!item) {
          res.statusCode = 404;
          res.end();
          return;
        }
        res.statusCode = 200;
        res.setHeader("Content-Type", "application/octet-stream");
        res.end(item.body);
        return;
      }
      const send = (code, payload) => {
        res.statusCode = code;
        res.setHeader("Content-Type", "application/json");
        res.end(JSON.stringify(payload));
      };
      if (req.url === "/api/v1/run") {
        if (state.runStatus !== 200) return send(state.runStatus, { error: state.runError });
        return send(200, { model: body.model, output: { echo: body.input, options: body.options }, latency_ms: 4, mode: "hosted" });
      }
      if (req.url === "/api/v1/models/download") {
        if (state.downloadStatus !== 200) return send(state.downloadStatus, { error: state.downloadError });
        const files = Object.entries(state.files).map(([filename, item]) => ({
          filename, url: state.base + "/files/" + filename, sha256: item.sha256, size_bytes: item.body.length,
        }));
        return send(200, { model: body.model, files, expires_in: 300 });
      }
      send(404, { error: "not found" });
    });
  });
  return new Promise((resolve) => {
    server.listen(0, "127.0.0.1", () => {
      state.base = "http://127.0.0.1:" + server.address().port;
      resolve({ state, close: () => new Promise((r) => server.close(r)) });
    });
  });
}

class Probe extends ModCluster {
  async openBackend(spec, weights) {
    return { memoryBytes: 16, async run(input) { return { echo: input, file: weights.model }; } };
  }
}

const posts = (state, path) => state.calls.filter((c) => c.method === "POST" && c.path === path);

describe("hosted api and authenticated download", { concurrency: 1 }, () => {
  test("mode auto with MODCLUSTER_API_KEY calls hosted /api/v1/run", async () => {
    const api = await startApi();
    const previous = process.env.MODCLUSTER_API_KEY;
    process.env.MODCLUSTER_API_KEY = "env-key";
    try {
      const mc = new ModCluster({ baseUrl: api.state.base, cacheDir: mkdtempSync(join(tmpdir(), "mc-")), credentialsPath: null });
      const out = await mc.run("code-review/python-secrets", "token = 'secret'", { threshold: 0.2 });
      assert.deepEqual(out, { echo: "token = 'secret'", options: { threshold: 0.2 } });
      const hit = posts(api.state, "/api/v1/run");
      assert.equal(hit.length, 1);
      assert.equal(hit[0].authorization, "Bearer env-key");
      assert.equal(hit[0].userAgent, "modcluster-sdk/0.2.1");
      assert.equal(hit[0].contentType, "application/json");
      assert.equal(hit[0].body.model, "code-review/python-secrets");
      assert.equal(posts(api.state, "/api/v1/models/download").length, 0);
    } finally {
      if (previous === undefined) delete process.env.MODCLUSTER_API_KEY;
      else process.env.MODCLUSTER_API_KEY = previous;
      await api.close();
    }
  });

  test("mode auto prefers local weights over the hosted API", async () => {
    const api = await startApi();
    const dir = mkdtempSync(join(tmpdir(), "mc-local-"));
    const file = join(dir, "model.onnx");
    const { writeFileSync } = await import("node:fs");
    writeFileSync(file, WEIGHTS);
    try {
      const mc = new Probe({
        baseUrl: api.state.base,
        apiKey: "env-key",
        cacheDir: join(dir, "cache"),
        credentialsPath: null,
        localPaths: { "privacy/pii-detector": file },
      });
      const out = await mc.run("privacy/pii-detector", "x");
      assert.equal(out.echo, "x");
      assert.equal(out.file, file);
      assert.equal(api.state.calls.length, 0);
    } finally {
      await api.close();
    }
  });

  test("mode hosted errors when no key is available", async () => {
    const mc = new ModCluster({ mode: "hosted", apiKey: null, credentialsPath: null, cacheDir: mkdtempSync(join(tmpdir(), "mc-")) });
    await assert.rejects(mc.run("code-review/python-secrets", "x"), (e) =>
      e instanceof AuthenticationError && e.message.includes("MODCLUSTER_API_KEY") && e.message.includes("https://modcluster.com/dashboard"));
  });

  test("401, 403, 404 and other API errors surface the server message", async () => {
    const api = await startApi();
    const mc = new ModCluster({ mode: "hosted", apiKey: "k", baseUrl: api.state.base, credentialsPath: null, cacheDir: mkdtempSync(join(tmpdir(), "mc-")) });
    try {
      api.state.runStatus = 401;
      api.state.runError = "invalid api key";
      await assert.rejects(mc.run("code-review/python-secrets", "x"), (e) => e instanceof AuthenticationError && e.message === "invalid api key");
      api.state.runStatus = 403;
      api.state.runError = "key revoked";
      await assert.rejects(mc.run("code-review/python-secrets", "x"), (e) => e instanceof AuthenticationError && e.message === "key revoked");
      api.state.runStatus = 404;
      api.state.runError = "Unknown model 'missing/nope'";
      await assert.rejects(mc.run("missing/nope", "x"), (e) => e instanceof UnknownModelError && e.message.includes("missing/nope"));
      api.state.runStatus = 500;
      api.state.runError = "overloaded";
      await assert.rejects(mc.run("code-review/python-secrets", "x"), (e) => e instanceof ModClusterAPIError && e.message === "overloaded" && e.statusCode === 500);
    } finally {
      await api.close();
    }
  });

  test("mode local downloads, verifies sha256, caches, and runs locally", async () => {
    const api = await startApi();
    const cacheDir = mkdtempSync(join(tmpdir(), "mc-cache-"));
    const mc = new Probe({ mode: "local", apiKey: "download-key", baseUrl: api.state.base, cacheDir, credentialsPath: null });
    try {
      const out = await mc.run("privacy/pii-detector", "ssn");
      const dest = join(cacheDir, "privacy", "pii-detector", FILE);
      assert.equal(out.echo, "ssn");
      assert.equal(out.file, dest);
      assert.deepEqual(readFileSync(dest), WEIGHTS);
      assert.equal(readdirSync(join(cacheDir, "privacy", "pii-detector")).some((n) => n.endsWith(".part")), false);
      const download = posts(api.state, "/api/v1/models/download");
      assert.equal(download.length, 1);
      assert.equal(download[0].authorization, "Bearer download-key");
      assert.deepEqual(download[0].body, { model: "privacy/pii-detector" });
      assert.equal(download[0].userAgent, "modcluster-sdk/0.2.1");
      const gets = api.state.calls.filter((c) => c.method === "GET");
      assert.equal(gets.length, 1);
      assert.equal(gets[0].authorization, null);
      await mc.unload("privacy/pii-detector");
      const again = await mc.run("privacy/pii-detector", "ssn");
      assert.equal(again.file, dest);
      assert.equal(posts(api.state, "/api/v1/models/download").length, 1);
    } finally {
      await api.close();
    }
  });

  test("sha256 mismatch leaves no weight file", async () => {
    const api = await startApi((state) => {
      state.files[FILE].sha256 = "0".repeat(64);
    });
    const cacheDir = mkdtempSync(join(tmpdir(), "mc-bad-"));
    const mc = new Probe({ mode: "local", apiKey: "k", baseUrl: api.state.base, cacheDir, credentialsPath: null });
    try {
      await assert.rejects(mc.run("privacy/pii-detector", "x"), (e) => e instanceof ModClusterAPIError && e.message.includes("sha256 mismatch"));
      const folder = join(cacheDir, "privacy", "pii-detector");
      assert.equal(existsSync(join(folder, FILE)), false);
      if (existsSync(folder)) assert.equal(readdirSync(folder).some((n) => n.endsWith(".part")), false);
    } finally {
      await api.close();
    }
  });

  test("download 403 and 404", async () => {
    const api = await startApi();
    const mc = new ModCluster({ mode: "local", apiKey: "k", baseUrl: api.state.base, cacheDir: mkdtempSync(join(tmpdir(), "mc-")), credentialsPath: null });
    try {
      api.state.downloadStatus = 403;
      api.state.downloadError = "not allowed";
      await assert.rejects(mc.pull("privacy/pii-detector"), (e) => e instanceof AuthenticationError && e.message === "not allowed");
      api.state.downloadStatus = 404;
      api.state.downloadError = "Unknown model 'privacy/pii-detector'";
      await assert.rejects(mc.pull("privacy/pii-detector"), (e) => e instanceof UnknownModelError && e.message.includes("pii-detector"));
    } finally {
      await api.close();
    }
  });

  test("login writes credentials.json and the client reads it", async () => {
    const home = mkdtempSync(join(tmpdir(), "mc-home-"));
    const path = join(home, "credentials.json");
    assert.equal(login("saved-key", path), path);
    assert.equal(statSync(path).mode & 0o777, 0o600);
    assert.deepEqual(JSON.parse(readFileSync(path, "utf8")), { api_key: "saved-key" });
    const api = await startApi();
    const previous = process.env.MODCLUSTER_API_KEY;
    delete process.env.MODCLUSTER_API_KEY;
    try {
      const fromFile = new ModCluster({ mode: "hosted", baseUrl: api.state.base, credentialsPath: path, cacheDir: mkdtempSync(join(tmpdir(), "mc-")) });
      assert.deepEqual(await fromFile.run("code-review/python-secrets", "from file"), { echo: "from file", options: {} });
      assert.equal(posts(api.state, "/api/v1/run").at(-1).authorization, "Bearer saved-key");
      const explicit = new ModCluster({ mode: "hosted", apiKey: "explicit-key", baseUrl: api.state.base, credentialsPath: path, cacheDir: mkdtempSync(join(tmpdir(), "mc-")) });
      await explicit.run("code-review/python-secrets", "explicit");
      assert.equal(posts(api.state, "/api/v1/run").at(-1).authorization, "Bearer explicit-key");
      assert.equal(logout(path), true);
      assert.equal(existsSync(path), false);
      assert.equal(logout(path), false);
    } finally {
      if (previous === undefined) delete process.env.MODCLUSTER_API_KEY;
      else process.env.MODCLUSTER_API_KEY = previous;
      await api.close();
    }
  });

  test("browser client uses the hosted API and can cache an authenticated download", async () => {
    const api = await startApi();
    try {
      const hosted = new WebModCluster({ mode: "hosted", apiKey: "web-key", baseUrl: api.state.base, fetch: globalThis.fetch });
      assert.deepEqual(await hosted.run("code-review/python-secrets", "web"), { echo: "web", options: {} });
      assert.equal(posts(api.state, "/api/v1/run").at(-1).authorization, "Bearer web-key");

      class WebProbe extends WebModCluster {
        async openBackend(_spec, weights) {
          return { memoryBytes: weights.bytes, async run(input) { return { echo: input, bytes: weights.bytes }; } };
        }
      }
      const local = new WebProbe({ mode: "local", apiKey: "web-key", baseUrl: api.state.base });
      const out = await local.run("privacy/pii-detector", "cached");
      assert.equal(out.echo, "cached");
      assert.equal(out.bytes, WEIGHTS.length);
      const stored = await local.store.get("privacy/pii-detector/" + FILE);
      assert.deepEqual(Buffer.from(stored), WEIGHTS);
    } finally {
      await api.close();
    }
  });
});
