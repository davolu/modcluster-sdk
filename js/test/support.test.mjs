import { test } from "node:test";
import assert from "node:assert/strict";
import { ModCluster, SupportWorkspaces, AuthenticationError, UnknownModelError } from "../dist/esm/index.js";

function fakeFetch(calls) {
  return async (url, init = {}) => {
    calls.push({ url, method: init.method, headers: init.headers, body: init.body });
    if (String(url).endsWith("/missing")) return new Response(JSON.stringify({ error: "Workspace not found" }), { status: 404 });
    if (String(url).endsWith("/chat")) return Response.json({ output: { reply: "ok", sent: JSON.parse(init.body) } });
    if (String(url).endsWith("/workspaces") && init.method === "POST") return Response.json({ workspace: { id: "ws-1" } }, { status: 201 });
    if (String(url).endsWith("/docs") && init.method === "GET") return Response.json({ docs: [{ id: "d1" }] });
    return Response.json({ ok: true, workspaces: [], workspace: { id: "ws-1" } });
  };
}

test("support() needs an API key", () => {
  const mc = new ModCluster({ apiKey: null, credentialsPath: null });
  assert.throws(() => mc.support(), AuthenticationError);
});

test("support workspace calls use the hosted API with the key", async () => {
  const calls = [];
  const mc = new ModCluster({ apiKey: "mc_live_test", baseUrl: "https://example.test/", credentialsPath: null, fetch: fakeFetch(calls) });
  const sw = mc.support();
  assert.ok(sw instanceof SupportWorkspaces);
  assert.equal((await sw.createWorkspace("IronPeak Gym")).id, "ws-1");
  await sw.addText("ws-1", "The joining fee is $15.", "FAQ");
  await sw.addUrl("ws-1", "https://ironpeak.example/faq", 2);
  await sw.uploadFile("ws-1", "faq.md", new TextEncoder().encode("Lockers are free."));
  assert.deepEqual(await sw.listDocs("ws-1"), [{ id: "d1" }]);
  await sw.updateWorkspace("ws-1", { allowedOrigins: ["https://ironpeak.example"], rotateKey: true });
  const out = await sw.chat("ws-1", "Is there a joining fee?", ["hi"]);
  assert.deepEqual(out.sent, { workspace: "ws-1", message: "Is there a joining fee?", history: ["hi"] });
  await sw.deleteDoc("ws-1", "d1");
  await sw.deleteWorkspace("ws-1");
  assert.deepEqual(
    calls.map((c) => [c.method, c.url]),
    [
      ["POST", "https://example.test/api/v1/support/workspaces"],
      ["POST", "https://example.test/api/v1/support/workspaces/ws-1/docs"],
      ["POST", "https://example.test/api/v1/support/workspaces/ws-1/docs"],
      ["POST", "https://example.test/api/v1/support/workspaces/ws-1/docs"],
      ["GET", "https://example.test/api/v1/support/workspaces/ws-1/docs"],
      ["PATCH", "https://example.test/api/v1/support/workspaces/ws-1"],
      ["POST", "https://example.test/api/v1/support/chat"],
      ["DELETE", "https://example.test/api/v1/support/workspaces/ws-1/docs/d1"],
      ["DELETE", "https://example.test/api/v1/support/workspaces/ws-1"],
    ],
  );
  assert.ok(calls.every((c) => c.headers.Authorization === "Bearer mc_live_test"));
  assert.deepEqual(JSON.parse(calls[1].body), { name: "FAQ", text: "The joining fee is $15." });
  assert.ok(calls[3].body instanceof FormData);
  assert.equal(calls[3].headers["Content-Type"], undefined);
  assert.deepEqual(JSON.parse(calls[5].body), { allowed_origins: ["https://ironpeak.example"], rotate_key: true });
});

test("a missing workspace maps to UnknownModelError", async () => {
  const sw = new SupportWorkspaces("mc_live_test", "https://example.test", fakeFetch([]));
  await assert.rejects(sw.getWorkspace("missing"), UnknownModelError);
});
